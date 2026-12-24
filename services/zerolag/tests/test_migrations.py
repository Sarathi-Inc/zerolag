import asyncio
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from conftest import TEST_DB_URL, side_db
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError as ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.db import Base, import_all_models

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
MIGRATE_DB = side_db("zerolag_migrate_test")


async def _recreate_database(admin_url: str) -> None:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{MIGRATE_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{MIGRATE_DB}"'))
    await engine.dispose()


async def _diff(url: str) -> list:
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        diff = await conn.run_sync(
            lambda sync_conn: compare_metadata(MigrationContext.configure(sync_conn), Base.metadata)
        )
    await engine.dispose()
    return diff


def test_migrations_match_models() -> None:
    import_all_models()
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)

    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url
    command.upgrade(cfg, "head")

    assert asyncio.run(_diff(migrate_url)) == []


def test_0010_round_trip_and_defaults() -> None:
    import_all_models()
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url
    command.upgrade(cfg, "0009")

    async def run(sql: str):
        engine = create_async_engine(migrate_url)
        async with engine.begin() as conn:
            result = await conn.execute(text(sql))
            rows = result.all() if result.returns_rows else []
        await engine.dispose()
        return rows

    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at) VALUES ('m1','u1','dev','t','h','p', now())"
        )
    )
    command.upgrade(cfg, "0010")
    rows = asyncio.run(run("SELECT max_tool_calls, long_running FROM model_tokens"))
    assert [tuple(r) for r in rows] == [(None, False)]
    command.downgrade(cfg, "0009")
    cols = asyncio.run(
        run("SELECT column_name FROM information_schema.columns WHERE table_name='model_tokens'")
    )
    assert "max_tool_calls" not in {r[0] for r in cols}
    assert "long_running" not in {r[0] for r in cols}


def test_connections_migration_downgrades_and_upgrades() -> None:
    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)

    asyncio.run(_recreate_database(admin_url))
    cfg = Config(str(ALEMBIC_INI))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url

    async def tables() -> set[str]:
        engine = create_async_engine(migrate_url)
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
            )
        await engine.dispose()
        return {r[0] for r in rows}

    wanted = {"connections", "agent_app_permissions", "app_calls"}
    command.upgrade(cfg, "head")
    assert wanted <= asyncio.run(tables())
    command.downgrade(cfg, "0015")
    assert not wanted & asyncio.run(tables())
    command.upgrade(cfg, "head")
    assert wanted <= asyncio.run(tables())


def test_approvals_migration_downgrades_and_upgrades() -> None:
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

    tables_sql = "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
    wanted = {"approvals", "approval_items", "standing_permissions"}
    command.upgrade(cfg, "head")
    assert wanted <= {r[0] for r in asyncio.run(run(tables_sql))}
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at) VALUES ('m1','u1','dev','t','h','p', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO tool_events (id, owner_id, token_id, tool, status, cost_usd, "
            "latency_ms, created_at) VALUES ('t1','u1','m1','app_run','pending',0,0, now())"
        )
    )
    command.downgrade(cfg, "0016")
    assert not wanted & {r[0] for r in asyncio.run(run(tables_sql))}
    assert asyncio.run(run("SELECT status FROM tool_events"))[0][0] == "refused"
    command.upgrade(cfg, "head")
    assert wanted <= {r[0] for r in asyncio.run(run(tables_sql))}


def test_app_call_outcomes_migration_downgrades_and_upgrades() -> None:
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

    command.upgrade(cfg, "head")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    for n, outcome in enumerate(("pending", "auto_approved")):
        asyncio.run(
            run(
                "INSERT INTO app_calls (id, owner_id, app, action, risk, outcome, duration_ms, "
                f"args_sha256, created_at) VALUES ('c{n}','u1','gmail','A','send','{outcome}',0,"
                "'h', now())"
            )
        )
    command.downgrade(cfg, "0017")
    rows = asyncio.run(run("SELECT id, outcome FROM app_calls ORDER BY id"))
    assert [tuple(r) for r in rows] == [("c0", "refused"), ("c1", "ok")]
    command.upgrade(cfg, "head")


def test_browser_migration_downgrades_and_upgrades() -> None:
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

    tables = "SELECT tablename FROM pg_tables WHERE tablename LIKE 'browser_%'"
    command.upgrade(cfg, "head")
    assert {r[0] for r in asyncio.run(run(tables))} == {"browser_runs", "browser_profiles"}
    command.downgrade(cfg, "0019")
    assert asyncio.run(run(tables)) == []
    command.upgrade(cfg, "head")


def test_employees_migration_downgrades_and_upgrades() -> None:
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

    tables = "SELECT tablename FROM pg_tables WHERE tablename LIKE 'employee%'"
    command.upgrade(cfg, "head")
    assert {r[0] for r in asyncio.run(run(tables))} == {
        "employees",
        "employee_routines",
        "employee_routine_people",
        "employee_scan_pages",
        "employee_keys",
        "employee_tasks",
        "employee_task_events",
        "employee_can_ask",
    }
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at, timezone) "
            "VALUES ('u1', 'a@x.io', 'x', now(), 'Asia/Kolkata')"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at, long_running) VALUES ('t1', 'u1', 'employee', 'e', 'h', 'p', now(), "
            "false)"
        )
    )
    command.downgrade(cfg, "0025")
    assert asyncio.run(run(tables)) == []
    (row,) = asyncio.run(run("SELECT purpose, revoked_at FROM model_tokens"))
    assert row[0] == "dev" and row[1] is not None  # never a live API token
    command.upgrade(cfg, "head")


def test_memory_migration_flags_threads_that_read_outside_data() -> None:
    """Jobs from before 0027 whose tools read outside data (and their threads) start flagged;
    jobs that only used exempt tools, and their threads, don't."""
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

    command.upgrade(cfg, "0026")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    for thread in ("t_mail", "t_clean", "t_none"):
        asyncio.run(
            run(
                "INSERT INTO assistant_threads (id, owner_id, title, created_at, updated_at) "
                f"VALUES ('{thread}', 'u1', '', now(), now())"
            )
        )
    for job, thread in (("j_mail", "t_mail"), ("j_plan", "t_mail"), ("j_clean", "t_clean")):
        asyncio.run(
            run(
                "INSERT INTO assistant_jobs (id, thread_id, owner_id, agent_id, kind, model, "
                "status, steps, spent_usd, active_seconds, max_steps, max_usd, max_seconds, "
                "input_json, created_at) VALUES "
                f"('{job}', '{thread}', 'u1', 'a1', 'assistant', 'm', 'done', 0, 0, 0, 40, 1, "
                "1800, 'x', now())"
            )
        )
    steps = [
        ("s1", "j_mail", 0, "model", ""),
        ("s2", "j_mail", 1, "tool", "share_plan"),
        ("s3", "j_mail", 2, "tool", "app_run"),
        ("s4", "j_plan", 0, "tool", "share_plan"),
        ("s5", "j_clean", 0, "model", ""),
        ("s6", "j_clean", 1, "tool", "final_answer"),
    ]
    for sid, job, seq, kind, name in steps:
        asyncio.run(
            run(
                "INSERT INTO assistant_steps (id, job_id, seq, kind, name, status, cost_usd, "
                f"seconds, created_at) VALUES ('{sid}', '{job}', {seq}, '{kind}', '{name}', "
                "'done', 0, 0, now())"
            )
        )
    command.upgrade(cfg, "0027")
    jobs = dict(asyncio.run(run("SELECT id, read_outside_data FROM assistant_jobs")))
    threads = dict(asyncio.run(run("SELECT id, read_outside_data FROM assistant_threads")))
    assert jobs == {"j_mail": True, "j_plan": False, "j_clean": False}
    assert threads == {"t_mail": True, "t_clean": False, "t_none": False}


