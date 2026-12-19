import asyncio
import importlib.util
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from conftest import TEST_DB_URL, side_db
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from zerolag.accounts.models import User
from zerolag.orgs.models import Department, Organisation, OrgMember

SERVICE = Path(__file__).resolve().parents[1]
ORGS_DB = side_db("zerolag_orgs_migrate_test")


def _migration():
    spec = importlib.util.spec_from_file_location(
        "m0064", SERVICE / "migrations" / "versions" / "0064_organisations.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _fresh_db(admin_url: str) -> None:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{ORGS_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{ORGS_DB}"'))
    await engine.dispose()


def _upgraded_to_0063():
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    url = base.set(database=ORGS_DB).render_as_string(hide_password=False)
    asyncio.run(_fresh_db(admin_url))
    cfg = Config(str(SERVICE / "alembic.ini"))
    cfg.cmd_opts = None
    cfg.attributes["url"] = url
    command.upgrade(cfg, "0063")

    async def run(sql: str):
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    return cfg, url, run


def _two_users_at_0063():
    cfg, url, run = _upgraded_to_0063()
    for uid, email in (("u1", "a@b.c"), ("u2", "d@e.f")):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}','{email}','x', now())"
            )
        )
    return cfg, url, run


def test_backfill_gives_each_user_one_org() -> None:
    cfg, _url, run = _two_users_at_0063()
    command.upgrade(cfg, "0064")
    members = asyncio.run(run("SELECT user_id, org_id, role FROM org_members ORDER BY user_id"))
    assert [(m[0], m[2]) for m in members] == [("u1", "admin"), ("u2", "admin")]
    assert members[0][1] != members[1][1]
    orgs = asyncio.run(run("SELECT name FROM organisations"))
    assert [o[0] for o in orgs] == ["My organisation"] * 2
    deps = asyncio.run(run("SELECT org_id, name, is_default FROM departments"))
    assert sorted(d[0] for d in deps) == sorted(m[1] for m in members)
    assert {(d[1], d[2]) for d in deps} == {("Everyone", True)}


def test_backfill_is_idempotent() -> None:
    cfg, url, run = _two_users_at_0063()
    command.upgrade(cfg, "0064")
    before = [
        asyncio.run(run(f"SELECT count(*) FROM {t}"))[0][0]
        for t in ("organisations", "org_members", "departments")
    ]

    async def again() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            await conn.run_sync(_migration().backfill)
        await engine.dispose()

    asyncio.run(again())
    after = [
        asyncio.run(run(f"SELECT count(*) FROM {t}"))[0][0]
        for t in ("organisations", "org_members", "departments")
    ]
    assert before == after == [2, 2, 2]


async def _user(db, email: str) -> User:
    user = User(email=email, password_hash="x")
    db.add(user)
    await db.flush()
    return user


async def test_one_org_per_person(_engine: AsyncEngine) -> None:
    async with async_sessionmaker(_engine, expire_on_commit=False)() as db:
        user = await _user(db, "one@org.test")
        first, second = Organisation(name="A"), Organisation(name="B")
        db.add_all([first, second])
        await db.flush()
        db.add(OrgMember(org_id=first.id, user_id=user.id, role="admin"))
        await db.flush()
        db.add(OrgMember(org_id=second.id, user_id=user.id, role="member"))
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


async def test_department_names_unique_case_insensitive(_engine: AsyncEngine) -> None:
    async with async_sessionmaker(_engine, expire_on_commit=False)() as db:
        one, two = Organisation(name="A"), Organisation(name="B")
        db.add_all([one, two])
        await db.flush()
        db.add_all(
            [Department(org_id=one.id, name="Sales"), Department(org_id=two.id, name="sales")]
        )
        await db.flush()  # same name in two organisations is fine
        db.add(Department(org_id=one.id, name="sales"))
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()
