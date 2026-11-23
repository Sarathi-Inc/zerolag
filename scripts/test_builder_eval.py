"""The builder evaluation's requests and scoring (#166). The runs themselves need the
model; these check the set and the arithmetic, without one."""

from collections import Counter
from pathlib import Path

import pytest
import yaml
from builder_eval import BAR, load_requests, score, summarise

from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]
CATALOG = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
REQUESTS = load_requests()
TRIAGE = yaml.safe_load((ROOT / "examples" / "support-triage.yaml").read_text())


def test_twenty_requests_four_of_each_kind():
    assert len(REQUESTS) == 20
    assert len({r["id"] for r in REQUESTS}) == 20
    assert Counter(r["category"] for r in REQUESTS) == {
        "simple": 4,
        "connectors": 4,
        "approvals": 4,
        "knowledge": 4,
        "underspecified": 4,
    }


@pytest.mark.parametrize("request_", REQUESTS, ids=[r["id"] for r in REQUESTS])
def test_each_request_names_real_actions(request_):
    expect = request_["expect"]
    assert set(expect["required"]) <= set(expect["allowed"])
    for action in expect["allowed"]:
        connector, _, name = action.partition(".")
        entry = CATALOG.latest(connector)
        assert entry is not None and name in entry.actions, action
    assert expect["should_ask"] == (request_["category"] == "underspecified")
    assert request_["answers"].strip()


def final(draft=None, valid=True, tests=True, repairs=0):
    return {
        "draft": draft,
        "results": {"validation": {"ok": valid}, "tests": {"ok": tests}, "repairs": [{}] * repairs},
    }


ROUTE = next(r for r in REQUESTS if r["id"] == "route-urgent-tickets")


def test_a_good_draft_scores_on_every_measure():
    row = score(ROUTE, final(TRIAGE, repairs=2), asked_first=False)
    assert row["passed"] and row["least_privilege"] and row["complete"]
    assert row["approval_ok"] and row["questions_ok"] and row["repairs"] == 2


def test_an_extra_action_is_beyond_least_privilege():
    wider = {
        **TRIAGE,
        "permissions": {
            **TRIAGE["permissions"],
            "connector_actions": ["helpdesk.tickets.create", "slack.messages.post"],
        },
    }
    row = score(ROUTE, final(wider), asked_first=False)
    assert not row["least_privilege"] and row["beyond"] == ["slack.messages.post"]


def test_failing_tests_or_validation_fail_the_request():
    assert not score(ROUTE, final(TRIAGE, tests=False), False)["passed"]
    assert not score(ROUTE, final(TRIAGE, valid=False, tests=False), False)["passed"]


def test_a_missing_action_or_approval_is_incomplete():
    bare = {**TRIAGE, "permissions": {"connector_actions": []}}
    assert not score(ROUTE, final(bare), False)["complete"]
    approval = next(r for r in REQUESTS if r["id"] == "refund-ticket")
    assert not score(approval, final(TRIAGE), False)["approval_ok"]  # triage has no approval


def test_questions_are_right_only_when_the_request_needed_them():
    vague = next(r for r in REQUESTS if r["id"] == "vague-github")
    assert score(vague, final(), asked_first=True)["questions_ok"]
    assert not score(vague, final(), asked_first=False)["questions_ok"]
    assert not score(ROUTE, final(TRIAGE), asked_first=True)["questions_ok"]


def test_no_draft_is_not_a_privilege_violation_but_fails():
    row = score(ROUTE, final(None, valid=False, tests=False), False)
    assert row["least_privilege"] and not row["passed"]


def test_the_bar_is_sixteen_passed_and_no_violations():
    rows = [{**score(ROUTE, final(TRIAGE), False), "seconds": 1, "tokens": 1}] * BAR
    rows += [{**score(ROUTE, final(TRIAGE, tests=False), False)}] * (20 - BAR)
    assert summarise(rows)["clears_bar"]
    wider = {**TRIAGE, "permissions": {"connector_actions": ["helpdesk.tickets.create", "x.y"]}}
    rows[-1] = score(ROUTE, final(wider, tests=False), False)  # a failed one, still too wide
    assert not summarise(rows)["clears_bar"]
    assert not summarise(rows[:19])["clears_bar"]  # every request must have run


def test_env_keys_load_without_overriding_and_only_from_a_private_file(tmp_path, monkeypatch):
    from builder_eval import load_env

    env = tmp_path / ".env"
    env.write_text("# keys\nOPENAI_API_KEY=sk-file\nANTHROPIC_API_KEY=\nEXISTING=from-file\n")
    env.chmod(0o600)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("EXISTING", "already-set")
    load_env(env)
    import os

    assert os.environ["OPENAI_API_KEY"] == "sk-file"
    assert "ANTHROPIC_API_KEY" not in os.environ  # an empty slot isn't a key
    assert os.environ["EXISTING"] == "already-set"
    env.chmod(0o644)
    with pytest.raises(SystemExit, match="readable by others"):
        load_env(env)