def test_0027_exempt_copy_matches_memory_tools() -> None:
    """Migration 0027 keeps its own copy of the exempt tools; it must match the code's."""
    import importlib.util

    from zerolag.memory.tools import EXEMPT

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0027_memory.py"
    spec = importlib.util.spec_from_file_location("migration_0027", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Tools added after 0027 are exempt in the code only: the migration's copy is history.
    later = {"ask_person"}
    assert set(module.EXEMPT) == set(EXEMPT) - later
    assert len(module.EXEMPT) == len(EXEMPT) - len(later)


def test_0029_upgrade_downgrade() -> None:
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

    command.upgrade(cfg, "head")
    (index,) = asyncio.run(
        run("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_memories_related_id'")
    )
    assert "WHERE (related_id IS NOT NULL)" in index[0]
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, transcript, "
            "created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', 'conversing', '[]', '[]', now(), "
            "now())"
        )
    )

    def thread(tid: str, archived: str) -> str:
        return (
            "INSERT INTO assistant_threads (id, owner_id, title, agent_id, created_at, "
            f"updated_at, archived_at) VALUES ('{tid}', 'u1', '', 'p1', now(), now(), {archived})"
        )

    asyncio.run(run(thread("t1", "now()")))
    asyncio.run(run(thread("t2", "NULL")))  # one archived plus one live is fine
    with pytest.raises(ProgrammingError, match="uq_assistant_threads_employee_chat"):
        asyncio.run(run(thread("t3", "NULL")))
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at, long_running) VALUES ('m1', 'u1', 'memory', 'm', 'h', 'p', now(), "
            "false)"
        )
    )
    command.downgrade(cfg, "0028")
    (row,) = asyncio.run(run("SELECT purpose FROM model_tokens"))
    assert row[0] == "dev"
    command.upgrade(cfg, "head")


def test_0030_upgrade_downgrade() -> None:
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

    command.upgrade(cfg, "0029")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    for pid in ("p1", "p2"):
        asyncio.run(
            run(
                "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
                f"transcript, created_at, updated_at) VALUES ('{pid}', 'u1', 't', 'p', "
                "'ready', '[]', '[]', now(), now())"
            )
        )

    def build(bid: str, pid: str, status: str, prd: int, age: int) -> str:
        return (
            "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, stages, "
            "cases, checks, created_at) VALUES "
            f"('{bid}', '{pid}', 'u1', {prd}, '{status}', 0, '[]', '[]', '[]', "
            f"now() - interval '{age} minutes')"
        )

    asyncio.run(run(build("b_old", "p1", "ready", 1, 30)))
    asyncio.run(run(build("b_bad", "p1", "build_failed", 2, 20)))
    asyncio.run(run(build("b_new", "p1", "ready", 3, 10)))
    asyncio.run(run(build("b_other", "p2", "ready", 1, 5)))
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at, long_running) VALUES ('m0', 'u1', 'memory', 'm', 'h0', 'p', now(), "
            "false)"
        )
    )

    command.upgrade(cfg, "0030")
    rows = asyncio.run(
        run("SELECT project_id, number, build_id, kind, summary FROM agent_versions ORDER BY 1, 2")
    )
    assert rows == [
        ("p1", 1, "b_old", "plan", "Built from plan version 1."),
        ("p1", 2, "b_new", "plan", "Built from plan version 3."),
        ("p2", 1, "b_other", "plan", "Built from plan version 1."),
    ]
    changes = asyncio.run(
        run("SELECT kind, version_number, summary FROM agent_changes ORDER BY project_id, 2")
    )
    assert changes == [
        ("version", 1, "Built from plan version 1."),
        ("version", 2, "Built from plan version 3."),
        ("version", 1, "Built from plan version 1."),
    ]
    (ids,) = asyncio.run(
        run(
            "SELECT bool_and(v.id LIKE 'ver_%' AND c.id LIKE 'chg_%') FROM agent_versions v, agent_changes c"
        )
    )
    assert ids[0] is True
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at, long_running) VALUES ('m1', 'u1', 'judge', 'j', 'h1', 'p', now(), "
            "false)"
        )
    )
    asyncio.run(
        run("UPDATE projects SET current_version_id = (SELECT id FROM agent_versions LIMIT 1)")
    )
    command.downgrade(cfg, "0029")
    (row,) = asyncio.run(
        run("SELECT purpose, revoked_at IS NOT NULL FROM model_tokens WHERE id = 'm1'")
    )
    assert tuple(row) == ("dev", True)  # never a live dev token
    (gone,) = asyncio.run(run("SELECT to_regclass('agent_versions')"))
    assert gone[0] is None
    command.upgrade(cfg, "head")


def test_0031_upgrade_downgrade() -> None:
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

    command.upgrade(cfg, "0030")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    command.upgrade(cfg, "0031")

    def item(iid: str, **over: str) -> str:
        v = {"source": "owner", "rating": "down", "label": "unlabelled", "status": "received"}
        v.update(over)
        return (
            "INSERT INTO feedback_items (id, project_id, owner_id, source, origin, run_id, rating, "
            "content_ciphertext, label, status, created_at, updated_at) VALUES "
            f"('{iid}', 'p1', 'u1', '{v['source']}', 'test', 'r1', '{v['rating']}', 'x', "
            f"'{v['label']}', '{v['status']}', now(), now())"
        )

    asyncio.run(run(item("fbi_1")))
    for bad in (
        {"source": "other"},
        {"rating": "meh"},
        {"label": "nope"},
        {"status": "live"},
    ):
        with pytest.raises(Exception):  # noqa: B017 - the CHECK refuses it
            asyncio.run(run(item("fbi_bad", **bad)))
    asyncio.run(run("INSERT INTO feedback_sync (project_id, synced_at) VALUES ('p1', now())"))
    asyncio.run(run("DELETE FROM projects WHERE id = 'p1'"))
    (n,) = asyncio.run(run("SELECT count(*) FROM feedback_items"))
    assert n[0] == 0  # deleting the agent deletes its items
    (m,) = asyncio.run(run("SELECT count(*) FROM feedback_sync"))
    assert m[0] == 0  # the cursor goes with the agent
    command.downgrade(cfg, "0030")
    (gone,) = asyncio.run(run("SELECT to_regclass('feedback_items'), to_regclass('feedback_sync')"))
    assert tuple(gone) == (None, None)
    command.upgrade(cfg, "head")


