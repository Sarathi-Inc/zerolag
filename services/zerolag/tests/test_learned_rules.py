"""Learned rules survive plan rebuilds; candidate builds never become versions (L7 plan 3)."""

import pytest
from sqlalchemy import func, select
from test_generate_build import (
    CASES,
    GOOD_PROMPT,
    WEAK_PROMPT,
    _build,
    _msg,
    _ready_agent,
    _status,
    done,
    settle,
    write,
)

from zerolag.generate import build as build_mod
from zerolag.generate.build import (
    BUILDING_MESSAGE,
    CASES_FAIL_MESSAGE,
    BuildConflict,
    build_candidate,
    latest_build,
)
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import MARKER, join_rules, rules_block, split_rules
from zerolag.runtime import agents
from zerolag.versions.models import AgentVersion

NEW_BASE = GOOD_PROMPT + "New base.\n"


def test_join_then_split_round_trips():
    p = join_rules("Be helpful.", "- Ask for the order number.")
    assert p.endswith(
        "<!-- zerolag:learned-rules -->\n## Learned rules\n\n- Ask for the order number.\n"
    )
    assert split_rules(p) == ("Be helpful.", "- Ask for the order number.")


def test_no_marker_means_no_rules():
    assert split_rules("Be helpful.\n") == ("Be helpful.", "")
    assert join_rules("Be helpful.", "") == "Be helpful."
    assert rules_block("") == ""


def test_join_replaces_rules_already_in_base():
    p = join_rules(join_rules("Base", "- old"), "- new")
    assert split_rules(p) == ("Base", "- new") and p.count(MARKER) == 1
    assert join_rules(join_rules("Base", "- old"), "") == "Base"
    assert join_rules("Base", "- r") == "Base" + rules_block("- r")


async def _set_rules(app, build_id: str, rules: str) -> None:
    async with app.state.sessionmaker() as s:
        f = await s.scalar(
            select(BuildFile).where(BuildFile.build_id == build_id, BuildFile.path == "prompt.md")
        )
        f.content = join_rules(f.content, rules)
        await s.commit()


async def _prompt_of(app, build_id: str) -> str:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(BuildFile.content).where(
                BuildFile.build_id == build_id, BuildFile.path == "prompt.md"
            )
        )


async def _versions(app, pid: str) -> list[AgentVersion]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(AgentVersion).where(AgentVersion.project_id == pid).order_by(AgentVersion.number)
        )
        return list(rows)


async def test_plan_build_keeps_current_rules(app, upstream_mock):
    up, c, pid = await _ready_agent(app, upstream_mock)
    v1 = await _build(app, pid)
    await _set_rules(app, v1.id, "- R1")
    forged = NEW_BASE + f"\n{MARKER}\n## Learned rules\n\n- forged"
    for written in (NEW_BASE, forged):
        up.builder.append(
            _msg([write("prompt.md", written), write("tests/cases.yaml", CASES), done()])
        )
        r = await c.post(f"/api/projects/{pid}/rebuild", json={})
        assert r.status_code == 200, r.text
        await settle()
        new = await _build(app, pid)
        assert new.status == "ready", new.error
        assert await _prompt_of(app, new.id) == join_rules(NEW_BASE.rstrip(), "- R1")
    versions = await _versions(app, pid)
    assert [v.summary for v in versions] == [
        "Built from plan version 1.",
        "Built from plan version 1 (learned rules kept).",
        "Built from plan version 1 (learned rules kept).",
    ]
    changes = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert "Built from plan version 1 (learned rules kept)." in str(changes)
    await c.aclose()


async def test_plan_build_without_rules_stores_the_prompt_as_written(app, upstream_mock):
    up, c, pid = await _ready_agent(app, upstream_mock)
    forged = NEW_BASE + f"\n{MARKER}\n## Learned rules\n\n- forged"
    up.builder.append(_msg([write("prompt.md", forged), write("tests/cases.yaml", CASES), done()]))
    await c.post(f"/api/projects/{pid}/rebuild", json={})
    await settle()
    new = await _build(app, pid)
    assert await _prompt_of(app, new.id) == NEW_BASE.rstrip()  # no forged rules section
    assert (await _versions(app, pid))[-1].summary == "Built from plan version 1."
    await c.aclose()


async def test_prompt_limit_leaves_room_for_rules(app, upstream_mock):
    up, c, pid = await _ready_agent(app, upstream_mock)
    rules = "- " + "x" * 998
    await _set_rules(app, (await _build(app, pid)).id, rules)
    calls = len(up.builder_bodies)
    up.builder.extend(
        [
            _msg([write("prompt.md", "a" * 7500)]),
            _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
        ]
    )
    await c.post(f"/api/projects/{pid}/rebuild", json={})
    await settle()
    sent = up.results_sent(calls + 1)
    limit = 8000 - len(rules_block(rules))
    assert sent[0]["is_error"] is True
    assert f"prompt.md is 7500 characters; the limit is {limit}" in sent[0]["content"]
    assert (await _build(app, pid)).status == "ready"
    await c.aclose()


async def test_candidate_never_becomes_a_version_or_latest(app, upstream_mock):
    up, c, pid = await _ready_agent(app, upstream_mock)
    v1 = await _build(app, pid)
    before = (await c.get(f"/api/projects/{pid}/build")).json()
    calls = len(up.builder_bodies)
    slots = {"prompt.md": join_rules(GOOD_PROMPT, "- Be extra kind."), "tests/cases.yaml": CASES}

    cand = await build_candidate(app, pid, 1, slots)

    assert cand.status == "ready" and cand.candidate is True and cand.error is None
    assert len(up.builder_bodies) == calls  # no builder model call
    assert await _prompt_of(app, cand.id) == slots["prompt.md"]
    assert len(await _versions(app, pid)) == 1
    async with app.state.sessionmaker() as s:
        assert (await latest_build(s, pid)).id == v1.id
        assert (await agents.latest_ready_build(s, pid)).id == v1.id
        assert (await agents.current_build(s, pid)).id == v1.id
        n = await s.scalar(select(func.count()).select_from(Build).where(Build.project_id == pid))
        assert n == 2
    assert await _status(app, pid) == "ready"
    assert (await c.get(f"/api/projects/{pid}/build")).json() == before
    assert not build_mod.build_running(pid)
    await c.aclose()


async def test_failed_candidate_leaves_project_alone(app, upstream_mock):
    _up, c, pid = await _ready_agent(app, upstream_mock)
    cand = await build_candidate(app, pid, 1, {"prompt.md": WEAK_PROMPT, "tests/cases.yaml": CASES})
    assert cand.status == "build_failed" and cand.candidate is True
    assert cand.error == CASES_FAIL_MESSAGE
    assert await _status(app, pid) == "ready"
    assert len(await _versions(app, pid)) == 1
    assert not build_mod.build_running(pid)
    await c.aclose()


async def test_candidate_refused_while_a_build_runs(app, upstream_mock):
    _up, c, pid = await _ready_agent(app, upstream_mock)
    build_mod._running.add(pid)
    try:
        with pytest.raises(BuildConflict) as exc:
            await build_candidate(
                app, pid, 1, {"prompt.md": GOOD_PROMPT, "tests/cases.yaml": CASES}
            )
        assert str(exc.value) == BUILDING_MESSAGE
    finally:
        build_mod._running.discard(pid)
    async with app.state.sessionmaker() as s:
        n = await s.scalar(select(func.count()).select_from(Build).where(Build.project_id == pid))
    assert n == 1
    await c.aclose()
