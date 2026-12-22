import logging
import sys
from collections.abc import ItemsView, Mapping
from contextlib import suppress
from typing import Any, TextIO
from urllib.parse import unquote, unquote_plus

import httpx2
import structlog
from structlog.typing import EventDict, Processor

_REDACTED = "REDACTED"

SENSITIVE_QUERY_PARAMETERS = frozenset(
    {
        "code",
        "state",
        "session_state",
        "id_token",
        "access_token",
        "refresh_token",
        "client_secret",
        # The keys of signed URLs that OpenTelemetry's HTTP conventions list.
        "AWSAccessKeyId",
        "Signature",
        "X-Amz-Credential",
        "X-Amz-Security-Token",
        "X-Amz-Signature",
        "X-Goog-Signature",
        "sig",
    }
)


SENSITIVE_FIELDS = frozenset(
    {
        "authorization",
        "x_api_authorization",
        "cookie",
        "set_cookie",
        "access_token",
        "refresh_token",
        "id_token",
    }
)
# The same names for a library that searches a header's name, without regard to case, for regular expressions.
SENSITIVE_HEADER_EXPRESSIONS = tuple(
    f"^{name.replace('_', '[-_]')}$" for name in SENSITIVE_FIELDS
)


# The OpenTelemetry SDK replaces a nested name of bytes with its `str()`, such as `b'cookie'`.
_SENSITIVE_NAMES = SENSITIVE_FIELDS | {f"b'{name}'" for name in SENSITIVE_FIELDS}


def _is_sensitive(name: object) -> bool:
    # ASGI's header names are bytes, whose `str()` is `b'...'` too.
    return str(name).lower().replace("-", "_") in _SENSITIVE_NAMES


def _decode[Name](name: Name) -> Name | str:
    # JSON takes no names of bytes. Those that are not text stay as they are, for a terminal to show.
    if isinstance(name, bytes):
        with suppress(UnicodeDecodeError):
            return name.decode()
    return name


def redact_fields[Name](fields: Mapping[Name, object]) -> dict[Name | str, Any]:
    return {
        _decode(name): _REDACTED if _is_sensitive(name) else redact_value(value)
        for name, value in fields.items()
    }


def redact_value(value: object) -> Any:
    if isinstance(value, Mapping):
        return redact_fields(value)
    # The OpenTelemetry SDK replaces a view, such as `headers.items()`, with its `repr`.
    if isinstance(value, ItemsView):
        value = list(value)
    if isinstance(value, (list, tuple)):
        # A header in a list of headers is a pair of its name and value.
        if len(value) == 2 and _is_sensitive(value[0]):
            items = [value[0], _REDACTED]
        else:
            items = [redact_value(item) for item in value]
        # structlog takes `exc_info` as a tuple, not as a list.
        return tuple(items) if isinstance(value, tuple) else items
    return value


def redact_query(query: str) -> str:
    parts = []
    for part in query.split("&"):
        key, separator, _ = part.partition("=")
        if separator and unquote_plus(key) in SENSITIVE_QUERY_PARAMETERS:
            part = f"{key}={_REDACTED}"
        parts.append(part)
    return "&".join(parts)


def redact_url(url: str) -> str:
    path, separator, query = url.partition("?")
    if "?" in (decoded := unquote(path)):
        # An encoded `?` leaves the parameters in the path.
        path = redact_url(decoded)
    return path + separator + redact_query(query)


def _redact_urls(record: logging.LogRecord) -> bool:
    record.args = tuple(
        redact_url(str(arg)) if isinstance(arg, (str, httpx2.URL)) else arg
        for arg in record.args or ()
    )
    return True


def _redact_event(_logger: object, _name: str, event: EventDict) -> EventDict:
    return redact_fields(event)


def configure_logging(level: str, stream: TextIO | None = None) -> None:
    """Render structlog's events and the records of `logging` alike, as structlog documents: https://www.structlog.org/en/stable/standard-library.html."""
    stream = stream if stream is not None else sys.stdout
    shared_processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared_processors,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.StackInfoRenderer(),
            # The OTLP export reads the event next, and its SDK would already have flattened a view.
            _redact_event,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    renderers = (
        [
            structlog.dev.ConsoleRenderer(
                exception_formatter=structlog.dev.plain_traceback
            )
        ]
        if stream.isatty()
        else [structlog.processors.format_exc_info, structlog.processors.JSONRenderer()]
    )
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[structlog.stdlib.ExtraAdder(), *shared_processors],
            processors=[
                structlog.stdlib.ExtraAdder(allow=["otelTraceID", "otelSpanID"]),
                structlog.stdlib.add_logger_name,
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                _redact_event,
                *renderers,
            ],
        )
    )
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)
    # Uvicorn logs the URLs of WebSockets on uvicorn.error.
    for name in ("uvicorn.access", "uvicorn.error", "httpx2"):
        logging.getLogger(name).addFilter(_redact_urls)
    # Their debug records hold headers as text, credentials included, which redaction by name cannot reach.
    for name in ("httpcore2.http11", "httpcore2.http2"):
        logging.getLogger(name).setLevel(logging.INFO)