def test_0032_upgrade_downgrade() -> None:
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

    command.upgrade(cfg, "0031")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, stages, "
            "cases, checks, created_at) VALUES ('b1', 'p1', 'u1', 1, 'ready', 0, '[]', '[]', "
            "'[]', now())"
        )
    )
    command.upgrade(cfg, "0032")
    (cand,) = asyncio.run(run("SELECT candidate FROM builds WHERE id = 'b1'"))
    assert cand[0] is False  # existing builds are not candidates
    asyncio.run(
        run(
            "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, stages, "
            "cases, checks, created_at, candidate) VALUES ('b2', 'p1', 'u1', 1, 'ready', 0, "
            "'[]', '[]', '[]', now(), true)"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO agent_versions (id, project_id, owner_id, number, build_id, kind, "
            "summary, created_at) VALUES ('v1', 'p1', 'u1', 1, 'b1', 'plan', 's', now())"
        )
    )

    def imp(iid: str, status: str = "running", attempt: int = 1) -> str:
        return (
            "INSERT INTO improvements (id, project_id, owner_id, status, attempt, "
            "base_version_id, candidate_build_id, old_rules, live_passed, live_total, "
            "candidate_passed, candidate_total, regressions, feedback_ids, created_at) VALUES "
            f"('{iid}', 'p1', 'u1', '{status}', {attempt}, 'v1', 'b2', '', 0, 0, 0, 0, 0, "
            "'[]', now())"
        )

    asyncio.run(run(imp("imp_1")))
    for bad in ({"status": "nope"}, {"attempt": 4}):
        with pytest.raises(Exception):  # noqa: B017 - the CHECK refuses it
            asyncio.run(run(imp("imp_bad", **bad)))
    asyncio.run(
        run(
            "INSERT INTO feedback_items (id, project_id, owner_id, source, origin, run_id, "
            "rating, content_ciphertext, label, status, created_at, updated_at) VALUES "
            "('fbi_1', 'p1', 'u1', 'owner', 'test', 'r1', 'down', 'x', 'fix', 'live', now(), "
            "now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO model_tokens (id, owner_id, purpose, name, token_hash, prefix, "
            "created_at, long_running) VALUES ('m1', 'u1', 'improver', 'i', 'h1', 'p', now(), "
            "false)"
        )
    )
    asyncio.run(run("DELETE FROM builds WHERE id = 'b2'"))
    (gone,) = asyncio.run(run("SELECT candidate_build_id FROM improvements"))
    assert gone[0] is None  # a deleted candidate leaves the improvement

    command.downgrade(cfg, "0031")
    (row,) = asyncio.run(run("SELECT purpose, revoked_at IS NOT NULL FROM model_tokens"))
    assert tuple(row) == ("dev", True)
    (fb,) = asyncio.run(run("SELECT status FROM feedback_items"))
    assert fb[0] == "case_added"
    (t,) = asyncio.run(run("SELECT to_regclass('improvements')"))
    assert t[0] is None
    command.upgrade(cfg, "head")


def test_0033_backfills_employee_versions() -> None:
    """An AI employee made before 0033 gets v1 (its plan version, no learned rules) and its
    Changes entry; one that already has a version is left alone. The downgrade removes both."""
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

    command.upgrade(cfg, "0032")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    for pid in ("p1", "p2"):
        asyncio.run(
            run(
                "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
                f"transcript, created_at, updated_at) VALUES ('{pid}', 'u1', 't', 'p', "
                "'ready', '[]', '[]', now(), now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO employees (id, project_id, owner_id, prd_version, status, created_at, "
            "updated_at) VALUES ('e1', 'p1', 'u1', 3, 'active', now(), now()), "
            "('e2', 'p2', 'u1', 1, 'paused', now(), now())"
        )
    )
    # p2 somehow already has a version: it is left alone
    asyncio.run(
        run(
            "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, stages, "
            "cases, checks, created_at) VALUES ('b1', 'p2', 'u1', 1, 'ready', 0, '[]', '[]', "
            "'[]', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO agent_versions (id, project_id, owner_id, number, build_id, kind, "
            "summary, created_at) VALUES ('v1', 'p2', 'u1', 1, 'b1', 'plan', 's', now())"
        )
    )

    command.upgrade(cfg, "0033")
    rows = asyncio.run(
        run(
            "SELECT project_id, owner_id, number, build_id, prd_version, rules, kind, summary, "
            "id FROM agent_versions ORDER BY project_id"
        )
    )
    assert [tuple(r[:8]) for r in rows] == [
        ("p1", "u1", 1, None, 3, "", "plan", "Built from plan version 3."),
        ("p2", "u1", 1, "b1", None, None, "plan", "s"),
    ]
    vid = rows[0][8]
    assert vid.startswith("ver_") and len(vid) == 36 and "-" not in vid
    changes = asyncio.run(
        run("SELECT project_id, owner_id, kind, version_number, summary, id FROM agent_changes")
    )
    assert [tuple(r[:5]) for r in changes] == [
        ("p1", "u1", "version", 1, "Built from plan version 3.")
    ]
    assert changes[0][5].startswith("chg_")

    command.downgrade(cfg, "0032")
    assert asyncio.run(run("SELECT project_id FROM agent_versions")) == [("p2",)]
    assert asyncio.run(run("SELECT id FROM agent_changes")) == []
    command.upgrade(cfg, "head")


def test_0034_question_kind_upgrade_downgrade() -> None:
    """0034 lets a message be a `question`; the downgrade removes question rows first."""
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

    def message(mid: str, kind: str) -> str:
        return (
            "INSERT INTO assistant_messages (id, thread_id, role, kind, body_json, created_at) "
            f"VALUES ('{mid}', 't1', 'assistant', '{kind}', 'x', now())"
        )

    command.upgrade(cfg, "0033")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO assistant_threads (id, owner_id, title, created_at, updated_at) "
            "VALUES ('t1', 'u1', '', now(), now())"
        )
    )
    with pytest.raises(Exception):  # noqa: B017 - the CHECK refuses it before 0034
        asyncio.run(run(message("m0", "question")))
    command.upgrade(cfg, "0034")
    asyncio.run(run(message("m1", "question")))
    asyncio.run(run(message("m2", "result")))
    with pytest.raises(Exception):  # noqa: B017 - still a closed list
        asyncio.run(run(message("m3", "nope")))
    command.downgrade(cfg, "0033")
    kinds = asyncio.run(run("SELECT kind FROM assistant_messages ORDER BY id"))
    assert [k for (k,) in kinds] == ["result"]
    with pytest.raises(Exception):  # noqa: B017 - the CHECK refuses it again
        asyncio.run(run(message("m4", "question")))
    command.upgrade(cfg, "head")


