# ruff: noqa: F811
"""Knowledge snapshots: an agent's documents, packed into its download and searched there."""

import copy
import gzip
import io
import json
import zipfile

import numpy as np
from sqlalchemy import select
from test_generate_runner import PRD, package
from test_knowledge_routes import (
    ALPHA,
    BETA,
    _agent,
    _upload,
    _user,
    _wait_jobs,
    kapp,  # noqa: F401 - fixture
)

from zerolag.builder.models import PrdVersion
from zerolag.builder.prd import PrdView
from zerolag.generate.models import Build, BuildFile
from zerolag.knowledge import snapshot
from zerolag.tools import knowledge_local
from zerolag_knowledge.ingest.embed import FakeEmbedder
from zerolag_knowledge.models import Document

EMBED = FakeEmbedder().embed_query
GAMMA = "The Gamma ferry sails from Oslo to Kiel every Tuesday with room for two hundred cars. " * 3


async def _agent_with_docs(kapp):
    """An agent with Alpha and Gamma (on) and Beta (switched off)."""
    a = await _user(kapp, "a@example.com")
    agent = await _agent(a)
    await _upload(a, f"/api/knowledge/agents/{agent}/documents", "alpha.txt", ALPHA)
    await _upload(a, f"/api/knowledge/agents/{agent}/documents", "beta.txt", BETA)
    await _upload(a, f"/api/knowledge/agents/{agent}/documents", "gamma.txt", GAMMA)
    await _wait_jobs(kapp)
    async with kapp.state.sessionmaker() as s:
        beta = await s.scalar(select(Document.id).where(Document.filename == "beta.txt"))
    r = await a.put(f"/api/knowledge/agents/{agent}/documents/{beta}", json={"enabled": False})
    assert r.status_code in (200, 204)
    return a, agent


def _write(tmp_path, files: dict[str, bytes]):
    folder = tmp_path / "knowledge"
    folder.mkdir()
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return folder


async def test_export_then_search_finds_the_right_chunk(kapp, tmp_path) -> None:
    a, agent = await _agent_with_docs(kapp)
    try:
        async with kapp.state.sessionmaker() as s:
            out = await snapshot.export_snapshot(s, agent)
        assert set(out.files) == {"snapshot.jsonl.gz", "vectors.npy", "manifest.json"}
        folder = _write(tmp_path, out.files)
        rows = [json.loads(x) for x in gzip.decompress(out.files["snapshot.jsonl.gz"]).splitlines()]
        assert rows and len({r["document"] for r in rows}) == 2  # Alpha and Gamma
        assert set(rows[0]) == {"text", "header", "document", "unit", "page", "effective_date"}
        vectors = np.load(folder / "vectors.npy")
        assert vectors.dtype == np.float32 and vectors.shape == (len(rows), 768)
        assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-4)
        manifest = json.loads(out.files["manifest.json"])
        assert manifest["embed_model"] == "nomic-ai/nomic-embed-text-v1.5"
        assert manifest["counts"] == {"documents": 2, "chunks": len(rows)}
        assert out.documents == 2 and not out.large

        result = knowledge_local.search_snapshot(
            folder, "How much does the Alpha plan cost?", 3, embed=EMBED
        )
        assert result["refused"] is False and result["note"] == knowledge_local.NOTE
        top = result["passages"][0]
        assert "Alpha plan costs 10 dollars" in top["text"]
        assert top["n"] == 1
        assert set(top) == {"n", "text", "document", "unit", "page", "effective_date"}
        ferry = knowledge_local.search_snapshot(
            folder, "When does the ferry sail to Kiel?", 3, embed=EMBED
        )
        assert "Gamma ferry" in ferry["passages"][0]["text"]
    finally:
        await a.aclose()


async def test_switched_off_documents_are_not_exported(kapp, tmp_path) -> None:
    a, agent = await _agent_with_docs(kapp)
    try:
        async with kapp.state.sessionmaker() as s:
            out = await snapshot.export_snapshot(s, agent)
        text = gzip.decompress(out.files["snapshot.jsonl.gz"]).decode()
        assert "Alpha plan" in text
        assert "Beta rocket" not in text
        folder = _write(tmp_path, out.files)
        result = knowledge_local.search_snapshot(folder, "Beta rocket Kourou", 12, embed=EMBED)
        assert all("Beta rocket" not in p["text"] for p in result["passages"])
    finally:
        await a.aclose()


