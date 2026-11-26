"""Files into and out of connector steps (ADR 0019 §4-6, #244): only a run's own files,
only clean ones, as the piece's file value; written files become scanned run files."""

import base64
from dataclasses import dataclass, replace

import pytest

from agent_engine import ConnectorCall, NodeError
from agent_spec import CanonicalError
from agent_worker.files import FileVault
from agent_worker.payloads import InMemoryObjectStore
from agent_worker.run_files import MARK, RunFiles

PDF = b"%PDF-1.7\n% invoice\n%%EOF\n"


@dataclass
class Row:
    id: str
    name: str
    media_type: str
    size: int
    state: str
    run_id: str | None
    reason: str | None = None

    def ref(self):
        return {"file_id": self.id, "name": self.name, "media_type": self.media_type,
                "size": self.size}  # fmt: skip


class Index:
    def __init__(self):
        self.rows, self.verdicts = {}, {}

    async def many(self, tenant_id, ids):
        return {i: self.rows[i] for i in ids if i in self.rows}

    async def add(self, tenant_id, file_id, *, name, media_type, size, sha256, origin,
                  owner_id=None, run_id=None, state="scanning"):  # fmt: skip
        self.rows[file_id] = Row(file_id, name, media_type, size, state, run_id)
        return self.rows[file_id]

    async def scanned(self, tenant_id, file_id, clean, reason):
        self.verdicts[file_id] = (clean, reason)


class Scanner:
    def __init__(self, clean=True):
        self.clean = clean

    async def scan(self, data):
        from agent_worker.knowledge.scanner import ScanResult

        return ScanResult(self.clean, None if self.clean else "Eicar-Test-Signature")


def call(**kw):
    base = dict(execution_id="exec_1", node_id="send", instance="send", connector="mail",
                action="messages.send", input={}, idempotency_key="k", side_effects=True,
                attempt=1, tenant_id="t1", principal_id="olga")  # fmt: skip
    base["files"] = ("fil_" + "a" * 32,)  # its scope: the file its input named
    return ConnectorCall(**{**base, **kw})


@pytest.fixture
async def world():
    index, vault = Index(), FileVault(InMemoryObjectStore())
    mine = "fil_" + "a" * 32
    index.rows[mine] = Row(mine, "invoice.pdf", "application/pdf", len(PDF), "clean", None)
    await vault.put("t1", mine, PDF)
    return {"index": index, "vault": vault, "mine": mine}


async def test_a_run_file_reaches_the_piece_as_its_own_file_value(world):
    files = RunFiles(world["index"], world["vault"])
    ref = world["index"].rows[world["mine"]].ref()
    props = await files.inline(call(), {"to": "a@b.co", "attachments": [{"file": ref}]})
    [attachment] = props["attachments"]
    assert attachment["file"] == {MARK: True, "filename": "invoice.pdf", "extension": "pdf",
                                  "base64": base64.b64encode(PDF).decode()}  # fmt: skip
    assert props["to"] == "a@b.co"


async def test_only_its_own_clean_files(world):
    files, index = RunFiles(world["index"], world["vault"]), world["index"]
    other = "fil_" + "b" * 32
    index.rows[other] = Row(other, "salaries.pdf", "application/pdf", 10, "clean", "exec_other")
    with pytest.raises(NodeError) as refused:  # a model naming another file
        await files.inline(call(), {"file": {"file_id": other}})
    assert refused.value.code is CanonicalError.NOT_AUTHORIZED
    with pytest.raises(NodeError):  # nor one that doesn't exist
        await files.inline(call(), {"file": {"file_id": "fil_" + "c" * 32}})
    made = "fil_" + "d" * 32  # one this run's own step made: its own
    index.rows[made] = Row(made, "out.pdf", "application/pdf", len(PDF), "clean", "exec_1")
    await world["vault"].put("t1", made, PDF)
    assert (await files.inline(call(), {"file": {"file_id": made}}))["file"][MARK]
    index.rows[made] = replace(index.rows[made], state="scanning")
    with pytest.raises(NodeError, match="scanning"):
        await files.inline(call(), {"file": {"file_id": made}})


async def test_a_step_takes_a_bounded_amount_of_files(world):
    files = RunFiles(world["index"], world["vault"], max_call_bytes=len(PDF) - 1)
    with pytest.raises(NodeError, match="at most"):
        await files.inline(call(), {"file": {"file_id": world["mine"]}})


async def test_a_file_a_piece_writes_is_kept_encrypted_and_scanned(world):
    files = RunFiles(world["index"], world["vault"], Scanner(clean=True))
    [kept] = await files.keep(call(), [{"name": "reply.pdf",
                                        "data": base64.b64encode(PDF).decode()}])  # fmt: skip
    assert kept["state"] == "clean" and kept["media_type"] == "application/pdf"
    assert world["index"].rows[kept["file_id"]].run_id == "exec_1"  # the run's file
    assert await world["vault"].get("t1", kept["file_id"]) == PDF