def test_0036_backfills_deploy_events() -> None:
    """Old agents qualify without a rebuild: a running deployed agent gets one live event for
    its deployed version, an AI employee one for its current (pinned, else latest) version; a
    stopped agent gets none. Existing changes are the owner's. The downgrade drops it all."""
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

    command.upgrade(cfg, "0035")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    for pid in ("p1", "p2", "p3"):
        asyncio.run(
            run(
                "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
                f"transcript, created_at, updated_at) VALUES ('{pid}', 'u1', 't', 'p', "
                "'ready', '[]', '[]', now(), now())"
            )
        )
    for bid, pid in (("b1", "p1"), ("b2", "p1"), ("b3", "p3")):
        asyncio.run(
            run(
                "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, "
                f"stages, cases, checks, created_at) VALUES ('{bid}', '{pid}', 'u1', 1, "
                "'ready', 0, '[]', '[]', '[]', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO agent_versions (id, project_id, owner_id, number, build_id, "
            "prd_version, rules, kind, summary, created_at) VALUES "
            "('v1', 'p1', 'u1', 1, 'b1', NULL, NULL, 'plan', 's', now()), "
            "('v2', 'p1', 'u1', 2, 'b2', NULL, NULL, 'plan', 's', now()), "
            "('v3', 'p3', 'u1', 1, 'b3', NULL, NULL, 'plan', 's', now()), "
            "('e1', 'p2', 'u1', 1, NULL, 1, '', 'plan', 's', now()), "
            "('e2', 'p2', 'u1', 2, NULL, 1, '- a', 'improve', 's', now())"
        )
    )
    # p1 runs v1 (deployed before v2 was made); p3 is stopped; p2 is an employee pinned to v1
    asyncio.run(
        run(
            "INSERT INTO agent_runtimes (id, project_id, owner_id, deployed_build_id, "
            "deployed_status, deployed_at, created_at) VALUES "
            "('r1', 'p1', 'u1', 'b1', 'running', '2026-12-01T10:00:00Z', now()), "
            "('r3', 'p3', 'u1', 'b3', 'stopped', now(), now())"
        )
    )
    asyncio.run(run("UPDATE projects SET current_version_id = 'e1' WHERE id = 'p2'"))
    asyncio.run(
        run(
            "INSERT INTO employees (id, project_id, owner_id, prd_version, status, created_at, "
            "updated_at) VALUES ('emp1', 'p2', 'u1', 1, 'active', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO agent_changes (id, project_id, owner_id, kind, summary, created_at) "
            "VALUES ('c1', 'p1', 'u1', 'version', 's', now())"
        )
    )

    command.upgrade(cfg, "0036")
    rows = asyncio.run(
        run(
            "SELECT project_id, owner_id, version_number, build_id, actor, id, at "
            "FROM deploy_events ORDER BY project_id"
        )
    )
    assert [tuple(r[:5]) for r in rows] == [
        ("p1", "u1", 1, "b1", "owner"),
        ("p2", "u1", 1, None, "owner"),
    ]
    assert rows[0][5].startswith("dev_") and rows[0][6].isoformat().startswith("2026-12-01T10")
    assert asyncio.run(run("SELECT actor, reason FROM agent_changes")) == [("owner", None)]
    assert asyncio.run(run("SELECT DISTINCT check_status FROM agent_versions")) == [("none",)]

    command.downgrade(cfg, "0035")
    assert asyncio.run(
        run("SELECT to_regclass('deploy_events') IS NULL AND to_regclass('notices') IS NULL")
    ) == [(True,)]
    command.upgrade(cfg, "head")


def test_0037_marks_old_agent_moves_as_rollbacks() -> None:
    """Until 0037 the agent moved itself only to roll back: those events read `rollback`; the
    owner's don't. Approved improvements were the owner's. The downgrade undoes it."""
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

    command.upgrade(cfg, "0036")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO deploy_events (id, project_id, owner_id, version_number, build_id, "
            "actor, at) VALUES ('d1', 'p1', 'u1', 2, NULL, 'owner', now()), "
            "('d2', 'p1', 'u1', 1, NULL, 'agent', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO agent_versions (id, project_id, owner_id, number, build_id, "
            "prd_version, rules, kind, summary, created_at) VALUES "
            "('e1', 'p1', 'u1', 1, NULL, 1, '', 'plan', 's', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO improvements (id, project_id, owner_id, status, attempt, "
            "base_version_id, old_rules, live_passed, live_total, candidate_passed, "
            "candidate_total, regressions, feedback_ids, trigger, created_at) VALUES "
            "('i1', 'p1', 'u1', 'approved', 1, 'e1', '', 0, 0, 0, 0, 0, '[]', 'owner', now()), "
            "('i2', 'p1', 'u1', 'failed', 1, 'e1', '', 0, 0, 0, 0, 0, '[]', 'owner', now())"
        )
    )
    command.upgrade(cfg, "0037")
    assert asyncio.run(run("SELECT id, actor, rollback FROM deploy_events ORDER BY id")) == [
        ("d1", "owner", False),
        ("d2", "agent", True),
    ]
    assert asyncio.run(run("SELECT id, released_by FROM improvements ORDER BY id")) == [
        ("i1", "owner"),
        ("i2", None),
    ]
    assert (
        asyncio.run(run("SELECT auto_started FROM agent_autonomy")) == []
    )  # no rows; the column defaults to 0
    command.downgrade(cfg, "0036")
    assert asyncio.run(run("SELECT id, actor FROM deploy_events ORDER BY id")) == [
        ("d1", "owner"),
        ("d2", "agent"),
    ]
    command.upgrade(cfg, "head")


def test_0038_gives_every_chat_io_and_employee_agent_an_autonomy_row() -> None:
    """Agents made before rows were made for them get the default (Earned, Suggest); a task
    agent, a project without a plan and an existing row are left alone."""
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

    command.upgrade(cfg, "0037")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
        )
    )
    for pid in ("chat", "io", "emp", "task", "bare", "off", "old"):
        asyncio.run(
            run(
                "INSERT INTO projects (id, owner_id, title, prompt, status, messages, "
                f"transcript, created_at, updated_at) VALUES ('{pid}', 'u1', 't', 'p', "
                "'ready', '[]', '[]', now(), now())"
            )
        )
    plans = [
        ("chat", 1, "chat"),
        ("io", 1, "io"),
        ("emp", 1, "employee"),
        ("task", 1, "task"),
        ("off", 1, "chat"),
        ("old", 1, "task"),  # the latest plan decides
        ("old", 2, "chat"),
    ]
    for pid, version, template in plans:
        asyncio.run(
            run(
                "INSERT INTO prd_versions (id, project_id, owner_id, version, data, created_at) "
                f"VALUES ('{pid}{version}', '{pid}', 'u1', {version}, "
                f'\'{{"template": "{template}"}}\', now())'
            )
        )
    asyncio.run(
        run(
            "INSERT INTO agent_autonomy (project_id, owner_id, mode, standing, clean_releases, "
            "pools_status, paused_after_rollbacks, auto_started, created_at, updated_at) VALUES "
            "('off', 'u1', 'off', 'suggest', 0, 'none', false, 0, now(), now())"
        )
    )
    command.upgrade(cfg, "0038")
    assert asyncio.run(
        run("SELECT project_id, mode, standing FROM agent_autonomy ORDER BY project_id")
    ) == [
        ("chat", "earned", "suggest"),
        ("emp", "earned", "suggest"),
        ("io", "earned", "suggest"),
        ("off", "off", "suggest"),
        ("old", "earned", "suggest"),
    ]
    command.downgrade(cfg, "0037")
    command.upgrade(cfg, "head")


