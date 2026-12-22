"""OpenTelemetry, set up as FastAPI documents: https://fastapi.tiangolo.com/advanced/opentelemetry/.

FastAPI records requests and adds an OTLP exporter for each signal that the standard OTEL_*
variables name an endpoint for. This adds what it leaves to the application.
"""

import logging
import os
from collections.abc import MutableMapping

import structlog
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.instrumentation.structlog import StructlogInstrumentor
from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import (
    LoggerProvider,
    LogRecordProcessor,
    ReadWriteLogRecord,
)
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider

from app.db import EngineDep, ReadEngineDep
from app.http_client import HttpClientDep
from app.logging import (
    SENSITIVE_HEADER_EXPRESSIONS,
    redact_fields,
    redact_query,
    redact_url,
    redact_value,
)
from app.problems import skip_logged_exception
from app.project import PROJECT_SLUG

URL_ATTRIBUTES = {
    "url.query": redact_query,
    "url.path": redact_url,
    "url.full": redact_url,
    # The older name of url.full, which OTEL_SEMCONV_STABILITY_OPT_IN can bring back.
    "http.url": redact_url,
}


class UrlRedactor(SpanProcessor):
    """Keep sign-in codes and tokens from leaving the server: the libraries redact only the keys of signed URLs."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        for name, redact in URL_ATTRIBUTES.items():
            if value := (span.attributes or {}).get(name):
                span.set_attribute(name, redact(str(value)))


class LogFields(LogRecordProcessor):
    """Give every exported record its fields as on stdout: those bound with contextvars, and credentials redacted."""

    def on_emit(self, log_record: ReadWriteLogRecord) -> None:
        # An event of structlog's that is a mapping is the body.
        log_record.log_record.body = redact_value(log_record.log_record.body)
        attributes = log_record.log_record.attributes
        if isinstance(attributes, MutableMapping):
            for name, value in structlog.contextvars.get_contextvars().items():
                attributes.setdefault(name, value)
            attributes.update(redact_fields(attributes))

    def shutdown(self, timeout_millis: float = 30_000, **_: object) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def instrument_clients(
    engine: EngineDep, read_engine: ReadEngineDep, http_client: HttpClientDep
) -> None:
    SQLAlchemyInstrumentor().instrument(engines=[engine, read_engine])
    HTTPX2ClientInstrumentor.instrument_client(http_client)


def add_telemetry() -> None:
    # First in the list, so a service.name there wins, and OTEL_SERVICE_NAME wins over both.
    attributes = os.environ.get("OTEL_RESOURCE_ATTRIBUTES")
    os.environ["OTEL_RESOURCE_ATTRIBUTES"] = ",".join(
        filter(None, [f"service.name={PROJECT_SLUG}", attributes])
    )

    # The current attribute names, such as db.query.text; the instrumentations default to deprecated ones.
    os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http,database")
    # At shutdown every export to a Collector that hangs waits this long, one after the other.
    os.environ.setdefault("OTEL_EXPORTER_OTLP_TIMEOUT", "3")
    # Spans carry headers when the capture variables ask. These expressions are searched for in a header's own name.
    sanitized = os.environ.get(
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS"
    )
    os.environ["OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS"] = ",".join(
        filter(None, [sanitized, *SENSITIVE_HEADER_EXPRESSIONS])
    )

    # Without a provider a request has no trace ID, and the log needs one even when nothing is exported.
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(UrlRedactor())
    trace.set_tracer_provider(tracer_provider)

    logger_provider = LoggerProvider()
    logger_provider.add_log_record_processor(LogFields())
    set_logger_provider(logger_provider)
    StructlogInstrumentor().instrument()
    LoggingInstrumentor().instrument(inject_trace_context=True)
    for handler in logging.getLogger().handlers:
        if isinstance(handler, LoggingHandler):
            # StructlogInstrumentor exports structlog's events, which wrap_for_formatter marks with `_logger`.
            handler.addFilter(lambda record: not hasattr(record, "_logger"))
            # FastAPI exports unhandled exceptions itself. Its "logs" setting would also turn off the log exporter.
            handler.addFilter(skip_logged_exception)
            # A failed export is logged; exporting that line would fail and log again, and the server would never stop.
            handler.addFilter(lambda record: is_instrumentation_enabled())
            # The SDK warns here while it reads a record's attributes; exporting that from inside the export would
            # print a plain-text line.
            handler.addFilter(lambda record: record.name != "opentelemetry.attributes")
            # Before the SDK reads the record's `extra`, which would flatten a view. `args` are part of the message.
            handler.addFilter(
                lambda record: (
                    vars(record).update(
                        redact_fields(
                            {k: v for k, v in vars(record).items() if k != "args"}
                        )
                    )
                    or True
                )
            )
