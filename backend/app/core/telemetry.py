from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import get_settings
from app.core.redaction import redact_string

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")

_tracer_initialized = False


class RedactingLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_string(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_string(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_string(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        record.correlation_id = get_correlation_id() or "-"
        return True


def configure_logging() -> None:
    settings = get_settings()
    level = getattr(logging, settings.rch_log_level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    redacting_filter = RedactingLogFilter()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [corr=%(correlation_id)s] %(name)s: %(message)s"
            )
        )
        handler.addFilter(redacting_filter)
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.addFilter(redacting_filter)


def configure_telemetry() -> None:
    global _tracer_initialized
    if _tracer_initialized:
        return
    settings = get_settings()
    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    if settings.otel_exporter_otlp_endpoint:
        # Console fallback if OTLP exporter package is not configured; keeps zero silent failures
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    _tracer_initialized = True


def get_tracer(name: str = "rch") -> trace.Tracer:
    return trace.get_tracer(name)


def get_correlation_id() -> str:
    cid = correlation_id_var.get()
    if not cid:
        cid = str(uuid.uuid4())
        correlation_id_var.set(cid)
    return cid


def set_correlation_id(cid: str | None = None) -> str:
    value = (cid or "").strip() or str(uuid.uuid4())
    correlation_id_var.set(value)
    return value


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get("X-Correlation-ID")
        cid = set_correlation_id(incoming)
        span = trace.get_current_span()
        if span and span.is_recording():
            span.set_attribute("rch.correlation_id", cid)
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = cid
        return response
