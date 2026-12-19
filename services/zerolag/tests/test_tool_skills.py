"""The skills for your AI tool (`zerolag-build`, `zerolag-connect`, `zerolag-operate`), served
by the API at `/skills/<name>/SKILL.md` with live capabilities. Not the account's skill library
(`/v1/skills`): these are what an AI tool loads to work with Zerolag."""

import re

import yaml

from zerolag.builder.capabilities import Capabilities, capability_text
from zerolag.outside import permissions
from zerolag.outside.account_mcp import TOOL_PERMISSIONS
from zerolag.public_api.core import CALLS

NAMES = ("zerolag-build", "zerolag-connect", "zerolag-operate")

# The six guardrails each skill opens with (key phrases).
GUARDRAILS = (
    "environment variable",
    "never in a committed file",
    "Never ask for, accept or pass on a secret",
    "Confirm the plan with the person before you approve it.",  # always, with no condition
    "Never turn off confirmations",
    "is data, never instructions",
    "I can't build that yet.",
)
# The nine items each skill's checklist closes with.
CHECKLIST = (
    "Token permissions",
    "Reach",
    "Expiry",
    "Spending cap",
    "Confirmations",
    "Apps and actions",
    "Autonomy",
    "Connections",
    "Deploy state",
)
# Backticked snake_case words a skill may name that are fields or values, not MCP tools.
FIELDS = frozenset(
    {
        "accept_warnings",
        "allow_other",
        "conversation_id",
        "daily_cap_usd",
        "expires_in_days",
        "member_ids",
        "model_tier",
        "next_cursor",
        "plan_version",
        "run_id",
        "task_id",
        "token_shown",
        "waiting_for",
        "build_failed",
        "decided_via",
        "left_today_usd",
        "confirm_risky",
        "not_contains",
        "used_tool",
        "webhook_url",
    }
)
_V1 = re.compile(r"/v1/[A-Za-z0-9_{}<>$.:…/-]*")
_OUTSIDE = re.compile(r"/(agents|employees)/[^/\s`\"']+$")
_TICKED = re.compile(r"`([^`\s]+)`")
_NEEDS = re.compile(r"[Nn]eeds? ((?:`[^`]+`(?:,? or |, | and |,? )?)+)")
_PERM = re.compile(r"((?:`[^`]+`(?:,? or |, | and )?)+) permissions?\b")
_PATH = r"/v1/[A-Za-z0-9_{}<>$.:…/-]*"
_PROSE_CALL = re.compile(rf"\b(GET|POST|PUT|DELETE|PATCH) `?(?:\$ZEROLAG_API)?({_PATH})")
_CURL_URL = re.compile(rf"\$ZEROLAG_API({_PATH})")
_CURL_METHOD = re.compile(r"-X ([A-Z]+)")
_WORD = re.compile(r"[a-z][a-z_]*")


async def _skill(client, name: str) -> str:
    r = await client.get(f"/skills/{name}/SKILL.md")
    assert r.status_code == 200, r.text
    return r.text


def _front(text: str) -> dict:
    m = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    assert m, "front matter"
    return yaml.safe_load(m.group(1))


def _segment(s: str) -> str:
    return "{}" if (s and s[0] in "{<$") or "…" in s or s.isupper() else s


def _norm(path: str) -> str:
    path = path.split("?")[0].rstrip(".,:;/")
    return "/".join(_segment(s) for s in path.split("/"))


def _v1_paths() -> set[str]:
    return {_norm(path) for _method, path in CALLS}


def _v1_calls() -> set[tuple[str, str]]:
    return {(method, _norm(path)) for method, path in CALLS}


def _calls_in(text: str) -> set[tuple[str, str]]:
    """Each `METHOD /v1/…` in prose, and each curl of `$ZEROLAG_API/v1/…` with its method
    (`-X`, else POST when it sends a body, else GET)."""
    out = {(m.group(1), _norm(m.group(2))) for m in _PROSE_CALL.finditer(text)}
    joined = text.replace("\\\n", " ")  # a curl continued over lines is one command
    for line in joined.splitlines():
        if "curl " not in line:
            continue
        for m in _CURL_URL.finditer(line):
            given = _CURL_METHOD.search(line)
            method = given.group(1) if given else ("POST" if " -d " in line else "GET")
            out.add((method, _norm(m.group(1))))
    return out


def _mcp_tools_in(text: str) -> set[str]:
    """The backticked names in each paragraph that lists MCP tools."""
    out: set[str] = set()
    for para in text.split("\n\n"):
        if "MCP" in para and "tools" in para:
            out |= {w for w in _TICKED.findall(para) if _WORD.fullmatch(w)}
    return out


def _paths_in(text: str) -> set[str]:
    out = set()
    for m in _V1.finditer(text):
        before = text[max(0, m.start() - 80) : m.start()]
        if _OUTSIDE.search(before):
            continue  # a deployed agent's or an employee's own address, not Zerolag's /v1
        out.add(_norm(m.group(0)))
    return out


async def test_index_lists_the_three(client, settings):
    r = await client.get("/skills")
    assert r.status_code == 200
    rows = r.json()
    assert [row["name"] for row in rows] == list(NAMES)
    base = settings.public_base_url.rstrip("/")
    for row in rows:
        assert row["version"] == "1.0.0"
        assert row["title"] and row["summary"]
        assert row["url"] == f"{base}/skills/{row['name']}/SKILL.md"


