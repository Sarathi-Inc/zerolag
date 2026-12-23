import asyncio
import hashlib
import os
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

from zerolag import app as app_module
from zerolag.app import create_app
from zerolag.config import Settings
from zerolag.db import Base, import_all_models, make_sessionmaker
from zerolag.generate.build import stop_builds
from zerolag.knowledge.models import KnowledgeServiceBase
from zerolag.runtime import target as target_module
from zerolag.runtime.target import FakeTarget, Unavailable


def worker_db_url(base: str, worker: str | None) -> str:
    """Each xdist worker (`gw0`, `gw1`, …) gets its own database next to the base one, so
    workers never truncate each other's rows. Without xdist the base URL is used as is."""
    if worker is None:
        return base
    url = make_url(base)
    return url.set(database=f"{url.database}_{worker}").render_as_string(hide_password=False)


TEST_DB_URL = worker_db_url(
    os.environ.get(
        "ZEROLAG_TEST_DATABASE_URL",
        "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_test",
    ),
    os.environ.get("PYTEST_XDIST_WORKER"),
)


def side_db_name(name: str, test_db: str) -> str:
    """A side database (DBOS, migrations, eval reset) named for the test database it belongs
    to, so test runs going at once (other work trees, other workers) never share one."""
    return f"{name}_{hashlib.sha1(test_db.encode()).hexdigest()[:8]}"


def side_db(name: str) -> str:
    return side_db_name(name, make_url(TEST_DB_URL).database or "")


async def drop_side_databases(test_db_url: str) -> list[str]:
    """Drop every side database that belongs to this test database (`<name>_<hash>`, see
    `side_db_name`). Files drop theirs only when they start, so without this each run left
    them behind. The test database itself stays: the next run reuses it."""
    test_db = make_url(test_db_url).database or ""
    suffix = side_db_name("", test_db)  # "_<hash>"
    admin = create_async_engine(
        make_url(test_db_url).set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    try:
        async with admin.connect() as conn:
            names = list(
                await conn.scalars(
                    text(
                        "SELECT datname FROM pg_database "
                        "WHERE right(datname, :n) = :suffix AND datname <> :test_db"
                    ),
                    {"n": len(suffix), "suffix": suffix, "test_db": test_db},
                )
            )
            for name in names:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await admin.dispose()
    return names


def pytest_sessionfinish(session, exitstatus) -> None:
    """At the end of each session (each xdist worker has its own), drop its side databases."""
    try:
        asyncio.run(drop_side_databases(TEST_DB_URL))
    except (OSError, SQLAlchemyError) as e:  # cleanup must never fail the run
        print(f"\nCould not drop this run's side databases: {type(e).__name__}")


async def ensure_database(url: str) -> None:
    """Create the database if it's missing, with the `vector` extension the memory columns
    need, so a fresh test Postgres needs no manual step."""
    parsed = make_url(url)
    admin = create_async_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            found = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": parsed.database}
            )
            if not found:
                await conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        await admin.dispose()
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    finally:
        await engine.dispose()


_REAL_DEFAULT_TARGET = target_module.default_target


@pytest.fixture(scope="session", autouse=True)
def _no_real_docker():
    """No test reaches the real Docker daemon through `create_app` (its startup sweep would
    remove a developer's real preview containers). Opt-in `-m docker` tests drive
    LocalDocker directly; a test that needs the real default undoes this with monkeypatch."""
    with pytest.MonkeyPatch.context() as mp:
        unavailable = lambda network: Unavailable()
        mp.setattr(target_module, "default_target", unavailable)
        if hasattr(app_module, "default_target"):
            mp.setattr(app_module, "default_target", unavailable)
        yield


@pytest.fixture
def real_default_target(monkeypatch: pytest.MonkeyPatch):
    """Undo `_no_real_docker` for one test (it must stub the daemon itself)."""
    monkeypatch.setattr(target_module, "default_target", _REAL_DEFAULT_TARGET)
    if hasattr(app_module, "default_target"):
        monkeypatch.setattr(app_module, "default_target", _REAL_DEFAULT_TARGET)
    return _REAL_DEFAULT_TARGET


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url=TEST_DB_URL,
        anthropic_api_key="test-upstream-key",
        pools_on_plan=False,  # no background test writing after every plan version
        rebuild_check_on_build=False,  # no background saved-test runs after every rebuild
    )


