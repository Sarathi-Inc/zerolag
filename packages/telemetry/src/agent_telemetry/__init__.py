"""OpenTelemetry for Agent Builder's services (technical guide §17, acceptance #38).

One trace per request follows a run across the gateway, Temporal, the worker, the model
proxy and the connector runtime. Spans carry the run's correlation IDs: `tenant.id`,
`execution.id`, `agent.id`, `agent.version` and `node.id`.

* `setup(service)` once per process: spans go over OTLP/HTTP to
  `OTEL_EXPORTER_OTLP_ENDPOINT` (the OpenTelemetry Collector), or nowhere when it's
  unset. Log records gain `trace_id` and `span_id`.
* `inject(headers)` and `extract(headers)`: W3C trace context across HTTP hops.
* `attributes(**values)`: what a span may record. Anything that looks like a credential
  (by its name, or by its value) is dropped: secrets are never recorded (#23).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from contextvars import ContextVar, Token
from typing import Any

from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_ON,
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
)

NAMESPACE = "agent-builder"
# By name: a token, but not a count of tokens (`model.tokens` is a number).
_SECRET_NAME = re.compile(
    r"authori[sz]ation|token(?!s)|secret|password|passwd|api[_-]?key|credential|cookie", re.I
)
# Values shaped like credentials, whatever they're called.
_SECRET_VALUE = re.compile(
    r"^(bearer\s+\S+|abk_[a-z0-9]{12}_\S+|sk-[A-Za-z0-9_-]{16,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)$", re.I
)

# Spans that only say "someone asked how the run is doing": a caller polling a run's
# record makes many, and they'd bury the run's own spans. They have no children.
QUIET = frozenset({"QueryWorkflow:record", "HandleQuery:record"})

_provider: TracerProvider | None = None


class _Sampler(Sampler):
    """Everything its parent keeps (all of it, by default), except the QUIET spans."""

    def __init__(self) -> None:
        self.inner = ParentBased(ALWAYS_ON)

    def should_sample(self, parent_context, trace_id, name, *args, **kwargs):  # type: ignore[no-untyped-def]
        if name in QUIET:
            return SamplingResult(Decision.DROP)
        return self.inner.should_sample(parent_context, trace_id, name, *args, **kwargs)

    def get_description(self) -> str:
        return "agent-builder: parent-based, without status polls"


# The span of the request being served (a server's outermost), for what's only known
# deep inside it, like a new run's ID. Frameworks may add spans of their own between.
_request_span: ContextVar[trace.Span | None] = ContextVar("request_span", default=None)


def setup(service: str, *, exporter: SpanExporter | None = None) -> TracerProvider:
    """The process's tracer provider, set once. `exporter`: tests pass an in-memory one."""
    global _provider
    if _provider is not None:
        if exporter is not None:
            _provider.add_span_processor(SimpleSpanProcessor(exporter))
        return _provider
    resource = Resource.create(
        {
            "service.name": os.environ.get("OTEL_SERVICE_NAME", service),
            "service.namespace": NAMESPACE,
        }
    )
    provider = TracerProvider(resource=resource, sampler=_Sampler())
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    elif os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    _correlate_logs()
    _provider = provider
    return provider


def tracer(name: str = NAMESPACE) -> trace.Tracer:
    return trace.get_tracer(name)


def inject(headers: dict[str, str] | None = None) -> dict[str, str]:
    """The current trace context, added to outgoing HTTP headers."""
    headers = dict(headers or {})
    propagate.inject(headers)
    return headers


def extract(headers: Mapping[str, str]) -> Context:
    """The caller's trace context, from incoming HTTP headers (case-insensitive)."""
    return propagate.extract({k.lower(): v for k, v in dict(headers).items()})


def attributes(**values: Any) -> dict[str, Any]:
    """Span attributes, safe to record: None dropped, credentials dropped."""
    safe: dict[str, Any] = {}
    for key, value in values.items():
        if value is None or _SECRET_NAME.search(key):
            continue
        if isinstance(value, str) and _SECRET_VALUE.match(value.strip()):
            continue
        name = key.replace("__", ".")  # tenant__id -> tenant.id
        safe[name] = value if isinstance(value, str | bool | int | float) else str(value)
    return safe


def annotate(**values: Any) -> None:
    """Add safe attributes to the current span."""
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attributes(attributes(**values))


def serving(span: trace.Span) -> Token:
    """Mark `span` as the request being served; `done(token)` when it ends."""
    return _request_span.set(span)


def done(token: Token) -> None:
    _request_span.reset(token)


def annotate_request(**values: Any) -> None:
    """Add safe attributes to the request's own span (or the current one, outside one)."""
    span = _request_span.get() or trace.get_current_span()
    if span.is_recording():
        span.set_attributes(attributes(**values))


def current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None


def _correlate_logs() -> None:
    """Every log record gains `trace_id` and `span_id` (empty outside a span)."""
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_agent_telemetry", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        context = trace.get_current_span().get_span_context()
        record.trace_id = format(context.trace_id, "032x") if context.is_valid else ""
        record.span_id = format(context.span_id, "016x") if context.is_valid else ""
        return record

    factory._agent_telemetry = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)
