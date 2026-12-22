"""Hardening, ported from templates/{chat,io}/tests/test_hardening.py. MCP, A2A and the agent
card are in test_mcp_a2a.py, so "every surface" here is REST. The output-schema checks ran the
skeleton's app/schema.py in a subprocess; here they run `zerolag.agents.output.check`
in-process (the patterns are vetted before anything is compiled)."""

import json
import logging
import time
from typing import ClassVar

import pytest

from zerolag.agents import output
from zerolag.generate import schema as safe_schema

UNEXPECTED = "Something went wrong running the agent."
TOO_LONG = "The input is too long (max 100,000 characters)."
EMPTY = "The input is empty."
TIMED_OUT = "The reply couldn't be checked against the output shape in time."

both = pytest.mark.parametrize("template_name", ["chat", "io"])


async def _post(agent, text="x"):
    return await agent.client.post("/v1/runs", json={"input": text}, headers=agent.auth)


# ---- both templates ----


@both
async def test_unexpected_error_is_a_failed_run(make_native_agent):
    async with make_native_agent() as agent:
        agent.break_model()
        rest = await _post(agent, "a")
        recorded = await agent.runs()
    assert rest.status_code == 200
    assert rest.json()["status"] == "failed" and rest.json()["error"] == UNEXPECTED
    assert [(r["input"], r["status"], r["error"]) for r in recorded] == [
        ("a", "failed", UNEXPECTED)
    ]


@both
@pytest.mark.parametrize("text,message", [("x" * 100_001, TOO_LONG), (" \n\t ", EMPTY)])
async def test_bad_input_is_rejected(make_native_agent, text, message):
    async with make_native_agent() as agent:
        rest = await _post(agent, text)
        recorded = await agent.runs()
    assert rest.status_code == 422
    assert rest.json()["detail"] == message
    assert recorded == []
    assert agent.model.requests == []


@both
async def test_the_input_limit_is_inclusive(make_native_agent):
    async with make_native_agent() as agent:
        r = await _post(agent, "x" * 100_000)
    assert r.json()["status"] == "succeeded"


@both
async def test_truncated_text_reply_succeeds_and_is_logged(make_native_agent, caplog):
    reply = {"text": "A long answer that was cut", "stop_reason": "max_tokens"}
    async with make_native_agent(replies=[reply]) as agent:
        with caplog.at_level(logging.INFO, logger="zerolag.agents.runs"):
            r = await _post(agent)
    assert r.json()["status"] == "succeeded"
    lines = [json.loads(m.getMessage()) for m in caplog.records if m.name == "zerolag.agents.runs"]
    assert lines[-1]["run.truncated"] is True
    assert lines[-1]["run.id"] == r.json()["run_id"]


@both
async def test_an_untruncated_reply_is_logged_as_such(make_native_agent, caplog):
    async with make_native_agent(replies=["fine"]) as agent:
        with caplog.at_level(logging.INFO, logger="zerolag.agents.runs"):
            await _post(agent)
    lines = [json.loads(m.getMessage()) for m in caplog.records if m.name == "zerolag.agents.runs"]
    assert lines[-1]["run.truncated"] is False


@both
@pytest.mark.parametrize("cursor", ["²", "1" * 19, "-1", "1.5", " 1"])
async def test_bad_cursor_is_400(make_native_agent, cursor):
    async with make_native_agent() as agent:
        r = await agent.client.get("/v1/runs", params={"cursor": cursor}, headers=agent.auth)
    assert r.status_code == 400


@both
async def test_docs_are_off(make_native_agent):
    async with make_native_agent() as agent:
        anon = [(await agent.client.get(p)).status_code for p in ["/docs", "/openapi.json"]]
        keyed = [
            (await agent.client.get(p, headers=agent.auth)).status_code
            for p in ["/docs", "/openapi.json", "/redoc"]
        ]
    assert anon == [401, 401]
    assert keyed == [404, 404, 404]


@both
async def test_auth_edges(make_native_agent):
    async with make_native_agent() as agent:
        run_id = (await _post(agent, "hi")).json()["run_id"]
        wrong = {"Authorization": "Bearer nope"}
        lower = {"Authorization": "bearer test-agent-key"}
        codes = [
            (await agent.client.get(f"/v1/runs/{run_id}")).status_code,
            (await agent.client.get("/v1/runs")).status_code,
            (await agent.client.get("/v1/runs", headers=wrong)).status_code,
            (await agent.client.get("/v1/runs", headers=lower)).status_code,
            (await agent.client.get("/v1/runs", headers={"Authorization": "Bearer "})).status_code,
            (await agent.client.post("/mcp/")).status_code,
            (await agent.client.post("/a2a/")).status_code,
            (await agent.client.post("/health/")).status_code,
        ]
    assert codes == [401] * 8


