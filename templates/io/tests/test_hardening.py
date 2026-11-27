import json
import logging

import pytest

UNEXPECTED = "Something went wrong running the agent."
TOO_LONG = "The input is too long (max 100,000 characters)."
EMPTY = "The input is empty."


async def test_unexpected_error_is_a_failed_run_on_every_surface(make_agent):
    async with make_agent() as agent:
        agent.break_model()
        rest = await agent.client.post("/v1/runs", json={"input": "a"}, headers=agent.auth)
        async with agent.mcp() as mcp:
            tool = await mcp.call_tool("run", {"input": "b"})
        a2a = await agent.a2a("c")
        recorded = await agent.runs()
    assert rest.status_code == 200
    assert rest.json()["status"] == "failed" and rest.json()["error"] == UNEXPECTED
    assert tool.is_error and tool.content[0].text.endswith(UNEXPECTED)
    assert a2a["error"]["message"] == UNEXPECTED
    assert [(r["input"], r["status"], r["error"]) for r in recorded] == [
        ("c", "failed", UNEXPECTED),
        ("b", "failed", UNEXPECTED),
        ("a", "failed", UNEXPECTED),
    ]


@pytest.mark.parametrize("text,message", [("x" * 100_001, TOO_LONG), (" \n\t ", EMPTY)])
async def test_bad_input_is_rejected_on_every_surface(make_agent, text, message):
    async with make_agent() as agent:
        rest = await agent.client.post("/v1/runs", json={"input": text}, headers=agent.auth)
        async with agent.mcp() as mcp:
            tool = await mcp.call_tool("run", {"input": text})
        a2a = await agent.a2a(text)
        recorded = await agent.runs()
    assert rest.status_code == 422
    assert rest.json()["detail"] == message
    assert tool.is_error and tool.content[0].text.endswith(message)
    assert a2a["error"]["message"] == message
    assert recorded == []
    assert agent.model.requests == []


async def test_the_input_limit_is_inclusive(make_agent):
    async with make_agent() as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x" * 100_000}, headers=agent.auth)
    assert r.json()["status"] == "succeeded"


async def test_deeply_nested_json_is_a_failed_run(make_agent):
    deep = "[" * 100_000 + "]" * 100_000
    async with make_agent(replies=[deep], prd={"outputFormat": "json"}) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"


async def test_invalid_output_schema_is_a_failed_run(make_agent):
    prd = {"outputFormat": "json", "outputSchema": {"type": 12}}
    async with make_agent(replies=['{"total": 1}'], prd=prd) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"].startswith("The output schema isn't a valid JSON Schema")


async def test_truncated_text_reply_succeeds_and_is_logged(make_agent, caplog):
    reply = {"text": "A long answer that was cut", "stop_reason": "max_tokens"}
    async with make_agent(replies=[reply]) as agent:
        with caplog.at_level(logging.INFO, logger="agent.runs"):
            r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "succeeded"
    lines = [json.loads(m.getMessage()) for m in caplog.records if m.name == "agent.runs"]
    assert lines[-1]["run.truncated"] is True


async def test_truncated_json_reply_is_invalid_json(make_agent):
    reply = {"text": '{"total": 1}', "stop_reason": "max_tokens"}
    async with make_agent(replies=[reply], prd={"outputFormat": "json"}) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply wasn't valid JSON"


@pytest.mark.parametrize("cursor", ["²", "1" * 19, "-1", "1.5", " 1"])
async def test_bad_cursor_is_400(make_agent, cursor):
    async with make_agent() as agent:
        r = await agent.client.get("/v1/runs", params={"cursor": cursor}, headers=agent.auth)
    assert r.status_code == 400


async def test_card_uses_public_url_when_set(make_agent):
    async with make_agent(settings={"public_url": "https://agents.example.com/refund/"}) as agent:
        card = (await agent.client.get("/.well-known/agent-card.json")).json()
    assert card["url"] == "https://agents.example.com/refund/a2a"


async def test_docs_are_off(make_agent):
    async with make_agent() as agent:
        anon = [(await agent.client.get(p)).status_code for p in ["/docs", "/openapi.json"]]
        keyed = [
            (await agent.client.get(p, headers=agent.auth)).status_code
            for p in ["/docs", "/openapi.json", "/redoc"]
        ]
    assert anon == [401, 401]
    assert keyed == [404, 404, 404]