@pytest_asyncio.fixture(scope="session")
async def _engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DB_URL)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _schema(_engine: AsyncEngine) -> None:
    await ensure_database(TEST_DB_URL)
    import_all_models()
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)


async def tables_to_empty(conn: AsyncConnection) -> list[str]:
    """The tables a test may have written to: every table with a row, plus every table that
    owns a sequence (so `RESTART IDENTITY` still resets each counter). Emptying all 42 tables
    before every test cost about 185 ms; this check costs under 1 ms."""
    names = [t.name for t in Base.metadata.sorted_tables]
    if not names:
        return []
    has_rows = (
        await conn.execute(
            text("SELECT " + ", ".join(f'EXISTS (SELECT 1 FROM "{n}")' for n in names))
        )
    ).one()
    owns_sequence = set(
        (
            await conn.execute(
                text(
                    "SELECT DISTINCT c.relname FROM pg_depend d "
                    "JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S' "
                    "JOIN pg_class c ON c.oid = d.refobjid "
                    "WHERE d.deptype IN ('a', 'i')"
                )
            )
        ).scalars()
    )
    return [f'"{n}"' for n, rows in zip(names, has_rows, strict=True) if rows or n in owns_sequence]


@pytest_asyncio.fixture(autouse=True)
async def _truncate(_schema: None, _engine: AsyncEngine) -> None:
    async with _engine.begin() as conn:
        tables = await tables_to_empty(conn)
        if tables:
            await conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


class UpstreamMock:
    """httpx client on a MockTransport; tests set `.handler` to script upstream replies."""

    def __init__(self) -> None:
        self.handler: Callable[[httpx.Request], httpx.Response] = lambda request: httpx.Response(
            500, json={"error": "no upstream handler set"}
        )
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._dispatch))

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        return self.handler(request)


@pytest_asyncio.fixture
async def upstream_mock() -> AsyncIterator[UpstreamMock]:
    mock = UpstreamMock()
    yield mock
    await mock.client.aclose()


@pytest.fixture
def fake_target() -> FakeTarget:
    """The `app`'s agent runtime: tests never reach a real Docker daemon. A test sets
    `app_factory` to serve an agent app from its containers."""
    return FakeTarget()


@pytest_asyncio.fixture
async def app(settings: Settings, upstream_mock: UpstreamMock, fake_target: FakeTarget):
    application = create_app(
        settings,
        upstream=upstream_mock.client,
        provider_keys={"openai": "test-openai-key"},
        target=fake_target,
        agent_http=fake_target.client(),
    )
    yield application
    await stop_builds()  # background builds started by the test
    await application.state.agent_http.aclose()
    await application.state.engine.dispose()


@pytest_asyncio.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


@pytest_asyncio.fixture
async def small_pool_app(settings: Settings, upstream_mock: UpstreamMock):
    """An app whose engine has exactly one pooled connection (no overflow)."""
    fake = FakeTarget()
    application = create_app(
        settings, upstream=upstream_mock.client, target=fake, agent_http=fake.client()
    )
    await application.state.engine.dispose()
    application.state.engine = create_async_engine(
        TEST_DB_URL, pool_size=1, max_overflow=0, pool_timeout=2
    )
    application.state.sessionmaker = make_sessionmaker(application.state.engine)
    yield application
    await application.state.engine.dispose()


@pytest_asyncio.fixture
async def kdb(_engine: AsyncEngine):
    """The `knowledge` schema (package and service tables), dropped again afterwards."""
    from zerolag.proxy.metering import UsageEvent  # noqa: F401
    from zerolag.proxy.tokens import ModelToken  # noqa: F401
    from zerolag_knowledge.db import create_schema

    async with _engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
    await create_schema(_engine)
    async with _engine.begin() as conn:
        await conn.run_sync(KnowledgeServiceBase.metadata.create_all)
        # Package tables get this index from migration 0011 only.
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX uq_knowledge_bases_agent ON knowledge.knowledge_bases "
                "(account_id, agent_id) WHERE level = 'agent'"
            )
        )
    yield async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