async def test_an_infected_file_a_piece_writes_is_refused_and_its_bytes_go(world):
    files = RunFiles(world["index"], world["vault"], Scanner(clean=False))
    [kept] = await files.keep(call(), [{"name": "virus.pdf",
                                        "data": base64.b64encode(PDF).decode()}])  # fmt: skip
    assert kept["state"] == "refused" and "Eicar" in kept["reason"]
    assert world["index"].verdicts[kept["file_id"]] == (False, kept["reason"])
    from agent_worker.payloads import PayloadIntegrityError

    with pytest.raises(PayloadIntegrityError, match="missing"):  # its bytes are gone
        await world["vault"].get("t1", kept["file_id"])


async def test_an_action_can_take_fewer_bytes_than_the_platform(world):
    """Gmail's send takes 18 MB of attachments, less than a step's 20 MB (#247)."""
    files = RunFiles(world["index"], world["vault"])
    ref = {"file_id": world["mine"]}
    with pytest.raises(NodeError, match=f"at most {len(PDF) - 1} bytes") as refused:
        await files.inline(call(), {"attachments": [{"file": ref}]}, max_bytes=len(PDF) - 1)
    assert refused.value.code is CanonicalError.INVALID_INPUT
    sent = await files.inline(call(), {"attachments": [{"file": ref}]}, max_bytes=len(PDF))
    assert sent["attachments"][0]["file"][MARK]
    roomy = RunFiles(world["index"], world["vault"], max_call_bytes=len(PDF) - 1)
    with pytest.raises(NodeError):  # an action can't take more than the platform does
        await roomy.inline(call(), {"file": ref}, max_bytes=10 * len(PDF))


def test_gmails_send_takes_at_most_18_mb_of_attachments():
    from pathlib import Path

    from agent_spec.catalog import load_catalog

    root = Path(__file__).resolve().parents[3]
    send = load_catalog(root / "connectors" / "catalog").get("gmail", "1.0.0").actions[
        "messages.send"]  # fmt: skip
    assert send.max_file_bytes == 18 * 1024 * 1024
    assert send.input_schema["properties"]["attachments"]["maxItems"] == 10


async def test_a_connector_step_holds_to_its_actions_limit(monkeypatch):
    """The worker hands the action's own limit to the files it inlines."""
    from types import SimpleNamespace

    from agent_worker.connectors import CatalogConnectors

    seen = {}

    class Files:
        async def inline(self, call, props, *, max_bytes=None):
            seen["max_bytes"] = max_bytes
            raise NodeError(CanonicalError.INVALID_INPUT, "stop here")

    connectors = CatalogConnectors.__new__(CatalogConnectors)
    connectors.files = Files()
    action = SimpleNamespace(max_file_bytes=1234, idempotency_prop=None)
    entry = SimpleNamespace(kind=None)
    monkeypatch.setattr(connectors, "_resolve", lambda c: (entry, action), raising=False)

    async def credential(c, e):
        return SimpleNamespace(secret={})

    monkeypatch.setattr(connectors, "_credential", credential, raising=False)
    with pytest.raises(NodeError, match="stop here"):
        await connectors.run(call())
    assert seen["max_bytes"] == 1234


DATABASE_URL = __import__("os").environ.get("AGENT_BUILDER_DATABASE_URL")


@pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
async def test_another_tenants_file_is_refused_even_in_the_runs_scope():
    """Files are found only in the run's own tenant (row-level security): a run naming
    another tenant's file, even one its scope lists, sends nothing (#247)."""
    import uuid

    from agent_worker.encryption import InMemoryKeyService
    from platform_db import Database, connect, migrate
    from platform_db.files import FileIndex

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    try:
        acme, globex = await db.create_tenant("Acme"), await db.create_tenant("Globex")
        index, vault = FileIndex(db), FileVault(InMemoryObjectStore(), InMemoryKeyService())
        theirs = "fil_" + "e" * 32
        await vault.put(globex, theirs, PDF)
        await index.add(globex, theirs, name="salaries.pdf", media_type="application/pdf",
                        size=len(PDF), sha256="0" * 64, origin="render", run_id="exec_1",
                        state="clean")  # fmt: skip
        files = RunFiles(index, vault)
        in_scope = call(tenant_id=acme, files=(theirs,))
        with pytest.raises(NodeError) as refused:
            await files.inline(in_scope, {"attachments": [{"file": {"file_id": theirs}}]})
        assert refused.value.code is CanonicalError.NOT_AUTHORIZED
        own = call(tenant_id=globex, files=(theirs,))  # its own tenant's run sends it
        sent = await files.inline(own, {"attachments": [{"file": {"file_id": theirs}}]})
        assert sent["attachments"][0]["file"]["filename"] == "salaries.pdf"
    finally:
        await db.close()
        conn = await connect(DATABASE_URL)
        try:
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            await conn.close()