def test_0045_personal_tokens_upgrade_downgrade() -> None:
    """Key tasks survive the round trip; tasks a personal token started go with the tokens."""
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

    def task(tid: str, column: str, caller: str, employee: str = "'e1'") -> str:
        return (
            f"INSERT INTO employee_tasks (id, employee_id, owner_id, {column}, status, "
            "input_json, limits_json, created_at) VALUES "
            f"('{tid}', {employee}, 'u1', '{caller}', 'queued', 'x', '{{}}', now())"
        )

    command.upgrade(cfg, "0044")
    for sql in (
        (
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'a@x.io', 'x', now())"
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
        (
            "INSERT INTO employee_keys (id, employee_id, owner_id, name, key_hash, created_at) "
            "VALUES ('k1', 'e1', 'u1', 'Zapier', 'h1', now())"
        ),
        task("t-key", "key_id", "k1"),
    ):
        asyncio.run(run(sql))
    command.upgrade(cfg, "0045")
    asyncio.run(
        run(
            "INSERT INTO personal_tokens (id, owner_id, name, token_hash, employee_ids, "
            "created_at, expires_at) VALUES ('ptk1', 'u1', 'Laptop', 'h2', '[]', now(), "
            "now() + interval '30 days')"
        )
    )
    asyncio.run(run(task("t-token", "token_id", "ptk1")))
    asyncio.run(run(task("t-delegate", "token_id", "ptk1", employee="NULL")))
    assert asyncio.run(
        run("SELECT all_employees, delegate FROM personal_tokens WHERE id = 'ptk1'")
    ) == [(False, False)]
    with pytest.raises(ProgrammingError, match="ck_employee_tasks_employee"):
        asyncio.run(run(task("t-none", "key_id", "k1", employee="NULL")))
    # Delegate's outside thread with a job, Delegate's own chat, and the employee's outside
    # thread (a key's task: kept)
    for tid, agent, outside in (
        ("th-out", "NULL", "true"),
        ("th-chat", "NULL", "false"),
        ("th-emp", "'p1'", "true"),
    ):
        asyncio.run(
            run(
                "INSERT INTO assistant_threads (id, owner_id, title, agent_id, outside, "
                f"created_at, updated_at) VALUES ('{tid}', 'u1', '', {agent}, {outside}, now(), "
                "now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO assistant_jobs (id, thread_id, owner_id, agent_id, kind, model, status, "
            "steps, spent_usd, active_seconds, max_steps, max_usd, max_seconds, input_json, "
            "created_at) VALUES ('j-out', 'th-out', 'u1', 'p0', 'assistant', 'm', 'done', 0, 0, "
            "0, 10, 1, 600, 'x', now())"
        )
    )
    command.downgrade(cfg, "0044")
    assert asyncio.run(run("SELECT id FROM employee_tasks")) == [("t-key",)]
    assert asyncio.run(run("SELECT id FROM assistant_threads ORDER BY id")) == [
        ("th-chat",),
        ("th-emp",),
    ]
    assert asyncio.run(run("SELECT id FROM assistant_jobs")) == []
    command.upgrade(cfg, "head")


def test_chain_is_one_line_and_round_trips_from_helper_mode() -> None:
    """One head; every revision follows the one before it; the newest revisions (helper mode
    from main, then personal tokens and outside access) downgrade and upgrade again."""
    from alembic.script import ScriptDirectory

    cfg = Config(str(ALEMBIC_INI))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0087"]
    revisions = list(reversed(list(script.walk_revisions())))
    assert [r.revision for r in revisions] == [f"{n:04d}" for n in range(1, 88)]
    for n, rev in enumerate(revisions, start=1):
        assert rev.down_revision == (None if n == 1 else f"{n - 1:04d}")

    base = make_url(TEST_DB_URL)
    admin_url = base.set(database="postgres").render_as_string(hide_password=False)
    migrate_url = base.set(database=MIGRATE_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(admin_url))
    cfg.cmd_opts = None
    cfg.attributes["url"] = migrate_url
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0042")
    command.upgrade(cfg, "head")


def test_scoped_rules_migration_keeps_old_rules_as_any() -> None:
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

    command.upgrade(cfg, "0054")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1','a@b.c','x', now())"
        )
    )
    for action in ("GMAIL_SEND_EMAIL", "SUPABASE_BETA_RUN_SQL_QUERY"):
        asyncio.run(
            run(
                "INSERT INTO standing_permissions (owner_id, agent_id, app, action, created_at) "
                f"VALUES ('u1','agt','x','{action}', now())"
            )
        )
    command.upgrade(cfg, "head")
    rows = asyncio.run(
        run("SELECT action, scope_kind, scope::text, id LIKE 'spr_%' FROM standing_permissions")
    )
    assert [tuple(r) for r in rows] == [("GMAIL_SEND_EMAIL", "any", "{}", True)]
    command.downgrade(cfg, "0054")
    command.upgrade(cfg, "head")


def test_0066_one_employee_chat_per_person() -> None:
    """Each person has their own live chat thread with an AI employee; the downgrade archives
    everyone's but the owner's, so the one-chat-per-employee index fits again."""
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

    command.upgrade(cfg, "head")
    for uid in ("u1", "u2"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, transcript, "
            "created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', 'ready', '[]', '[]', now(), "
            "now())"
        )
    )

    def thread(tid: str, owner: str) -> str:
        return (
            "INSERT INTO assistant_threads (id, owner_id, title, agent_id, created_at, "
            f"updated_at) VALUES ('{tid}', '{owner}', '', 'p1', now(), now())"
        )

    asyncio.run(run(thread("t1", "u1")))
    asyncio.run(run(thread("t2", "u2")))  # another person's own chat is fine
    with pytest.raises(ProgrammingError, match="uq_assistant_threads_employee_chat"):
        asyncio.run(run(thread("t3", "u2")))  # but one live chat each
    command.downgrade(cfg, "0065")
    rows = asyncio.run(run("SELECT id, archived_at IS NOT NULL FROM assistant_threads ORDER BY id"))
    assert [tuple(r) for r in rows] == [("t1", False), ("t2", True)]
    command.upgrade(cfg, "head")


def test_0067_routine_threads_per_person() -> None:
    """A routine has one thread per person running it; the downgrade archives and unlinks the
    threads of everyone but the agent's owner, so the one-thread-per-routine index fits again."""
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

    command.upgrade(cfg, "head")
    for uid in ("u1", "u2"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, title, prompt, status, messages, transcript, "
            "created_at, updated_at) VALUES ('p1', 'u1', 't', 'p', 'ready', '[]', '[]', now(), "
            "now())"
        )
    )

    def thread(tid: str, owner: str) -> str:
        return (
            "INSERT INTO assistant_threads (id, owner_id, title, agent_id, routine_id, "
            f"created_at, updated_at) VALUES ('{tid}', '{owner}', '', 'p1', 'r1', now(), now())"
        )

    asyncio.run(run(thread("t1", "u1")))
    asyncio.run(run(thread("t2", "u2")))  # another person's thread of the same routine
    with pytest.raises(ProgrammingError, match="uq_assistant_threads_routine_id"):
        asyncio.run(run(thread("t3", "u2")))  # but one each
    command.downgrade(cfg, "0066")
    rows = asyncio.run(
        run("SELECT id, routine_id, archived_at IS NOT NULL FROM assistant_threads ORDER BY id")
    )
    assert [tuple(r) for r in rows] == [("t1", "r1", False), ("t2", None, True)]
    command.upgrade(cfg, "head")