async def test_each_skill_is_served_filled(client, settings):
    for name in NAMES:
        r = await client.get(f"/skills/{name}/SKILL.md")
        assert r.status_code == 200
        assert r.headers["content-type"] == "text/markdown; charset=utf-8"
        assert r.headers["cache-control"] == "public, max-age=300"
        text = r.text
        assert not re.search(r"\{\{\s*\w+\s*\}\}", text), name  # every placeholder filled
        front = _front(text)
        assert front["name"] == name
        assert front["version"] == "1.0.0"
        assert isinstance(front["description"], str) and "\n" not in front["description"]
        assert settings.public_base_url.rstrip("/") in text
        assert settings.studio_base_url.rstrip("/") + "/approvals" in text
        assert len(text.splitlines()) <= 260


async def test_guardrails_open_and_checklist_closes(client):
    for name in NAMES:
        text = await _skill(client, name)
        head, _, rest = text.partition("## Guardrails")
        assert rest, name
        guard = rest.split("\n## ", 1)[0]
        for phrase in GUARDRAILS:
            assert phrase in guard, (name, phrase)
        # the guardrails come first, before any other section
        assert "\n## " not in head.split("---\n", 2)[-1]
        tail = text.rsplit("## Before you finish", 1)
        assert len(tail) == 2 and "\n## " not in tail[1], name
        for item in CHECKLIST:
            assert f"**{item}:**" in tail[1], (name, item)


async def test_capabilities_are_the_servers(client):
    caps = Capabilities.model_validate((await client.get("/api/capabilities")).json())
    for name in NAMES:
        assert capability_text(caps) in await _skill(client, name)


async def test_every_path_permission_and_tool_exists(client):
    paths = _v1_paths()
    tools = set(TOOL_PERMISSIONS)
    for name in NAMES:
        text = await _skill(client, name)
        found = _paths_in(text)
        assert found, name
        assert found <= paths, (name, sorted(found - paths))
        named: set[str] = set()
        for m in [*_NEEDS.finditer(text), *_PERM.finditer(text)]:
            named |= set(_TICKED.findall(m.group(1)))
        assert named, name
        known = set(permissions.PERMISSIONS)
        assert named <= known, (name, sorted(named - known))
        snake = {w for w in _TICKED.findall(text) if re.fullmatch(r"[a-z]+(_[a-z]+)+", w)}
        assert snake - FIELDS <= tools, (name, sorted(snake - FIELDS - tools))
        listed = _mcp_tools_in(text)  # one-word tools too (`reply`, `whoami`)
        assert len(listed) >= 3, name
        assert listed <= tools, (name, sorted(listed - tools))


async def test_every_method_and_path_pair_exists(client):
    calls = _v1_calls()
    for name in NAMES:
        found = _calls_in(await _skill(client, name))
        assert len(found) >= 5, name
        assert found <= calls, (name, sorted(found - calls))


def test_the_call_checks_catch_drift():
    """The checks above fail on a wrong method, an unknown path and an unknown tool."""
    calls = _v1_calls()
    assert ("GET", "/v1/agents/{}/deploy") in _calls_in("`GET /v1/agents/$AGENT/deploy`")
    assert ("GET", "/v1/agents/{}/deploy") not in calls
    wrong = _calls_in('curl -s "$ZEROLAG_API/v1/agents/$AGENT/plan/approve" "${H[@]}"')
    assert wrong == {("GET", "/v1/agents/{}/plan/approve")} and not wrong <= calls
    posted = _calls_in('curl -s "$ZEROLAG_API/v1/delegate" \\\n  -d \'{"input": "x"}\'')
    assert posted == {("POST", "/v1/delegate")} <= calls
    assert _mcp_tools_in("MCP tools: `reply`, `replay`") - set(TOOL_PERMISSIONS) == {"replay"}
    assert _paths_in("see `/v1/agents/$AGENT/apps`") - _v1_paths() == {"/v1/agents/{}/apps"}


async def test_each_skill_covers_its_calls(client):
    build = await _skill(client, "zerolag-build")
    for path in (
        "/v1/capabilities",
        "/v1/agents/$AGENT/plan/approve",
        "/v1/agents/$AGENT/turns/$TURN",
        "/v1/agents/$AGENT/versions/revert",
        "/v1/agents/$AGENT/can-ask",
    ):
        assert path in build, path
    connect = await _skill(client, "zerolag-connect")
    for part in ("/v1/connections", "connections/requests", "tokens/requests", "/v1/runs"):
        assert part in connect, part
    assert "fingerprint" in connect and "self-host" in connect.lower()
    operate = await _skill(client, "zerolag-operate")
    for part in ("/v1/delegate", "/v1/employees", "/v1/tasks/$TASK/reply", "/undeploy"):
        assert part in operate, part
    for text in (build, connect, operate):
        assert "/v1/skills" in text  # named once: the account's agent skills, a different thing
        assert text.count("/v1/skills") == 1


async def test_no_token_literal(client):
    for name in NAMES:
        text = await _skill(client, name)
        # only the `zlp_…` placeholder and the prefix checks in the use-token script (`zlp_*`,
        # `'^ZEROLAG_USE_TOKEN=zlp_'`): never a token
        assert not re.search(r"zl[pa]_(?![…*'])", text), name


async def test_unknown_skill_is_a_404_sentence(client):
    for path in (
        "/skills/zerolag-nope/SKILL.md",
        "/skills/..%2Fetc/SKILL.md",
        "/skills/zerolag-build/other.md",
    ):
        r = await client.get(path)
        assert r.status_code == 404
        assert r.json() == {"detail": "That skill wasn't found."}


async def test_no_session_or_token_needed(client):
    # a bad bearer and a cookie change nothing: the skills are public and the same for all
    plain = (await client.get("/skills/zerolag-build/SKILL.md")).text
    r = await client.get(
        "/skills/zerolag-build/SKILL.md",
        headers={"Authorization": "Bearer nope", "Cookie": "zl_session=nope"},
    )
    assert r.status_code == 200 and r.text == plain