@both
async def test_websockets_are_refused(make_native_agent):
    async with make_native_agent() as agent:
        await agent.client.get("/health")  # builds the middleware stack
        sent = []
        called = []

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)

        auth = agent.app.middleware_stack
        while not hasattr(auth, "_key_check"):
            auth = auth.app
        inner = auth.app

        async def spy(scope, receive, send):
            called.append(scope)

        auth.app = spy
        scope = {"type": "websocket", "path": "/health", "headers": [], "query_string": b""}
        await auth(scope, receive, send)
        auth.app = inner
    assert called == []
    assert sent == [{"type": "websocket.close", "code": 1008}]


# ---- io's JSON output ----


async def test_deeply_nested_json_is_a_failed_run(make_native_agent):
    deep = "[" * 100_000 + "]" * 100_000
    async with make_native_agent("io", replies=[deep], prd={"outputFormat": "json"}) as agent:
        r = await _post(agent)
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"


async def test_invalid_output_schema_is_a_failed_run(make_native_agent):
    prd = {"outputFormat": "json", "outputSchema": {"type": 12}}
    async with make_native_agent("io", replies=['{"total": 1}'], prd=prd) as agent:
        r = await _post(agent)
    assert r.json()["status"] == "failed"
    assert r.json()["error"].startswith("The output schema isn't a valid JSON Schema")


async def test_truncated_json_reply_is_invalid_json(make_native_agent):
    reply = {"text": '{"total": 1}', "stop_reason": "max_tokens"}
    async with make_native_agent("io", replies=[reply], prd={"outputFormat": "json"}) as agent:
        r = await _post(agent)
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"


async def test_slow_schema_pattern_times_out_as_a_failed_run(make_native_agent):
    prd = {"outputFormat": "json", "outputSchema": {"type": "string", "pattern": "(a|aa)+$"}}
    reply = json.dumps("a" * 5000 + "!")
    async with make_native_agent("io", replies=[reply], prd=prd) as agent:
        started = time.monotonic()
        r = await _post(agent)
        elapsed = time.monotonic() - started
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert elapsed < 5
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == TIMED_OUT
    assert run["status"] == "failed"


async def test_schema_patterns_still_work(make_native_agent):
    prd = {
        "outputFormat": "json",
        "outputSchema": {
            "type": "object",
            "required": ["code"],
            "additionalProperties": False,
            "properties": {
                "code": {"type": "string", "pattern": "^[A-Z]{3}$"},
                "items": {"type": "array", "items": {"enum": [1, 2]}},
            },
        },
    }
    replies = ['{"code": "ABC", "items": [1]}', '{"code": "abc"}', '{"code": "ABC", "x": 1}']
    replies += ['{"code": "ABC", "items": [3]}', "{}"]
    async with make_native_agent("io", replies=replies, prd=prd) as agent:
        results = [(await _post(agent)).json() for _ in replies]
    assert [r["status"] for r in results] == ["succeeded"] + ["failed"] * 4
    assert results[1]["error"].startswith("The reply didn't match the output schema")


async def test_unsupported_output_schema_is_a_failed_run(make_native_agent):
    prd = {"outputFormat": "json", "outputSchema": {"type": "object", "anyOf": []}}
    async with make_native_agent("io", replies=['{"a": 1}'], prd=prd) as agent:
        r = await _post(agent)
    assert r.json()["status"] == "failed"
    assert "uses 'anyOf', which Zerolag doesn't support" in r.json()["error"]


# ---- the output check on its own (was the skeleton's app/schema.py) ----

D7 = "http://json-schema.org/draft-07/schema#"
SLOW = "(a|aa)+$"
# Schemas that once got a catastrophic regex past the time-limited validator.
BYPASSES = [
    ({"properties": {"x": {"$schema": D7, "pattern": SLOW}}}, {"x": "a" * 5000 + "!"}),
    (
        {
            "properties": {
                "x": {"$schema": D7, "additionalProperties": False, "patternProperties": {SLOW: {}}}
            }
        },
        {"x": {"a" * 40 + "!": 1}},
    ),
    ({"$schema": D7, "pattern": SLOW}, "a" * 5000 + "!"),
    (
        {"$ref": "#/$defs/d", "$defs": {"d": {"$id": "urn:d", "$schema": D7, "pattern": SLOW}}},
        "a" * 5000 + "!",
    ),
    ({"patternProperties": {SLOW: {}}, "additionalProperties": False}, {"a" * 40 + "!": 1}),
    ({"patternProperties": {SLOW: {}}, "unevaluatedProperties": False}, {"a" * 40 + "!": 1}),
    ({"type": "string", "pattern": "a" * 301}, "a"),
]


@pytest.mark.parametrize("index", range(len(BYPASSES)))
def test_schema_bypasses_are_rejected_fast(index):
    schema, instance = BYPASSES[index]
    started = time.monotonic()
    error = output.check(instance, schema)
    assert time.monotonic() - started < 5
    assert error.startswith("The output schema isn't a valid JSON Schema"), error
    assert "doesn't support" in error or "300 characters" in error, error


