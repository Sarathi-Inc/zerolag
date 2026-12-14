"""Level 8 pools: Learn, Hidden and Core saved cases; the autonomy settings row."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_generate_build import _login, _project

from zerolag.autonomy.models import AgentAutonomy
from zerolag.builder.models import Project
from zerolag.versions import store
from zerolag.versions.cases import add_case, pool_for
from zerolag.versions.models import CASE_POOLS, CASE_SOURCES, SavedCase

CASE = {"example": 0, "input": "hi", "checks": [{"kind": "contains", "value": "hello"}]}
OTHER = {"example": 1, "input": "yo", "checks": [{"kind": "contains", "value": "hello"}]}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def test_pool_for_sends_one_in_five_feedback_cases_to_hidden():
    hashes = [f"{i:08x}" + "0" * 56 for i in range(100)]
    hidden = [h for h in hashes if pool_for("feedback", h) == "hidden"]
    assert len(hidden) == 20
    assert all(pool_for("owner", h) == "learn" for h in hashes)
    assert all(pool_for("build", h) == "learn" for h in hashes)


def test_pools_and_generated_source():
    assert CASE_POOLS == ("learn", "hidden", "core")
    assert "generated" in CASE_SOURCES


async def test_saved_case_pool_defaults_and_explicit(app):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    settings = app.state.settings
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        owner = await store.add_saved_case(s, settings, project, oid, "owner", CASE, "Added.")
        core = await add_case(s, settings, pid, oid, "generated", OTHER, pool="core")
        await s.commit()
        owner_id, core_id = owner.id, core.id
    async with app.state.sessionmaker() as s:
        rows = {r.id: r for r in await s.scalars(select(SavedCase))}
    assert rows[owner_id].pool == "learn"
    assert (rows[core_id].pool, rows[core_id].source) == ("core", "generated")


async def test_add_case_routes_feedback_by_hash(app, monkeypatch):
    from zerolag.versions import cases as saved

    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    monkeypatch.setattr(saved, "case_hash", lambda case: "00000005" + "0" * 56)
    async with app.state.sessionmaker() as s:
        row = await add_case(s, app.state.settings, pid, oid, "feedback", CASE)
        await s.commit()
        assert row.pool == "hidden"


async def test_autonomy_row_defaults(app):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    async with app.state.sessionmaker() as s:
        s.add(AgentAutonomy(project_id=pid, owner_id=oid))
        await s.commit()
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
    assert (row.mode, row.standing, row.clean_releases, row.pools_status) == (
        "earned",
        "suggest",
        0,
        "none",
    )
    assert row.last_rollback_at is None and row.pools_error is None
    assert row.created_at is not None and row.updated_at is not None


async def test_autonomy_row_goes_with_the_project(app):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    async with app.state.sessionmaker() as s:
        s.add(AgentAutonomy(project_id=pid, owner_id=oid))
        await s.commit()
    async with app.state.sessionmaker() as s:
        await s.delete(await s.get(Project, pid))
        await s.commit()
    async with app.state.sessionmaker() as s:
        assert await s.get(AgentAutonomy, pid) is None