async def test_auth_edges(make_agent):
    async with make_agent() as agent:
        wrong = {"Authorization": "Bearer nope"}
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        codes = [
            (await agent.client.post("/mcp", json=ping, headers=wrong)).status_code,
            (await agent.client.post("/mcp/", json=ping)).status_code,
            (await agent.client.post("/a2a/", json=ping)).status_code,
            (await agent.client.post("/health/")).status_code,
        ]
    assert codes == [401, 401, 401, 401]
    assert agent.model.requests == []


async def test_websockets_are_refused(make_agent):
    async with make_agent() as agent:
        await agent.client.get("/health")  # builds the middleware stack
        sent = []
        called = []

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)

        auth = agent.app.middleware_stack
        while not hasattr(auth, "_expected"):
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


async def test_slow_schema_pattern_times_out_as_a_failed_run(make_agent):
    import time

    prd = {"outputFormat": "json", "outputSchema": {"type": "string", "pattern": "(a|aa)+$"}}
    reply = json.dumps("a" * 5000 + "!")
    async with make_agent(replies=[reply], prd=prd) as agent:
        started = time.monotonic()
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
        elapsed = time.monotonic() - started
        run = (await agent.client.get(f"/v1/runs/{r.json()['run_id']}", headers=agent.auth)).json()
    assert elapsed < 5
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The reply couldn't be checked against the output shape in time."
    assert run["status"] == "failed"


async def test_schema_patterns_still_work(make_agent):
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
    async with make_agent(replies=replies, prd=prd) as agent:
        results = [
            (await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)).json()
            for _ in replies
        ]
    assert [r["status"] for r in results] == ["succeeded"] + ["failed"] * 4
    assert results[1]["error"].startswith("The reply didn't match the output schema")


async def test_unsupported_output_schema_is_a_failed_run(make_agent):
    prd = {"outputFormat": "json", "outputSchema": {"type": "object", "anyOf": []}}
    async with make_agent(replies=['{"a": 1}'], prd=prd) as agent:
        r = await agent.client.post("/v1/runs", json={"input": "x"}, headers=agent.auth)
    assert r.json()["status"] == "failed"
    assert "uses 'anyOf', which Zerolag doesn't support" in r.json()["error"]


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
PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
from app.schema import check
schema, instance = json.loads(sys.stdin.read())
print(json.dumps(check(instance, schema)))
"""


@pytest.mark.parametrize("index", range(len(BYPASSES)))
def test_schema_bypasses_are_rejected_fast(index):
    import subprocess
    import sys
    from pathlib import Path

    skeleton = Path(__file__).parents[1] / "skeleton"
    done = subprocess.run(
        [sys.executable, "-c", PROBE, str(skeleton)],
        input=json.dumps(BYPASSES[index]),
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    error = json.loads(done.stdout)
    assert error.startswith("The output schema isn't a valid JSON Schema"), error
    assert "doesn't support" in error or "300 characters" in error, error


def test_property_names_are_names_and_validator_is_pinned():
    import subprocess
    import sys
    from pathlib import Path

    probe = """