def test_property_names_are_names_and_validator_is_pinned():
    schema = {"properties": {"properties": {"type": "string", "pattern": "(a|aa)+$"}}}
    evolved = safe_schema.SafeValidator({}).evolve(schema={"$schema": D7, "pattern": "x"})
    assert output.check({"properties": "aaa"}, schema) is None
    assert output.check({"properties": "a" * 5000 + "!"}, schema) == TIMED_OUT
    assert type(evolved) is safe_schema.SafeValidator


@pytest.mark.parametrize(
    "pattern",
    ["(?:a{4294967294}){4294967294}", "(?:(?:(?:a{1,1000}){1,1000}){1,1000})$", "a{101}"],
)
def test_counted_repeats_are_rejected_before_compiling(pattern):
    assert output.check("a", {"type": "string", "pattern": pattern}) == (
        "The output schema isn't a valid JSON Schema: "
        "The pattern repeats too much; keep repeat counts at 100 or less."
    )


def test_one_time_budget_per_check(monkeypatch):
    class Slow:
        error = safe_schema.regex.error
        compile = staticmethod(safe_schema.regex.compile)
        calls: ClassVar[list[float]] = []

        @staticmethod
        def search(pattern, text, timeout):
            Slow.calls.append(timeout)
            if timeout < 0.4:
                time.sleep(timeout)
                raise TimeoutError
            time.sleep(0.4)
            return object()

    monkeypatch.setattr(safe_schema, "regex", Slow)
    schema = {"type": "object", "properties": {f"p{i}": {"pattern": "^a"} for i in range(10)}}
    start = time.monotonic()
    out = output.check({f"p{i}": "a" for i in range(10)}, schema)
    secs = time.monotonic() - start
    assert out == TIMED_OUT
    assert secs < 2.3
    calls = Slow.calls
    assert len(calls) < 10 and calls == sorted(calls, reverse=True) and calls[0] <= 2.0


def test_pattern_errors_during_validation_are_caught(monkeypatch):
    monkeypatch.setattr(safe_schema, "vet_schema", lambda schema: None)
    assert output.check("a", {"pattern": "("}) == (
        "The output schema isn't a valid JSON Schema: The pattern '(' isn't a valid regular "
        "expression"
    )


def test_schema_node_budget():
    schema = {"type": "object", "properties": {f"p{i}": {} for i in range(500)}}
    assert "500" in output.check({}, schema)


UNSUPPORTED = (
    "The output schema isn't a valid JSON Schema: The pattern uses something Zerolag doesn't "
    "support. Use plain text, character classes, groups and simple repeats."
)
REPEATS = (
    "The output schema isn't a valid JSON Schema: "
    "The pattern repeats too much; keep repeat counts at 100 or less."
)


@pytest.mark.parametrize(
    ("pattern", "error"),
    [
        (r"\d{4294967294}", REPEATS),
        (r"\w{2000000}", REPEATS),
        (r"(?:\d{2000000}){2}", REPEATS),
        (r"(?<n>a|(?&n)b)+", UNSUPPORTED),
        (r"a{4294967294}", REPEATS),
        (r"(?:a{100000}){100000}", REPEATS),
        (r"\p{L}{4294967294}", UNSUPPORTED),
        (r"(?R)", UNSUPPORTED),
        (r"(?=a)", UNSUPPORTED),
        (r"[[:alpha:]]", UNSUPPORTED),
        (r"a+?", UNSUPPORTED),
    ],
)
def test_only_whitelisted_patterns_reach_the_engine(pattern, error):
    start = time.monotonic()
    out = output.check("ab" * 3000, {"type": "string", "pattern": pattern})
    assert out == error
    assert time.monotonic() - start < 0.5


@pytest.mark.parametrize(
    ("pattern", "good", "bad"),
    [
        (r"^\d{3}-\d{4}$", "555-1234", "5551234"),
        (r"(?i)refund", "REFUND please", "money back"),
        (r"[A-Z][a-z]+", "Hello", "hello"),
        (r"(cat|dog)s?", "dogs", "bird"),
        (r"\$\d+(\.\d{2})?", "$12.50", "12.50"),
    ],
)
def test_realistic_patterns_still_work(pattern, good, bad):
    schema = {"type": "string", "pattern": pattern}
    assert output.check(good, schema) is None
    assert output.check(bad, schema).startswith("The reply didn't match the output schema")


@pytest.mark.parametrize("blowup", [MemoryError, RecursionError])
@pytest.mark.parametrize("where", ["search", "compile"])
def test_engine_blowups_are_a_plain_failure(monkeypatch, blowup, where):
    class Boom:
        error = safe_schema.regex.error
        compile = staticmethod(safe_schema.regex.compile)
        search = staticmethod(safe_schema.regex.search)

    def boom(*args, **kwargs):
        raise blowup

    setattr(Boom, where, staticmethod(boom))
    monkeypatch.setattr(safe_schema, "regex", Boom)
    assert output.check("a", {"type": "string", "pattern": "^a"}) == TIMED_OUT