def test_migration_moves_in_org_collaborators_keeps_outside_ones() -> None:
    """0069: a collaborator in the owner's organisation becomes a co-editor (an edit person
    share) and their collaborator row goes; one outside it keeps the collaborator row (helper
    mode); open, unused invite links are revoked. The new co-editor's helper threads stay the
    owner's, and their running helper jobs stop (the approvals they wait on expire). The
    downgrade turns co-editors still in the owner's organisation back into collaborators."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from zerolag.accounts.models import User
    from zerolag.orgs.access import can
    from zerolag.sharing.access import agent_access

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

    command.upgrade(cfg, "0068")
    for uid in ("owner", "inside", "outside"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    for oid in ("o1", "o2"):
        asyncio.run(
            run(f"INSERT INTO organisations (id, name, created_at) VALUES ('{oid}', 'O', now())")
        )
    for oid, uid in (("o1", "owner"), ("o1", "inside"), ("o2", "outside")):
        asyncio.run(
            run(
                "INSERT INTO org_members (org_id, user_id, role, joined_at) "
                f"VALUES ('{oid}', '{uid}', 'admin', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, kind, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'owner', 'agent', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    for uid in ("inside", "outside"):
        asyncio.run(
            run(
                "INSERT INTO project_collaborators (project_id, user_id, added_by, created_at) "
                f"VALUES ('p1', '{uid}', 'owner', '2026-12-01T00:00:00Z')"
            )
        )
    for lid, used, revoked in (
        ("l_open", "NULL", "NULL"),
        ("l_used", "now()", "NULL"),
        ("l_cancelled", "NULL", "'2026-12-02T00:00:00Z'"),
    ):
        asyncio.run(
            run(
                "INSERT INTO project_invite_links (id, project_id, token_hash, created_by, "
                f"created_at, expires_at, used_at, revoked_at) VALUES ('{lid}', 'p1', '{lid}', "
                f"'owner', now(), now() + interval '7 days', {used}, {revoked})"
            )
        )

    # Each collaborator's helper thread on the agent, with a job waiting on an approval.
    for uid in ("inside", "outside"):
        asyncio.run(
            run(
                "INSERT INTO assistant_threads (id, owner_id, title, agent_id, helper_user_id, "
                f"created_at, updated_at) VALUES ('th_{uid}', 'owner', '', 'p1', '{uid}', now(), "
                "now())"
            )
        )
        asyncio.run(
            run(
                "INSERT INTO assistant_jobs (id, thread_id, owner_id, agent_id, kind, model, "
                "status, steps, spent_usd, active_seconds, max_steps, max_usd, max_seconds, "
                f"input_json, created_at, actor_user_id) VALUES ('j_{uid}', 'th_{uid}', 'owner', "
                f"'p1', 'assistant', 'm', 'waiting', 0, 0, 0, 10, 1, 600, 'x', now(), '{uid}')"
            )
        )
        asyncio.run(
            run(
                "INSERT INTO approvals (id, owner_id, agent_id, summary, status, dedupe_key, "
                f"created_at, expires_at, edited) VALUES ('a_{uid}', 'owner', 'p1', '', "
                "'pending', 'k', now(), now() + interval '1 day', false)"
            )
        )
        asyncio.run(
            run(
                "INSERT INTO assistant_steps (id, job_id, seq, kind, name, status, cost_usd, "
                f"seconds, created_at, approval_id) VALUES ('s_{uid}', 'j_{uid}', 0, 'tool', "
                f"'app_run', 'started', 0, 0, now(), 'a_{uid}')"
            )
        )

    command.upgrade(cfg, "head")
    rows = asyncio.run(
        run(
            "SELECT kind, thing_id, owner_id, audience_kind, audience_id, level, created_by, "
            "created_at = '2026-12-01T00:00:00Z', id LIKE 'shr_%' FROM shares"
        )
    )
    assert [tuple(r) for r in rows] == [
        ("agent", "p1", "owner", "person", "inside", "edit", "owner", True, True)
    ]
    rows = asyncio.run(run("SELECT user_id FROM project_collaborators"))
    assert [tuple(r) for r in rows] == [("outside",)]
    rows = asyncio.run(
        run(
            "SELECT id, revoked_at IS NOT NULL, revoked_at = '2026-12-02T00:00:00Z' "
            "FROM project_invite_links ORDER BY id"
        )
    )
    assert [tuple(r) for r in rows] == [
        ("l_cancelled", True, True),
        ("l_open", True, False),
        ("l_used", False, None),
    ]

    # the co-editor's helper job stops and its approval expires; the outside one's runs on
    rows = asyncio.run(
        run(
            "SELECT j.id, j.stop_requested, a.status FROM assistant_jobs j "
            "JOIN approvals a ON a.id = 'a_' || substr(j.id, 3) ORDER BY j.id"
        )
    )
    assert [tuple(r) for r in rows] == [
        ("j_inside", True, "expired"),
        ("j_outside", False, "pending"),
    ]
    rows = asyncio.run(run("SELECT id FROM assistant_threads ORDER BY id"))
    assert [tuple(r) for r in rows] == [("th_inside",), ("th_outside",)]  # history, kept

    async def access() -> tuple[str, str, bool]:
        engine = create_async_engine(migrate_url)
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            outside = await s.get(User, "outside")
            inside = await s.get(User, "inside")
            role = (await agent_access("p1", s, outside)).role
            inside_role = (await agent_access("p1", s, inside)).role
            edits = await can(s, inside, "edit", "agent", "owner", "p1")
        await engine.dispose()
        return role, inside_role, edits

    assert asyncio.run(access()) == ("collaborator", "editor", True)

    # A co-editor who has left the organisation since isn't made a collaborator again.
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('gone', 'gone@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, "
            "level, created_by, created_at) VALUES ('s_gone', 'agent', 'p1', 'owner', 'person', "
            "'gone', 'edit', 'owner', '2026-12-01T00:00:00Z')"
        )
    )

    command.downgrade(cfg, "0068")
    rows = asyncio.run(
        run(
            "SELECT user_id, added_by, created_at = '2026-12-01T00:00:00Z' "
            "FROM project_collaborators ORDER BY user_id"
        )
    )
    assert [tuple(r) for r in rows] == [("inside", "owner", True), ("outside", "owner", True)]
    assert asyncio.run(run("SELECT id FROM shares")) == []
    with pytest.raises(ProgrammingError, match="ck_shares_audience_kind"):
        asyncio.run(
            run(
                "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, "
                "level, created_by, created_at) VALUES ('s', 'agent', 'p1', 'owner', 'person', "
                "'inside', 'edit', 'owner', now())"
            )
        )
    command.upgrade(cfg, "head")


def test_0070_editor_actor_and_person_shares_at_edit() -> None:
    """0070: "editor" is a feedback source and a Changes actor; a person share is always at
    edit level. The downgrade records a co-editor's rows as a collaborator's."""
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

    command.upgrade(cfg, "head")
    for uid in ("u1", "u2"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, kind, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 'agent', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO feedback_items (id, project_id, owner_id, source, origin, run_id, "
            "rating, content_ciphertext, label, status, created_at, updated_at, rater_id) VALUES "
            "('fbi_1', 'p1', 'u1', 'editor', 'test', 'r1', 'down', 'x', 'fix', 'received', "
            "now(), now(), 'u2')"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO agent_changes (id, project_id, owner_id, kind, summary, created_at, "
            "actor) VALUES ('c1', 'p1', 'u1', 'case_added', 's', now(), 'editor')"
        )
    )
    with pytest.raises(ProgrammingError, match="ck_shares_person_edit"):
        asyncio.run(
            run(
                "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, "
                "level, created_by, created_at) VALUES ('s', 'agent', 'p1', 'u1', 'person', "
                "'u2', 'use', 'u1', now())"
            )
        )
    command.downgrade(cfg, "0069")
    assert asyncio.run(run("SELECT source FROM feedback_items")) == [("collaborator",)]
    assert asyncio.run(run("SELECT actor FROM agent_changes")) == [("collaborator",)]
    with pytest.raises(ProgrammingError, match="ck_feedback_items_source"):
        asyncio.run(run("UPDATE feedback_items SET source = 'editor'"))
    command.upgrade(cfg, "head")


def test_0071_a_coeditors_own_employee_run_keeps_a_raters_copy() -> None:
    """0071: a feedback item can hold the rater's whole copy beside its content (a co-editor's
    own AI employee run); the downgrade drops the copy and keeps the item."""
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

    command.upgrade(cfg, "head")
    for uid in ("u1", "u2"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, kind, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 'agent', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO feedback_items (id, project_id, owner_id, source, origin, run_id, "
            "rating, content_ciphertext, rater_ciphertext, label, status, created_at, "
            "updated_at, rater_id) VALUES ('fbi_1', 'p1', 'u1', 'editor', 'chat', 'r1', 'down', "
            "'shared', 'whole', 'fix', 'received', now(), now(), 'u2')"
        )
    )
    command.downgrade(cfg, "0070")
    assert asyncio.run(run("SELECT id, content_ciphertext FROM feedback_items")) == [
        ("fbi_1", "shared")
    ]
    command.upgrade(cfg, "head")
    assert asyncio.run(run("SELECT rater_ciphertext FROM feedback_items")) == [(None,)]


def test_0072_a_coeditors_release_is_theirs() -> None:
    """0072: "editor" releases an improvement and moves a version live in the deploy history;
    the downgrade records it as the owner's."""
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

    command.upgrade(cfg, "head")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, kind, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 'agent', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO deploy_events (id, project_id, owner_id, version_number, actor, "
            "rollback, at) VALUES ('dev_1', 'p1', 'u1', 2, 'editor', false, now())"
        )
    )
    command.downgrade(cfg, "0071")
    assert asyncio.run(run("SELECT actor FROM deploy_events")) == [("owner",)]
    with pytest.raises(ProgrammingError, match="ck_deploy_events_actor"):
        asyncio.run(run("UPDATE deploy_events SET actor = 'editor'"))
    command.upgrade(cfg, "head")
    asyncio.run(run("UPDATE deploy_events SET actor = 'editor'"))
    assert asyncio.run(run("SELECT actor FROM deploy_events")) == [("editor",)]


