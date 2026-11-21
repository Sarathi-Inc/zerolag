"""What a span may record (#38, #23), and trace context across HTTP."""

from agent_telemetry import attributes, extract, inject, setup, tracer


def test_credentials_are_dropped_by_name_and_by_shape():
    kept = attributes(
        tenant__id="t-1",
        model__tokens=35,
        model__input_tokens=30,
        outcome="succeeded",
        auth__method="key",
        empty=None,
        api_key="whatever",
        access_token="x",
        authorization="y",
        connection__secret="z",
        password="p",
        cookie="c",
        note="Bearer abc.def",
        key_like="abk_abcdefabcdef_" + "s" * 40,
        provider_key="sk-" + "a" * 24,
        jwt="eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl",
    )
    assert kept == {
        "tenant.id": "t-1",
        "model.tokens": 35,
        "model.input_tokens": 30,
        "outcome": "succeeded",
        "auth.method": "key",
    }


def test_trace_context_crosses_an_http_hop():
    setup("agent-telemetry-tests")
    with tracer().start_as_current_span("caller") as span:
        headers = inject({"Content-Type": "application/json"})
    assert headers["traceparent"].split("-")[1] == format(span.get_span_context().trace_id, "032x")
    with tracer().start_as_current_span(
        "callee", context=extract({"Traceparent": headers["traceparent"]})
    ) as child:
        assert child.get_span_context().trace_id == span.get_span_context().trace_id


def test_status_polls_are_dropped_and_everything_else_is_kept():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    setup("agent-telemetry-tests", exporter=exporter)
    with tracer().start_as_current_span("POST /v1/agents/{agent_id}/runs"):
        for _ in range(3):
            with tracer().start_as_current_span("QueryWorkflow:record"):
                pass
        with tracer().start_as_current_span("RunActivity:agent.model"):
            pass
    names = [s.name for s in exporter.get_finished_spans()]
    assert "QueryWorkflow:record" not in names
    assert {"POST /v1/agents/{agent_id}/runs", "RunActivity:agent.model"} <= set(names)
