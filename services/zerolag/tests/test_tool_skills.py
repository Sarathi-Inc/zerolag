"""The skills for your AI tool (`zerolag-build`, `zerolag-connect`, `zerolag-operate`,
`zerolag-company-setup`), served
by the API at `/skills/<name>/SKILL.md` with live capabilities. Not the account's skill library
(`/v1/skills`): these are what an AI tool loads to work with Zerolag."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import yaml

from zerolag.builder.capabilities import Capabilities, capability_text
from zerolag.outside import permissions
from zerolag.outside.account_mcp import TOOL_PERMISSIONS
from zerolag.public_api.core import CALLS
from zerolag.tool_skills import routes as tool_skill_routes
from zerolag.versions.cases import check_case

NAMES = ("zerolag-build", "zerolag-connect", "zerolag-operate", "zerolag-company-setup")
SETUP = "zerolag-company-setup"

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
        "owner_daily_cap_usd",
        "token_daily_cap_usd",
        "writing_tests",
        "already_asked",
        "expires_in_days",
        "member_ids",
        "model_tier",
        "next_cursor",
        "plan_version",
        "run_id",
        "task_id",
        "token_shown",
        "token_ready",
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
_METHODS = "GET|POST|PUT|DELETE|PATCH"
# The helpers: `bash zl.sh METHOD /v1/…` and `bash zl-wait.sh /v1/…` (a GET)
_HELPER = re.compile(rf"\bzl\.sh ({_METHODS}) ({_PATH})")
_HELPER_ANY = re.compile(r"\bbash zl\.sh\b(?! METHOD)")
_WAIT = re.compile(rf"\bzl-wait\.sh ({_PATH})")
_WAIT_ANY = re.compile(r"\bbash zl-wait\.sh\b(?! PATH)")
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
    """Each `METHOD /v1/…` in prose, each helper call (`bash zl.sh METHOD /v1/…`, and
    `bash zl-wait.sh /v1/…`, a GET), and each curl of `$ZEROLAG_API/v1/…` with its method
    (`-X`, else POST when it sends a body, else GET)."""
    out = {(m.group(1), _norm(m.group(2))) for m in _PROSE_CALL.finditer(text)}
    out |= {(m.group(1), _norm(m.group(2))) for m in _HELPER.finditer(text)}
    out |= {("GET", _norm(m.group(1))) for m in _WAIT.finditer(text)}
    joined = text.replace("\\\n", " ")  # a curl continued over lines is one command
    for line in joined.splitlines():
        if "curl " not in line:
            continue
        for m in _CURL_URL.finditer(line):
            given = _CURL_METHOD.search(line)
            method = given.group(1) if given else ("POST" if " -d " in line else "GET")
            out.add((method, _norm(m.group(1))))
    return out


def _unchecked_helper_calls(text: str) -> list[str]:
    """Helper calls the checks above can't read: a `bash zl.sh` with no method and `/v1` path,
    or a `bash zl-wait.sh` with no `/v1` path. Each must be none, so every call is checked."""
    out = []
    for line in text.replace("\\\n", " ").splitlines():
        for m in _HELPER_ANY.finditer(line):
            if not _HELPER.match(line, m.start() + len("bash ")):
                out.append(line.strip())
        for m in _WAIT_ANY.finditer(line):
            if not _WAIT.match(line, m.start() + len("bash ")):
                out.append(line.strip())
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


async def test_index_lists_the_four(client, settings):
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
        assert len(text.splitlines()) <= 300  # the helper scripts are about 45 of these


async def test_served_sizes(client):
    """zerolag-build stays short enough to read whole; company setup points to the other
    skills instead of repeating them."""
    caps = Capabilities.model_validate((await client.get("/api/capabilities")).json())
    filled = capability_text(caps)

    async def size(name: str) -> int:
        """Served lines with the capability text as one line: a new "Not yet" entry on the
        server can't fail this (the 300-line served cap above still counts it)."""
        text = await _skill(client, name)
        assert filled in text, name
        return len(text.replace(filled, "{{capabilities}}").splitlines())

    # 260 and 200 served lines with today's 20-line capability text
    assert await size("zerolag-build") <= 241
    assert await size(SETUP) <= 181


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
        text = await _skill(client, name)
        found = _calls_in(text)
        assert len(found) >= 5, name
        assert found <= calls, (name, sorted(found - calls))
        assert _unchecked_helper_calls(text) == [], name
        assert "${H[@]}" not in text.split("## Use tokens", 1)[0], name  # the helper, not H=(…)


