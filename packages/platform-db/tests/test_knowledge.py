"""Knowledge sources, versions and chunks: the data layer (#78)."""

import asyncio
import itertools
import os
import uuid

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.knowledge import Chunk, KnowledgeStore, SourceNotFound, StatusConflict

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)
SHA = "a" * 64
STEPS = ["queued", "scanning", "parsing", "chunking", "embedding", "indexing"]


@pytest_asyncio.fixture
async def store():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    store = KnowledgeStore(db)
    store.acme = await db.create_tenant("Acme")
    store.globex = await db.create_tenant("Globex")
    yield store
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def source(store, tenant=None):
    return await store.create_source(
        tenant or store.acme, name="Handbook", created_by="alice", allowed_principals=["*"]
    )


async def version(store, src, sha=SHA, pipeline="p1"):
    return await store.add_version(
        src.tenant_id, src.id, sha256=sha, size_bytes=10, pipeline_version=pipeline
    )


async def to_indexing(store, v):
    for old, new in itertools.pairwise(STEPS):
        await store.advance(v.tenant_id, v.source_id, v.version, expected=[old], new=new)


async def test_versions_are_numbered_and_keyed_under_the_tenant(store):
    src = await source(store)
    one, created = await version(store, src)
    two, _ = await version(store, src, sha="b" * 64)
    assert created and (one.version, two.version) == (1, 2)
    assert one.object_key == f"tenants/{store.acme}/knowledge/{src.id}/v1/original"
    assert one.status == "queued"


async def test_the_same_upload_again_is_the_same_version(store):
    src = await source(store)
    one, _ = await version(store, src)
    again, created = await version(store, src)
    assert (again.version, created) == (one.version, False)
    other, created = await version(store, src, pipeline="p2")  # a new pipeline re-ingests
    assert created and other.version == 2


async def test_a_failed_upload_can_be_retried_as_a_new_version(store):
    src = await source(store)
    one, _ = await version(store, src)
    await store.fail(store.acme, src.id, 1, reason="unparseable")
    again, created = await version(store, src)
    assert created and again.version == 2 and one.version == 1


async def test_concurrent_uploads_get_distinct_versions(store):
    src = await source(store)
    results = await asyncio.gather(*(version(store, src, sha=f"{i:064x}") for i in range(5)))
    assert sorted(v.version for v, _ in results) == [1, 2, 3, 4, 5]


async def test_status_changes_are_compare_and_set(store):
    src = await source(store)
    await version(store, src)
    await store.advance(store.acme, src.id, 1, expected=["queued"], new="scanning")
    with pytest.raises(StatusConflict, match="scanning, not queued"):
        await store.advance(store.acme, src.id, 1, expected=["queued"], new="scanning")


async def test_only_a_ready_version_becomes_active_and_never_an_older_one(store):
    src = await source(store)
    one, _ = await version(store, src)
    two, _ = await version(store, src, sha="b" * 64)
    with pytest.raises(StatusConflict):
        await store.mark_ready(store.acme, src.id, 1)  # still queued
    await to_indexing(store, two)
    await store.mark_ready(store.acme, src.id, 2)
    await to_indexing(store, one)
    await store.mark_ready(store.acme, src.id, 1)  # finishes late
    assert (await store.get_source(store.acme, src.id)).active_version == 2
    assert (await store.mark_ready(store.acme, src.id, 2)).status == "ready"  # a retry


async def test_failing_never_touches_a_ready_version(store):
    src = await source(store)
    v, _ = await version(store, src)
    await to_indexing(store, v)
    await store.mark_ready(store.acme, src.id, 1)
    after = await store.fail(store.acme, src.id, 1, reason="late")
    assert after.status == "ready" and after.error is None


async def test_failure_records_its_reason_and_quarantine(store):
    src = await source(store)
    await version(store, src)
    failed = await store.fail(
        store.acme, src.id, 1, reason="malware", detail="Eicar", quarantine=True
    )
    assert failed.status == "failed" and failed.quarantined
    assert failed.error == {"reason": "malware", "detail": "Eicar"}
    assert (await store.get_source(store.acme, src.id)).active_version is None


async def test_chunks_are_replaced_not_duplicated(store):
    src = await source(store)
    await version(store, src)
    first = [Chunk(0, "a", ("H",), 1, 1), Chunk(1, "b", ("H",), 1, 1)]
    await store.replace_chunks(store.acme, src.id, 1, first)
    await store.replace_chunks(store.acme, src.id, 1, first[:1])  # a retried step
    assert await store.chunks(store.acme, src.id, 1) == first[:1]
    assert (await store.get_version(store.acme, src.id, 1)).chunk_count == 1


async def test_another_tenant_cant_see_or_use_a_source(store):
    src = await source(store)
    await version(store, src)
    with pytest.raises(SourceNotFound):
        await store.get_source(store.globex, src.id)
    with pytest.raises(SourceNotFound):
        await version(store, type(src)(**{**src.__dict__, "tenant_id": store.globex}))
    with pytest.raises(SourceNotFound):
        await store.get_version(store.globex, src.id, 1)


async def test_access_lists_are_stored_without_duplicates(store):
    src = await source(store)
    updated = await store.set_access(store.acme, src.id, ["alice", "bob", "alice"])
    assert updated.allowed_principals == ("alice", "bob")