def test_0075_payer_on_plan_versions_and_builds() -> None:
    """0075: a plan version and a build keep who pays for the work that follows them; a payer
    whose account is deleted becomes NULL (the owner's), and the downgrade drops the columns."""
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

    command.upgrade(cfg, "head")
    for uid in ("u1", "u2"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, kind, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 'agent', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO prd_versions (id, project_id, owner_id, version, data, created_at, "
            "payer_id) VALUES ('prd_1', 'p1', 'u1', 1, '{}', now(), 'u2')"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, stages, "
            "cases, checks, candidate, created_at, payer_id) VALUES ('bld_1', 'p1', 'u1', 1, "
            "'ready', 0, '[]', '[]', '[]', false, now(), 'u2')"
        )
    )
    asyncio.run(run("DELETE FROM users WHERE id = 'u2'"))
    assert asyncio.run(run("SELECT payer_id FROM prd_versions")) == [(None,)]
    assert asyncio.run(run("SELECT payer_id FROM builds")) == [(None,)]
    command.downgrade(cfg, "0074")
    cols = asyncio.run(
        run(
            "SELECT table_name FROM information_schema.columns WHERE column_name = 'payer_id' "
            "AND table_name IN ('prd_versions', 'builds')"
        )
    )
    assert cols == []
    command.upgrade(cfg, "head")


def test_0078_memory_and_connection_shares() -> None:
    """0078: a share may name a memory fact (use only) or an app connection (read, draft or
    act, with an optional approver, connections only); person shares stay agent and skill at
    edit. A deleted approver becomes NULL (the owner). The downgrade drops the new shares."""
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

    def insert(sid: str, kind: str, audience: str, level: str, approver: str = "NULL") -> None:
        asyncio.run(
            run(
                "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, "
                f"level, created_by, created_at, approver_id) VALUES ('{sid}', '{kind}', "
                f"'t_{sid}', 'u1', '{audience}', 'o1', '{level}', 'u1', now(), {approver})"
            )
        )

    command.upgrade(cfg, "head")
    for uid in ("u1", "u2"):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now())"
            )
        )
    insert("m1", "memory", "organisation", "use")
    for level in ("read", "draft", "act"):
        insert(f"c_{level}", "connection", "department", level, "'u2'")
    insert("a1", "agent", "organisation", "use")
    insert("k1", "skill", "organisation", "edit")
    insert("w1", "wiki", "organisation", "use")  # plan 3's collections still share
    for sid, kind, audience, level, approver, check in (
        ("x1", "memory", "organisation", "edit", "NULL", "ck_shares_level"),
        ("x2", "connection", "organisation", "use", "NULL", "ck_shares_level"),
        ("x3", "agent", "organisation", "act", "NULL", "ck_shares_level"),
        ("x4", "agent", "organisation", "use", "'u2'", "ck_shares_approver"),
        ("x5", "memory", "person", "use", "NULL", "ck_shares_person_edit"),
        ("x6", "connection", "person", "act", "NULL", "ck_shares_person_edit"),
        ("x7", "note", "organisation", "use", "NULL", "ck_shares_kind"),
    ):
        with pytest.raises(ProgrammingError, match=check):
            insert(sid, kind, audience, level, approver)
    asyncio.run(run("DELETE FROM users WHERE id = 'u2'"))
    assert asyncio.run(run("SELECT DISTINCT approver_id FROM shares")) == [(None,)]
    command.downgrade(cfg, "0077")
    assert asyncio.run(run("SELECT id FROM shares ORDER BY id")) == [("a1",), ("k1",), ("w1",)]
    cols = asyncio.run(
        run(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'shares' "
            "AND column_name = 'approver_id'"
        )
    )
    assert cols == []
    with pytest.raises(ProgrammingError, match="ck_shares_kind"):
        asyncio.run(
            run(
                "INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, "
                "level, created_by, created_at) VALUES ('m2', 'memory', 't', 'u1', "
                "'organisation', 'o1', 'use', 'u1', now())"
            )
        )
    command.upgrade(cfg, "head")


def test_0079_memory_share_events() -> None:
    """0079: memory events may record a fact being shared and unshared; the downgrade drops
    those events and the old check comes back."""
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

    def event(eid: str, name: str) -> None:
        asyncio.run(
            run(
                "INSERT INTO memory_events (id, owner_id, memory_id, event, actor, at) "
                f"VALUES ('{eid}', 'u1', 'm1', '{name}', 'owner', now())"
            )
        )

    command.upgrade(cfg, "head")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    for eid, name in (("e1", "saved"), ("e2", "shared"), ("e3", "unshared")):
        event(eid, name)
    with pytest.raises(ProgrammingError, match="ck_memory_events_event"):
        event("e4", "lent")
    command.downgrade(cfg, "0078")
    assert asyncio.run(run("SELECT id FROM memory_events ORDER BY id")) == [("e1",)]
    with pytest.raises(ProgrammingError, match="ck_memory_events_event"):
        event("e5", "shared")
    command.upgrade(cfg, "head")


