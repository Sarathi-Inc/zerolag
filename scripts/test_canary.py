"""Live canaries for the catalog's piece connectors (#103): opt-in, against the real APIs.

The conformance tests (test_pieces.py) script each provider's answers. These check
the provider still answers the way the catalog says: each action runs through the
real runner, limited to the catalog's egress hosts, and its output must match the
catalog's output schema. Run them before adopting a new piece version, and now and
then to catch a provider changing its API.

Off unless AGENT_BUILDER_CANARY=1. Each connector runs only if its settings are set,
and only reads unless AGENT_BUILDER_CANARY_WRITES=1, which sends one real message per
connector, to the destinations below (use test accounts):

    AGENT_BUILDER_CANARY=1 \\
    CANARY_RESEND_API_KEY=re_...  CANARY_RESEND_FROM=canary@your-verified-domain \\
    CANARY_GMAIL_TOKEN=ya29...    CANARY_GMAIL_TO=you@example.com \\
    CANARY_SLACK_TOKEN=xoxb-...   CANARY_SLACK_CHANNEL=canary  (a channel the bot is in) \\
    CANARY_GITHUB_TOKEN=gho_...   CANARY_GITHUB_REPO=owner/repo  CANARY_GITHUB_ISSUE=1 \\
    uv run pytest scripts/test_canary.py -v

Tokens are access tokens with the catalog's scopes (an OAuth playground, a Slack bot
token, a GitHub token with `repo`). Resend's writes go to delivered@resend.dev, its
test address, which needs no recipient. Nothing here is printed or kept.
"""

import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "connectors" / "pieces.lock"
DIST = ROOT / "runtime" / "piece-runtime" / "pieces"
CATALOG = load_catalog(ROOT / "connectors" / "catalog")
ENV = os.environ.get
pytestmark = pytest.mark.skipif(
    ENV("AGENT_BUILDER_CANARY") != "1", reason="live canaries are opt-in"
)
WRITES = ENV("AGENT_BUILDER_CANARY_WRITES") == "1"


def needs(*names: str) -> None:
    missing = [n for n in names if not ENV(n)]
    if missing:
        pytest.skip(f"set {', '.join(missing)}")
    if shutil.which("node") is None:
        pytest.skip("needs Node")


def live(connector: str, action: str, credential: dict, props: dict) -> dict:
    """One action against the real provider; asserts its output matches the catalog."""
    entry = CATALOG.latest(connector)
    assert entry is not None
    catalog_action = entry.actions[action]
    lock = json.loads(LOCK.read_text())["pieces"]
    [piece] = [name for name, item in lock.items() if item["package"] == entry.source]
    if not (DIST / lock[piece]["bundle"]).exists():
        pytest.skip("build the pieces first (scripts/build_pieces.py)")
    job = {
        "piece": piece,
        "action": catalog_action.binding,
        "credential": credential,
        "props": props,
        "writes": catalog_action.writes,
        "live": True,
        "egress": list(entry.egress),
    }
    out = subprocess.run(  # noqa: S603 - our own runner
        ["node", str(ROOT / "runtime/piece-runtime/src/conformance.js")],  # noqa: S607
        input=json.dumps({"lock": str(LOCK), "dir": str(DIST), "jobs": [job]}),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    [result] = json.loads(out.stdout)
    # The error only: never the output, which is someone's mail or messages.
    assert result["ok"], f"{connector}.{action}: {result.get('error')}"
    errors = list(Draft202012Validator(catalog_action.output_schema).iter_errors(result["output"]))
    assert not errors, (
        f"{connector}.{action}: output doesn't match the catalog: {errors[0].message}"
    )
    return result["output"]


def oauth(name: str) -> dict:
    return {"type": "oauth2", "access_token": ENV(name)}


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def test_resend():
    needs("CANARY_RESEND_API_KEY", "CANARY_RESEND_FROM")
    if not WRITES:
        pytest.skip("Resend's only read needs a sent email: set AGENT_BUILDER_CANARY_WRITES=1")
    key = {"type": "api_key", "api_key": ENV("CANARY_RESEND_API_KEY")}
    sent = live(
        "resend",
        "emails.send",
        key,
        {
            "from": ENV("CANARY_RESEND_FROM"),
            "to": ["delivered@resend.dev"],
            "subject": f"agent-builder canary {stamp()}",
            "content_type": "text",
            "content": "A live canary from agent-builder's test suite.",
        },
    )
    time.sleep(2)
    live("resend", "emails.get", key, {"email_id": sent["body"]["id"]})


def test_gmail():
    needs("CANARY_GMAIL_TOKEN", "CANARY_GMAIL_TO")
    token = oauth("CANARY_GMAIL_TOKEN")
    found = live("gmail", "messages.search", token, {"max_results": 1})
    if found["found"]:
        live("gmail", "messages.get", token, {"message_id": found["results"]["messages"][0]["id"]})
    if WRITES:
        live(
            "gmail",
            "messages.send",
            token,
            {
                "receiver": [ENV("CANARY_GMAIL_TO")],
                "subject": f"agent-builder canary {stamp()}",
                "body_type": "plain_text",
                "body": "A live canary from agent-builder's test suite.",
            },
        )


def test_slack():
    needs("CANARY_SLACK_TOKEN", "CANARY_SLACK_CHANNEL")
    token = oauth("CANARY_SLACK_TOKEN")
    channel = live("slack", "channels.find", token, {"name": ENV("CANARY_SLACK_CHANNEL")})
    since = (datetime.now(UTC) - timedelta(days=1)).timestamp()
    live("slack", "channels.history", token, {"channel": channel["id"], "oldest": since})
    if WRITES:
        live(
            "slack",
            "messages.post",
            token,
            {"channel": channel["id"], "text": f"agent-builder canary {stamp()}"},
        )


def test_github():
    needs("CANARY_GITHUB_TOKEN", "CANARY_GITHUB_REPO", "CANARY_GITHUB_ISSUE")
    token = oauth("CANARY_GITHUB_TOKEN")
    owner, repo = ENV("CANARY_GITHUB_REPO", "").split("/", 1)
    issue = int(ENV("CANARY_GITHUB_ISSUE", "0"))
    since = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    live("github", "issues.get", token, {"owner": owner, "repo": repo, "issue_number": issue})
    live("github", "issues.list", token, {"owner": owner, "repo": repo, "since": since})
    if WRITES:
        live(
            "github",
            "issues.comment",
            token,
            {
                "owner": owner,
                "repo": repo,
                "issue_number": issue,
                "body": f"agent-builder canary {stamp()}",
            },
        )