def test_the_call_checks_catch_drift():
    """The checks above fail on a wrong method, an unknown path and an unknown tool."""
    calls = _v1_calls()
    assert ("GET", "/v1/agents/{}/deploy") in _calls_in("`GET /v1/agents/$AGENT/deploy`")
    assert ("GET", "/v1/agents/{}/deploy") not in calls
    wrong = _calls_in('curl -s "$ZEROLAG_API/v1/agents/$AGENT/plan/approve" "${H[@]}"')
    assert wrong == {("GET", "/v1/agents/{}/plan/approve")} and not wrong <= calls
    posted = _calls_in('curl -s "$ZEROLAG_API/v1/delegate" \\\n  -d \'{"input": "x"}\'')
    assert posted == {("POST", "/v1/delegate")} <= calls
    helper = _calls_in("bash zl.sh PUT /v1/agents/AGENT/plan/approve '{}'")
    assert helper == {("PUT", "/v1/agents/{}/plan/approve")} and not helper <= calls
    assert _calls_in("bash zl-wait.sh /v1/agents/AGENT/deploy .status 'x' 5") == {
        ("GET", "/v1/agents/{}/deploy")
    }
    assert _unchecked_helper_calls("bash zl.sh /v1/me") == ["bash zl.sh /v1/me"]
    no_path = "bash zl-wait.sh me .status x"
    assert _unchecked_helper_calls(no_path) == [no_path]
    assert _unchecked_helper_calls("bash zl.sh GET /v1/me; bash zl-wait.sh /v1/me .x y") == []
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


async def test_build_skill_covers_the_live_runs_lessons(client):
    """From the company setup live run: the test writer's cost and slot, an employee's plan
    examples, a yes with a change, documents uploaded in Zerolag, and the two caps."""
    build = await _skill(client, "zerolag-build")
    assert "`writing_tests`" in build and "about $1 to $2 for an AI employee" in build
    assert "`examples` become saved tests only for a chat or io agent" in build
    assert "get a yes for that version before approving" in build
    assert "/agents/$AGENT/setup" in build and "not the agent's fault" in build
    assert "`owner_daily_cap_usd`" in build and "`token_daily_cap_usd`" in build


async def test_company_setup_drives_the_other_skills(client):
    text = await _skill(client, SETUP)
    guard = text.partition("## Guardrails")[2].split("\n## ", 1)[0]
    for phrase in (
        "Build one agent at a time",
        "Nothing is built before the person says yes to the roster",
    ):
        assert phrase in guard, phrase
    # the sections, in order
    heads = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert heads == [
        "Guardrails",
        "Before you start",
        "The interview",
        "The roster",
        "The yes",
        "Build each one",
        "When something fails or is declined",
        "Before you finish",
    ]
    # it names the other skills for call details and copies none of them
    for other in ("zerolag-build", "zerolag-connect", "zerolag-operate"):
        assert other in text, other
    assert tool_skill_routes.script("zl.sh") not in text
    assert tool_skill_routes.script("zl-wait.sh") not in text
    assert '{"case":' not in text and "save-use-token.sh trq_" not in text
    for path in ("/v1/capabilities", "/v1/connections", "/v1/agents", "/v1/me"):
        assert path in text, path
    # the roster table's columns
    header = next(line for line in text.splitlines() if line.startswith("| Name |"))
    cols = [c.strip() for c in header.strip("|").split("|")]
    assert cols == ["Name", "Kind", "What it does", "Apps", "Waits for approval", "Used by"]
    for kind in ("AI employee", "chat agent", "input → output agent", "long task", "team lead"):
        assert kind in text, kind
    # a no or a change builds nothing new; a failure is noted and skipped, never looped
    assert "builds nothing new until the revised roster gets a yes" in text
    assert "note it in the checklist and move on to the next one" in text
    assert "Never retry in a loop" in text
    # a team reuses the members built for it; a missing connection is not a failed test
    build = text.split("## Build each one", 1)[1].split("\n## ", 1)[0]
    assert "as an existing agent, not a new one" in build
    assert build.index("missing app connection") < build.index("Test it once")
    assert "is not a failure" in build
    assert "I can't build that yet." in text.split("## The roster", 1)[1]
    interview = text.split("## The interview", 1)[1].split("\n## ", 1)[0]
    assert "one question at a time" in interview and "at most eight" in interview
    # roles and who uses what are always asked, and "Used by" is never guessed
    assert "always ask 1 and 5" in interview and "head-count alone" in interview
    assert "1. The roles in the firm" in interview and "5. Who would use each helper" in interview
    assert '"Used by" comes from their answers, never from a guess' in interview
    # one ask per app; requests re-read before reporting; the test writer waited for
    assert "Ask once per app for the whole roster" in build
    assert "Re-read each open request (`GET /v1/requests/$REQUEST`)" in build
    assert "writing_tests" in build and "/setup" in build
    # the firm-wide checklist, before the nine items
    tail = text.rsplit("## Before you finish", 1)[1]
    for item in (
        "Sign-ins and keys",
        "Requests waiting",
        "Use tokens to place",
        "Not deployed yet",
    ):
        assert f"**{item}:**" in tail, item
    assert "/connections" in tail and "/approvals" in tail  # with links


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