def test_0080_app_call_connection() -> None:
    """0080: an app call records the connection it used and in whose name it ran; older rows
    keep NULL, and the downgrade drops both columns."""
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

    def columns() -> set[str]:
        rows = asyncio.run(
            run("SELECT column_name FROM information_schema.columns WHERE table_name = 'app_calls'")
        )
        return {r[0] for r in rows}

    command.upgrade(cfg, "0079")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    call = (
        "INSERT INTO app_calls (id, owner_id, app, action, risk, outcome, duration_ms, "
        "args_sha256, created_at) VALUES ('{id}', 'u1', 'gmail', 'A', 'read', 'ok', 0, 'h', now())"
    )
    asyncio.run(run(call.format(id="c1")))
    command.upgrade(cfg, "head")
    assert {"connection_id", "connection_owner_id"} <= columns()
    assert asyncio.run(
        run("SELECT connection_id, connection_owner_id FROM app_calls WHERE id = 'c1'")
    ) == [(None, None)]
    asyncio.run(
        run(
            "UPDATE app_calls SET connection_id = 'con_1', connection_owner_id = 'u2' "
            "WHERE id = 'c1'"
        )
    )
    command.downgrade(cfg, "0079")
    assert not {"connection_id", "connection_owner_id"} & columns()
    assert asyncio.run(run("SELECT id FROM app_calls")) == [("c1",)]
    command.upgrade(cfg, "head")


def test_0081_approval_approver() -> None:
    """0081: a card on a colleague's shared connection is pinned to it and names who answers
    it; older cards keep NULL, and the downgrade drops both columns and the index."""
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

    def columns() -> set[str]:
        rows = asyncio.run(
            run("SELECT column_name FROM information_schema.columns WHERE table_name = 'approvals'")
        )
        return {r[0] for r in rows}

    def indexes() -> set[str]:
        rows = asyncio.run(run("SELECT indexname FROM pg_indexes WHERE tablename = 'approvals'"))
        return {r[0] for r in rows}

    command.upgrade(cfg, "0080")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO approvals (id, owner_id, summary, status, dedupe_key, created_at, "
            "expires_at, edited) VALUES ('a1', 'u1', 's', 'pending', 'k', now(), now(), false)"
        )
    )
    command.upgrade(cfg, "head")
    assert {"connection_id", "approver_id"} <= columns()
    assert "ix_approvals_approver_id_status" in indexes()
    assert asyncio.run(run("SELECT connection_id, approver_id FROM approvals")) == [(None, None)]
    asyncio.run(run("UPDATE approvals SET connection_id = 'con_1', approver_id = 'u2'"))
    command.downgrade(cfg, "0080")
    assert not {"connection_id", "approver_id"} & columns()
    assert "ix_approvals_approver_id_status" not in indexes()
    assert asyncio.run(run("SELECT id FROM approvals")) == [("a1",)]
    command.upgrade(cfg, "head")


def test_0082_standalone_build_files_removed() -> None:
    """0082 deletes the download's `.standalone/` build files and keeps the rest."""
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

    command.upgrade(cfg, "0081")
    asyncio.run(
        run(
            "INSERT INTO users (id, email, password_hash, created_at) "
            "VALUES ('u1', 'u1@x.io', 'x', now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO projects (id, owner_id, kind, title, prompt, status, messages, "
            "transcript, created_at, updated_at) VALUES ('p1', 'u1', 'agent', 't', 'p', "
            "'ready', '[]', '[]', now(), now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO builds (id, project_id, owner_id, prd_version, status, round, "
            "stages, cases, checks, candidate, created_at) VALUES ('b1', 'p1', 'u1', 1, "
            "'ready', 0, '[]', '[]', '[]', false, now())"
        )
    )
    asyncio.run(
        run(
            "INSERT INTO build_files (build_id, path, content) VALUES "
            "('b1', '.standalone/x', 'a'), ('b1', 'app/main.py', 'b')"
        )
    )
    command.upgrade(cfg, "0082")
    assert asyncio.run(run("SELECT path FROM build_files")) == [("app/main.py",)]
    command.downgrade(cfg, "0081")
    command.upgrade(cfg, "head")


def test_0083_org_totals_from_one_person_caps() -> None:
    """0083: a one-person organisation takes its member's caps as its totals; a larger one
    gets none; the time zone is the first admin's. The downgrade drops the columns."""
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

    command.upgrade(cfg, "0082")
    for uid, daily, monthly, tz in (
        ("u1", "12", "100", "'Asia/Kolkata'"),
        ("u2", "30", "200", "'Europe/London'"),
        ("u3", "40", "NULL", "'America/New_York'"),
        ("u4", "NULL", "NULL", "NULL"),
    ):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at, daily_cap_usd, "
                f"monthly_cap_usd, timezone) VALUES ('{uid}', '{uid}@x.io', 'x', now(), "
                f"{daily}, {monthly}, {tz})"
            )
        )
    for oid in ("o1", "o2", "o4"):
        asyncio.run(
            run(f"INSERT INTO organisations (id, name, created_at) VALUES ('{oid}', 'n', now())")
        )
    for oid, uid, role, joined in (
        ("o1", "u1", "admin", "now()"),
        ("o2", "u3", "member", "now() - interval '2 days'"),
        ("o2", "u2", "admin", "now() - interval '1 day'"),
        ("o4", "u4", "admin", "now()"),
    ):
        asyncio.run(
            run(
                "INSERT INTO org_members (org_id, user_id, role, joined_at) "
                f"VALUES ('{oid}', '{uid}', '{role}', {joined})"
            )
        )
    command.upgrade(cfg, "0083")
    rows = asyncio.run(
        run("SELECT id, daily_cap_usd, monthly_cap_usd, timezone FROM organisations ORDER BY id")
    )
    assert [(r[0], r[1] and float(r[1]), r[2] and float(r[2]), r[3]) for r in rows] == [
        ("o1", 12.0, 100.0, "Asia/Kolkata"),
        ("o2", None, None, "Europe/London"),  # the first admin's, not the first member's
        ("o4", None, None, None),
    ]
    command.downgrade(cfg, "0082")
    cols = asyncio.run(
        run(
            "SELECT column_name FROM information_schema.columns WHERE table_name = "
            "'organisations' AND column_name IN ('daily_cap_usd', 'monthly_cap_usd', 'timezone')"
        )
    )
    assert cols == []
    command.upgrade(cfg, "head")


def test_0085_max_share_from_explicit_daily_caps() -> None:
    """0085: every explicit per-person daily cap becomes that person's ceiling
    (`max_share_usd`); a default one stays without. The downgrade drops the column."""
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

    command.upgrade(cfg, "0084")
    for uid, daily in (("u1", "2"), ("u2", "NULL")):
        asyncio.run(
            run(
                "INSERT INTO users (id, email, password_hash, created_at, daily_cap_usd) "
                f"VALUES ('{uid}', '{uid}@x.io', 'x', now(), {daily})"
            )
        )
    command.upgrade(cfg, "0085")
    rows = asyncio.run(run("SELECT id, daily_cap_usd, max_share_usd FROM users ORDER BY id"))
    assert [(r[0], r[1] and float(r[1]), r[2] and float(r[2])) for r in rows] == [
        ("u1", 2.0, 2.0),
        ("u2", None, None),
    ]
    command.downgrade(cfg, "0084")
    cols = asyncio.run(
        run(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'users' "
            "AND column_name = 'max_share_usd'"
        )
    )
    assert cols == []
    command.upgrade(cfg, "head")
