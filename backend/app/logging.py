import logging
import sys
from typing import TextIO
from urllib.parse import unquote, unquote_plus

import httpx2
import structlog
from structlog.typing import Processor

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


def redact_query(query: str) -> str:
    parts = []
    for part in query.split("&"):
        key, separator, _ = part.partition("=")
        if separator and unquote_plus(key) in SENSITIVE_QUERY_PARAMETERS:
            part = f"{key}=REDACTED"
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
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    renderers = (
        [structlog.dev.ConsoleRenderer()]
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
                *renderers,
            ],
        )
    )
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)
    # Uvicorn logs the URLs of WebSockets on uvicorn.error.
    for name in ("uvicorn.access", "uvicorn.error", "httpx2"):
        logging.getLogger(name).addFilter(_redact_urls)
