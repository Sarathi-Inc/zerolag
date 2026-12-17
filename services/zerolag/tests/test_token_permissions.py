"""Personal tokens: permissions and reach over agents (build-from-your-AI-tool plan 1, task 1)."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from conftest import TEST_DB_URL
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_employees import _employee
from test_migrations import ALEMBIC_INI, MIGRATE_DB, _recreate_database

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.outside import permissions, tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.sharing.models import ProjectCollaborator


async def _owner(app, email: str = "o@example.com") -> str:
    async with app.state.sessionmaker() as db:
        user = User(email=email, password_hash="x")
        db.add(user)
        await db.commit()
        return user.id


async def _create(app, owner: str, **over):
    args = {
        "name": "Laptop",
        "permissions": ["use"],
        "all_agents": False,
        "project_ids": [],
        "daily_cap_usd": Decimal("10.00"),
        "confirm_risky": True,
        "expires_at": datetime.now(UTC) + timedelta(days=30),
        **over,
    }
    async with app.state.sessionmaker() as db:
        token, _ = await tokens.create(db, owner, **args)
        await db.commit()
        return token


def test_normalise_adds_read_and_orders():
    assert permissions.normalise(["deploy", "use"]) == ["read", "use", "deploy"]
    assert permissions.normalise(["read:sensitive"]) == ["read", "read:sensitive"]


def test_use_and_delegate_dont_imply_read():
    assert permissions.normalise(["use"]) == ["use"]
    assert permissions.normalise(["delegate"]) == ["delegate"]
    assert permissions.normalise(["delegate", "use"]) == ["use", "delegate"]


@pytest.mark.parametrize("bad", [["owner"], [], ["approve"]])
def test_normalise_refuses_unknown_empty_and_lonely_approve(bad):
    with pytest.raises(OutsideRefused) as e:
        permissions.normalise(bad)
    assert e.value.status == 422 and e.value.sentence == permissions.BAD_PERMISSIONS


async def test_create_checks_reach_and_cap(app):
    owner = await _owner(app)
    other = await _owner(app, "other@example.com")
    mine = await _employee(app, owner)
    theirs = await _employee(app, other)
    with pytest.raises(OutsideRefused) as e:
        await _create(app, owner, project_ids=[theirs.project_id])
    assert e.value.sentence == tokens.NOT_YOURS
    with pytest.raises(OutsideRefused) as e:
        await _create(app, owner, project_ids=[f"prj{i}" for i in range(201)])
    assert e.value.sentence == tokens.TOO_MANY_AGENTS
    cap = Settings().default_daily_cap_usd
    for bad in (Decimal("0.49"), Decimal("0.499"), Decimal("1e30"), cap + 1):
        with pytest.raises(OutsideRefused) as e:
            await _create(app, owner, daily_cap_usd=bad)
        assert e.value.sentence == tokens.BAD_CAP
    token = await _create(app, owner, project_ids=[mine.project_id])
    assert token.permissions == ["use"] and token.daily_cap_usd == Decimal("10.00")


async def test_reachable_follows_projects(app):
    owner = await _owner(app)
    one = await _employee(app, owner)
    two = await _employee(app, owner)
    token = await _create(app, owner, project_ids=[one.project_id])
    async with app.state.sessionmaker() as db:
        assert [e.id for e in await tokens.reachable(db, token)] == [one.id]
        assert [p.id for p in await tokens.reachable_projects(db, token)] == [one.project_id]
    every = await _create(app, owner, all_agents=True)
    later = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        got = {e.id for e in await tokens.reachable(db, every)}
        assert got == {one.id, two.id, later.id}


async def test_shared_agents_are_out_of_reach(app):
    owner = await _owner(app)
    sharer = await _owner(app, "sharer@example.com")
    shared = await _employee(app, sharer)
    async with app.state.sessionmaker() as db:
        db.add(ProjectCollaborator(project_id=shared.project_id, user_id=owner))
        await db.commit()
    token = await _create(app, owner, all_agents=True)
    async with app.state.sessionmaker() as db:
        assert await tokens.reachable_projects(db, token) == []
        assert await tokens.reachable(db, token) == []


def test_migration_maps_old_tokens() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def run(sql: str) -> list:
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    def token(tid: str, all_e: str, ids: str, delegate: str) -> str:
        return (
            "INSERT INTO personal_tokens (id, owner_id, name, token_hash, all_employees, "
            f"employee_ids, delegate, created_at, expires_at) VALUES ('{tid}', 'u1', '{tid}', "
            f"'h-{tid}', {all_e}, '{ids}', {delegate}, now(), now() + interval '30 days')"
        )

    command.upgrade(cfg, "0051")
    for sql in (
        (
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        ),
        (
            "INSERT INTO users (id, email, password_hash, daily_cap_usd, created_at) "
            "VALUES ('u2', 'b@x.io', 'x', 7.5, now())"
        ),
        (
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, transcript, "
            "created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', 'ready', '[]', '[]', now(), "
            "now())"
        ),
        (
            "INSERT INTO employees (id, project_id, owner_id, prd_version, status, created_at, "
            "updated_at) VALUES ('e1', 'p1', 'u1', 1, 'active', now(), now())"
        ),
        token("t-all", "true", "[]", "true"),
        token("t-named", "false", '["e1", "gone"]', "false"),
        token("t-delegate", "false", "[]", "true"),
        (
            "INSERT INTO personal_tokens (id, owner_id, name, token_hash, all_employees, "
            "employee_ids, delegate, created_at, expires_at) VALUES ('t-capped', 'u2', 'c', "
            "'h-c', true, '[]', false, now(), now() + interval '30 days')"
        ),
    ):
        asyncio.run(run(sql))
    command.upgrade(cfg, "0052")
    rows = {
        r[0]: r[1:]
        for r in asyncio.run(
            run(
                "SELECT id, permissions, all_agents, project_ids, confirm_risky, daily_cap_usd "
                "FROM personal_tokens"
            )
        )
    }
    default = Settings().default_daily_cap_usd
    assert rows["t-all"][:3] == (["use", "delegate"], True, [])
    assert rows["t-named"][:3] == (["use"], False, ["p1"])
    assert rows["t-delegate"][:3] == (["delegate"], False, [])
    assert rows["t-capped"][:2] == (["use"], True) and rows["t-capped"][4] == Decimal("7.50")
    for tid in ("t-all", "t-named", "t-delegate"):
        assert rows[tid][3] is True and rows[tid][4] == default
    command.downgrade(cfg, "0051")
    back = {
        r[0]: r[1:]
        for r in asyncio.run(
            run("SELECT id, all_employees, employee_ids, delegate FROM personal_tokens")
        )
    }
    assert back["t-named"] == (False, ["e1"], False) and back["t-delegate"] == (False, [], True)
    command.upgrade(cfg, "head")