# --- the Studio's copies, and the helper scripts -------------------------------------------

STUDIO_DOCS = Path(__file__).parents[3] / "apps" / "studio" / "lib" / "docs.ts"


def test_the_studio_docs_copy_the_skills():
    """`apps/studio/lib/docs.ts` keeps copies of the skills' names (`SKILL_DOES`) and their
    closing checklist (`SETTINGS_CHECKLIST`): change them there when these change."""
    ts = STUDIO_DOCS.read_text(encoding="utf-8")
    does = ts.split("export const SKILL_DOES", 1)[1].split("};", 1)[0]
    assert tuple(re.findall(r'^\s+"([a-z-]+)":', does, re.MULTILINE)) == NAMES
    assert NAMES == tool_skill_routes.NAMES
    checklist = ts.split("export const SETTINGS_CHECKLIST", 1)[1].split("];", 1)[0]
    assert tuple(re.findall(r'label: "([^"]+)"', checklist)) == CHECKLIST


def _fake_curl(
    tmp_path: Path, answer: str, code: int = 202, headers: str = "", fail: int = 0
) -> dict[str, str]:
    """A PATH whose `curl` records its arguments (one per line) and the config it reads on
    stdin (`-K -`), writes `headers` to a `-D` file and prints `answer`, then `code`, the way
    `-w '\\n%{http_code}'` does. With `fail` it exits with that code instead (28: timed out)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (tmp_path / "headers").write_text(headers)
    (tmp_path / "answer").write_text(answer)
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/args"\n'
        'prev=""\n'
        'for a in "$@"; do\n'
        f'  [ "$prev" = -K ] && [ "$a" = - ] && cat > "{tmp_path}/config"\n'
        f'  [ "$prev" = -D ] && cat "{tmp_path}/headers" > "$a"\n'
        "  prev=$a\n"
        "done\n"
        f"[ {fail} = 0 ] || exit {fail}\n"
        f'cat "{tmp_path}/answer"; printf "\\n{code}"\n'
    )
    curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}


TOKEN = "zlp_not_a_real_token"


def _helpers(tmp_path: Path) -> None:
    for name in ("zl.sh", "zl-wait.sh"):
        (tmp_path / name).write_text(tool_skill_routes.script(name))


def _env(tmp_path: Path, answer: str, **kw) -> dict[str, str]:
    return {**_fake_curl(tmp_path, answer, **kw), "ZEROLAG_API": "http://api.test",
            "ZEROLAG_TOKEN": TOKEN}  # fmt: skip


def _bash(tmp_path: Path, env: dict[str, str], *args: str, shell: str = "bash"):
    return subprocess.run([shell, *args], env=env, capture_output=True, text=True,
                          check=False, timeout=60, cwd=tmp_path)  # fmt: skip


def test_zl_sh_makes_one_call_and_never_prints_the_token(tmp_path):
    _helpers(tmp_path)
    env = _env(tmp_path, '{"ok": true}')
    run = _bash(tmp_path, env, "zl.sh", "POST", "/v1/agents", '{"message": "x"}', "key-1")
    assert run.returncode == 0, run.stderr
    assert run.stdout == '{"ok": true}\n' and run.stderr == "HTTP 202\n"
    args = (tmp_path / "args").read_text().splitlines()
    assert args[args.index("-X") + 1] == "POST" and args[-1] == "http://api.test/v1/agents"
    assert '{"message": "x"}' in args and "Idempotency-Key: key-1" in args
    assert args[args.index("--connect-timeout") + 1] == "10"
    assert args[args.index("--max-time") + 1] == "60"
    # the token goes on stdin, never in curl's arguments (other processes can read those)
    assert not any(TOKEN in a for a in args)
    config = (tmp_path / "config").read_text()
    assert config == f'header = "Authorization: Bearer {TOKEN}"\n'
    assert TOKEN not in run.stdout + run.stderr
    # no token: a plain sentence, and no call
    (tmp_path / "args").unlink()
    env.pop("ZEROLAG_TOKEN")
    run = _bash(tmp_path, env, "zl.sh", "GET", "/v1/me")
    assert run.returncode != 0 and "ZEROLAG_TOKEN" in run.stderr
    assert not (tmp_path / "args").exists()


def test_zl_sh_exits_1_on_a_refusal_and_says_when_to_retry(tmp_path):
    _helpers(tmp_path)
    refused = '{"detail": "That token isn\'t valid."}'
    run = _bash(tmp_path, _env(tmp_path, refused, code=401), "zl.sh", "GET", "/v1/me")
    assert (run.returncode, run.stdout, run.stderr) == (1, refused + "\n", "HTTP 401\n")
    busy = '{"detail": "This token has used its 10 builder turns this hour. Try again later."}'
    env = _env(tmp_path, busy, code=429, headers="HTTP/1.1 429\r\nretry-after: 1800\r\n\r\n")
    run = _bash(tmp_path, env, "zl.sh", "POST", "/v1/agents/prj_1/messages", '{"message": "x"}')
    assert run.returncode == 1 and run.stdout == busy + "\n"
    assert run.stderr == "HTTP 429\nRetry-After: 1800 seconds\n"
    assert TOKEN not in run.stdout + run.stderr
    run = _bash(tmp_path, _env(tmp_path, "", fail=28), "zl.sh", "GET", "/v1/me")
    assert run.returncode == 1 and "timed out" in run.stderr and TOKEN not in run.stderr


def test_zl_wait_sh_stops_at_a_wanted_value(tmp_path):
    _helpers(tmp_path)
    env = _env(tmp_path, '{"status": "ready"}')
    run = _bash(tmp_path, env, "zl-wait.sh", "/v1/agents/prj_1", ".status", "ready build_failed")
    assert (run.returncode, run.stdout) == (0, "ready\n"), run.stderr


def test_zl_wait_sh_stops_on_a_refusal(tmp_path):
    """A 401 or 404 is not an empty value (`"free"`): it stops at once and says why."""
    _helpers(tmp_path)
    gone = '{"detail": "That agent wasn\'t found."}'
    for code in (401, 404):
        env = _env(tmp_path, gone, code=code)
        run = _bash(tmp_path, env, "zl-wait.sh", "/v1/agents/prj_1/tests",
                    '.running.status // "free"', "free")  # fmt: skip
        assert run.returncode == 1 and run.stdout == "", run.stderr
        assert gone in run.stderr and f"HTTP {code}" in run.stderr


def test_zl_wait_sh_needs_jq(tmp_path):
    _helpers(tmp_path)
    env = _env(tmp_path, '{"status": "ready"}')
    bin_dir = tmp_path / "bin"
    for tool in (
        "bash",
        "date",
        "dirname",
        "sed",
        "mktemp",
        "rm",
        "tail",
        "cat",
        "tr",
        "sleep",
        "grep",
        "cut",
    ):
        found = subprocess.run(["which", tool], capture_output=True, text=True, check=False)
        if found.returncode == 0:
            (bin_dir / tool).symlink_to(found.stdout.strip())
    env["PATH"] = str(bin_dir)  # curl and the basics, no jq
    run = _bash(tmp_path, env, "zl-wait.sh", "/v1/agents/prj_1", ".status", "ready",
                shell=str(bin_dir / "bash"))  # fmt: skip
    assert run.returncode == 1 and "jq is needed" in run.stderr


def _save_script(tmp_path: Path) -> Path:
    text = tool_skill_routes._source("zerolag-connect")  # the script has no placeholder
    body = text.split("```bash\n#!/usr/bin/env bash\nset -u\nREQUEST=", 1)[1].split("```", 1)[0]
    script = tmp_path / "save-use-token.sh"
    script.write_text("#!/usr/bin/env bash\nset -u\nREQUEST=" + body)
    return script


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".gitignore").write_text(".env\n")
    return repo


def test_save_use_token_takes_the_request_id_as_its_argument(tmp_path):
    script = _save_script(tmp_path)
    repo = _repo(tmp_path)
    token = "zlp_" + "a" * 20
    env = {
        **_fake_curl(
            tmp_path, f'{{"status": "approved", "result": {{"token": "{token}"}}}}', code=200
        ),
        "ZEROLAG_API": "http://api.test",
        "ZEROLAG_TOKEN": "zlp_personal",
    }
    run = subprocess.run(["bash", str(script)], cwd=repo, env=env, capture_output=True,
                         text=True, check=False)  # fmt: skip
    assert run.returncode != 0 and "request id" in run.stderr  # no id: nothing read
    assert not (tmp_path / "args").exists()
    run = subprocess.run(["bash", str(script), "trq_1"], cwd=repo, env=env,
                         capture_output=True, text=True, check=False)  # fmt: skip
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout == "Saved the use token to .env.\n" and token not in run.stderr
    assert (repo / ".env").read_text() == f"ZEROLAG_USE_TOKEN={token}\n"
    assert stat.S_IMODE((repo / ".env").stat().st_mode) == 0o600
    args = (tmp_path / "args").read_text().splitlines()
    assert args[-1] == "http://api.test/v1/requests/trq_1?reveal=token"  # the one reveal
    assert args[args.index("--max-time") + 1] == "60"
    assert not any("zlp_personal" in a for a in args)  # on stdin, never in the arguments
    assert "zlp_personal" in (tmp_path / "config").read_text()


def test_save_use_token_stops_on_a_refusal(tmp_path):
    script = _save_script(tmp_path)
    repo = _repo(tmp_path)
    env = {**_fake_curl(tmp_path, '{"detail": "That token isn\'t valid."}', code=401),
           "ZEROLAG_API": "http://api.test", "ZEROLAG_TOKEN": "zlp_personal"}  # fmt: skip
    run = subprocess.run(["bash", str(script), "trq_1"], cwd=repo, env=env,
                         capture_output=True, text=True, check=False, timeout=30)  # fmt: skip
    assert run.returncode == 1 and "HTTP 401" in run.stdout
    assert not (repo / ".env").exists()


# --- the test cases the skills show ----------------------------------------------------------


def _cases_in(text: str) -> list[dict]:
    """Each `{"case": …}` the skill shows (an `…` placeholder read as text)."""
    found, decoder, at = [], json.JSONDecoder(), 0
    while (at := text.find('{"case":', at)) != -1:
        case, end = decoder.raw_decode(text.replace("…", "x"), at)
        found.append(case["case"])
        at = end
    return found


def _valid(case: dict, template: str) -> bool:
    try:
        check_case(case, {"template": template, "tools": []})
    except ValueError:
        return False
    return True


def test_each_test_case_the_skills_show_is_valid_for_its_kind():
    """An agent's case (chat, io) takes `example`; an AI employee's refuses it. Each case shown
    passes the real validator for exactly one of the two, and each skill that adds tests shows
    both."""
    for name in ("zerolag-build", "zerolag-operate"):
        cases = _cases_in(tool_skill_routes._source(name))
        kinds = set()
        for case in cases:
            agent = all(_valid(case, t) for t in ("chat", "io"))
            employee = _valid(case, "employee")
            assert agent != employee, (name, case)
            assert agent == ("example" in case), (name, case)
            kinds.add("agent" if agent else "employee")
        assert kinds == {"agent", "employee"}, name
        assert "copy the shape" not in tool_skill_routes._source(name).lower()