async def test_no_documents_exports_an_empty_snapshot_that_refuses(kapp, tmp_path) -> None:
    a = await _user(kapp, "a@example.com")
    try:
        agent = await _agent(a)
        async with kapp.state.sessionmaker() as s:
            out = await snapshot.export_snapshot(s, agent)
        assert out.chunks == 0
        folder = _write(tmp_path, out.files)
        result = knowledge_local.search_snapshot(folder, "anything", embed=EMBED)
        assert result == {"passages": [], "refused": True, "note": knowledge_local.NOTE}
    finally:
        await a.aclose()


async def test_a_snapshot_over_the_limit_is_refused(kapp, monkeypatch) -> None:
    a, agent = await _agent_with_docs(kapp)
    try:
        monkeypatch.setattr(snapshot, "MAX_BYTES", 1000)
        async with kapp.state.sessionmaker() as s:
            try:
                await snapshot.export_snapshot(s, agent)
            except snapshot.SnapshotTooLarge as e:
                assert str(e) == snapshot.TOO_LARGE
            else:
                raise AssertionError("not refused")
        await _ready_build(kapp, a, agent, ["knowledge_search"])
        r = await a.get(f"/api/projects/{agent}/package.zip")
        assert r.status_code == 409
        assert r.json()["detail"] == snapshot.TOO_LARGE
    finally:
        await a.aclose()


async def _ready_build(kapp, client, project_id: str, tools: list[str]) -> dict[str, str]:
    owner = (await client.get("/api/auth/me")).json()["id"]
    files, _ = package(tools=tools)
    data = PrdView.model_validate({**copy.deepcopy(PRD), "tools": tools}).model_dump(
        by_alias=True, mode="json"
    )
    async with kapp.state.sessionmaker() as s:
        s.add(PrdVersion(project_id=project_id, owner_id=owner, version=1, data=data))
        b = Build(project_id=project_id, owner_id=owner, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
    return files


def _zip(r) -> dict[str, bytes]:
    z = zipfile.ZipFile(io.BytesIO(r.content))
    return {n.split("/", 1)[1]: z.read(n) for n in z.namelist()}


async def test_a_knowledge_agents_download_carries_its_snapshot(kapp, tmp_path) -> None:
    a, agent = await _agent_with_docs(kapp)
    try:
        files = await _ready_build(kapp, a, agent, ["knowledge_search"])
        r = await a.get(f"/api/projects/{agent}/package.zip")
        assert r.status_code == 200, r.text
        assert "x-zerolag-warning" not in r.headers
        got = _zip(r)
        assert set(got) == set(files) | {
            "knowledge/snapshot.jsonl.gz",
            "knowledge/vectors.npy",
            "knowledge/manifest.json",
        }
        assert b"Alpha plan" in gzip.decompress(got["knowledge/snapshot.jsonl.gz"])
        assert b"fastembed==" in got["pyproject.toml"]
        assert b"nomic-ai/nomic-embed-text-v1.5" in got["Dockerfile"]
        assert b"## Knowledge" in got["README.md"]
    finally:
        await a.aclose()


async def test_a_large_snapshot_downloads_with_a_warning(kapp, monkeypatch) -> None:
    a, agent = await _agent_with_docs(kapp)
    try:
        await _ready_build(kapp, a, agent, ["knowledge_search"])
        monkeypatch.setattr(snapshot, "LARGE_BYTES", 10)
        r = await a.get(f"/api/projects/{agent}/package.zip")
        assert r.status_code == 200
        assert "over 200 MB" in r.headers["x-zerolag-warning"]
    finally:
        await a.aclose()


async def test_an_agent_without_knowledge_downloads_no_snapshot(kapp) -> None:
    a, agent = await _agent_with_docs(kapp)  # it has documents, but its plan doesn't search them
    try:
        files = await _ready_build(kapp, a, agent, ["calculator"])
        r = await a.get(f"/api/projects/{agent}/package.zip")
        got = _zip(r)
        assert set(got) == set(files)
        assert not any(p.startswith("knowledge/") for p in got)
        assert b"fastembed" not in got["pyproject.toml"] and b"numpy" not in got["pyproject.toml"]
        assert b"fastembed" not in got["Dockerfile"]
    finally:
        await a.aclose()