import json, sys
sys.path.insert(0, sys.argv[1])
from app.schema import SafeValidator, check
schema = {"properties": {"properties": {"type": "string", "pattern": "(a|aa)+$"}}}
evolved = SafeValidator({}).evolve(schema={"$schema": sys.argv[2], "pattern": "x"})
print(json.dumps([
    check({"properties": "aaa"}, schema),
    check({"properties": "a" * 5000 + "!"}, schema),
    type(evolved) is SafeValidator,
]))
"""
    skeleton = Path(__file__).parents[1] / "skeleton"
    done = subprocess.run(
        [sys.executable, "-c", probe, str(skeleton), D7],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    timed_out = "The reply couldn't be checked against the output shape in time."
    assert json.loads(done.stdout) == [None, timed_out, True]


def _probe(code, *args):
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    skeleton = Path(__file__).parents[1] / "skeleton"
    head = "import json, sys\nsys.path.insert(0, sys.argv[1])\nimport app.schema as m\n"
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        child = subprocess.Popen(
            [sys.executable, "-c", head + code, str(skeleton), *args], stdout=out, stderr=err
        )
        _watch(child, subprocess)
        out.seek(0)
        err.seek(0)
        assert child.returncode == 0, err.read()
        return json.loads(out.read())


def _watch(child, subprocess, secs=5, max_mb=400):
    """Wait for `child`, killing it once it runs longer than `secs` or its resident memory
    passes `max_mb` (macOS can't cap address space, so this polls RSS instead)."""
    import time

    start, peak = time.monotonic(), 0
    while child.poll() is None:
        rss = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(child.pid)], capture_output=True, text=True, check=False
        ).stdout.strip()
        peak = max(peak, int(rss) // 1024 if rss else 0)
        if peak > max_mb or time.monotonic() - start > secs:
            child.kill()
            child.wait()
            pytest.fail(f"child killed: {peak} MB after {time.monotonic() - start:.1f}s")
        time.sleep(0.02)


@pytest.mark.parametrize(
    "pattern",
    ["(?:a{4294967294}){4294967294}", "(?:(?:(?:a{1,1000}){1,1000}){1,1000})$", "a{101}"],
)
def test_counted_repeats_are_rejected_before_compiling(pattern):
    error = _probe(
        "print(json.dumps(m.check('a', {'type': 'string', 'pattern': sys.argv[2]})))", pattern
    )
    assert error == (
        "The output schema isn't a valid JSON Schema: "
        "The pattern repeats too much; keep repeat counts at 100 or less."
    )


def test_one_time_budget_per_check():
    code = """
import time
class Slow:
    error = m.regex.error
    compile = staticmethod(m.regex.compile)
    calls = []
    @staticmethod
    def search(pattern, text, timeout):
        Slow.calls.append(timeout)
        if timeout < 0.4:
            time.sleep(timeout)
            raise TimeoutError
        time.sleep(0.4)
        return object()
m.regex = Slow
schema = {"type": "object", "properties": {f"p{i}": {"pattern": "^a"} for i in range(10)}}
start = time.monotonic()
out = m.check({f"p{i}": "a" for i in range(10)}, schema)
print(json.dumps([out, time.monotonic() - start, Slow.calls]))
"""
    out, secs, calls = _probe(code)
    assert out == "The reply couldn't be checked against the output shape in time."
    assert secs < 2.3
    assert len(calls) < 10 and calls == sorted(calls, reverse=True) and calls[0] <= 2.0


def test_pattern_errors_during_validation_are_caught():
    code = """
m.vet_schema = lambda schema: None
print(json.dumps(m.check("a", {"pattern": "("})))
"""
    assert _probe(code) == (
        "The output schema isn't a valid JSON Schema: The pattern '(' isn't a valid regular "
        "expression"
    )


def test_schema_node_budget():
    schema = {"type": "object", "properties": {f"p{i}": {} for i in range(500)}}
    assert "500" in _probe(
        "print(json.dumps(m.check({}, json.loads(sys.argv[2]))))", json.dumps(schema)
    )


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
    code = """
import time
start = time.monotonic()
out = m.check("ab" * 3000, {"type": "string", "pattern": sys.argv[2]})
print(json.dumps([out, time.monotonic() - start]))
"""
    out, secs = _probe(code, pattern)
    assert out == error
    assert secs < 0.5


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
    code = """
schema = {"type": "string", "pattern": sys.argv[2]}
print(json.dumps([m.check(sys.argv[3], schema), m.check(sys.argv[4], schema)]))
"""
    ok, failed = _probe(code, pattern, good, bad)
    assert ok is None
    assert failed.startswith("The reply didn't match the output schema")


@pytest.mark.parametrize("error", ["MemoryError", "RecursionError"])
@pytest.mark.parametrize("where", ["search", "compile"])
def test_engine_blowups_are_a_plain_failure(error, where):
    code = f"""
class Boom:
    error = m.regex.error
    compile = staticmethod(m.regex.compile)
    search = staticmethod(m.regex.search)
def boom(*args, **kwargs):
    raise {error}
setattr(Boom, "{where}", staticmethod(boom))
m.regex = Boom
print(json.dumps(m.check("a", {{"type": "string", "pattern": "^a"}})))
"""
    assert _probe(code) == "The reply couldn't be checked against the output shape in time."
