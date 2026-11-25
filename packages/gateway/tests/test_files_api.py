"""Files from the API (ADR 0019, #244): uploads checked by their bytes, stored encrypted,
scanned before use; seen only by their owner (and owners and admins); downloaded as
attachments; and in a run's input, only the caller's own clean files of the right type."""

import copy

import pytest

from .test_runs import TRIAGE, as_role, example, published, stack, temporal

__all__ = ["temporal"]

PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


class Client:
    """Temporal, as far as uploads go: the scans they start."""

    def __init__(self):
        self.started = []

    async def start_workflow(self, workflow, arg, *, id, task_queue):
        self.started.append((workflow, arg.file_id, id, task_queue))


@pytest.fixture
def files(gateway):
    from agent_gateway.files import Files
    from agent_worker.files import FileVault
    from agent_worker.payloads import InMemoryObjectStore
    from platform_db.files import FileIndex

    store, client = InMemoryObjectStore(), Client()
    service = Files(FileIndex(gateway["db"]), FileVault(store), client, gateway["app"].state.runs,
                    max_bytes=4096)  # fmt: skip
    gateway["app"].state.files = service
    return {"service": service, "store": store, "client": client, "index": FileIndex(gateway["db"])}


async def upload(gateway, data=PDF, media_type="application/pdf", name="invoice.pdf", **who):
    headers = as_role(gateway, *(who.pop("roles", ("member",))), **who) | {
        "Content-Type": media_type}  # fmt: skip
    return await gateway["client"].post(f"/v1/files?filename={name}", content=data,
                                        headers=headers)  # fmt: skip


async def test_an_upload_is_stored_scanned_and_downloaded_as_an_attachment(gateway, files):
    made = await upload(gateway)
    assert made.status_code == 201, made.text
    view = made.json()
    assert view["state"] == "scanning" and view["media_type"] == "application/pdf"
    assert view["size"] == len(PDF) and view["name"] == "invoice.pdf"
    [(workflow, scanned, _, queue)] = files["client"].started
    assert (workflow, scanned, queue) == ("FileScan", view["file_id"], "knowledge-ingestion")
    path = f"/v1/files/{view['file_id']}"
    alice = as_role(gateway, "member")
    waiting = await gateway["client"].get(f"{path}/content", headers=alice)
    assert waiting.status_code == 409 and waiting.json()["error"]["retryable"]
    await files["index"].scanned(gateway["acme"], view["file_id"], True, None)
    got = await gateway["client"].get(f"{path}/content", headers=alice)
    assert got.status_code == 200 and got.content == PDF
    assert got.headers["content-disposition"] == "attachment; filename*=UTF-8''invoice.pdf"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in got.headers["content-security-policy"]


async def test_only_its_owner_and_admins_see_an_upload(gateway, files):
    file_id = (await upload(gateway)).json()["file_id"]
    path = f"/v1/files/{file_id}"
    bob = as_role(gateway, "member", sub="bob")
    for touched in (gateway["client"].get(path, headers=bob),
                    gateway["client"].get(f"{path}/content", headers=bob),
                    gateway["client"].delete(path, headers=bob)):  # fmt: skip
        assert (await touched).status_code == 404
    assert (await gateway["client"].get("/v1/files", headers=bob)).json()["files"] == []
    admin = as_role(gateway, "admin", "member", sub="ada")
    assert (await gateway["client"].get(path, headers=admin)).status_code == 200
    globex = as_role(gateway, "admin", "member", organization="globex")
    assert (await gateway["client"].get(path, headers=globex)).status_code == 404
    deleted = await gateway["client"].delete(path, headers=as_role(gateway, "member"))
    assert deleted.status_code == 204
    assert (
        await gateway["client"].get(path, headers=as_role(gateway, "member"))
    ).status_code == 404
    assert not [k for k in files["store"].objects if file_id in k]  # its bytes went too


@pytest.mark.parametrize(
    ("data", "media_type", "status"),
    [
        (b"MZ\x90\x00 not a pdf", "application/pdf", 415),  # what it says it is? no
        (b"#!/bin/sh\nrm -rf /\n", "application/x-sh", 415),  # not a type it takes
        (b"%PDF-" + b"x" * 5000, "application/pdf", 413),  # over its size
    ],
)
async def test_what_an_upload_refuses(gateway, files, data, media_type, status):
    answer = await upload(gateway, data, media_type)
    assert answer.status_code == status, answer.text
    assert files["store"].objects == {} and files["client"].started == []


def with_invoice(spec):
    spec = copy.deepcopy(spec)
    spec["version"] = "1.1.0"
    spec["contract"]["input"]["properties"]["invoice"] = {
        "type": "object", "format": "file", "x-media-types": ["application/pdf"]}  # fmt: skip
    return spec


async def test_a_runs_files_are_the_callers_own_clean_ones(gateway, files, temporal):
    from agent_worker.workflow import AgentRunWorkflow

    await published(gateway, "support-triage", spec=with_invoice(example("support-triage")))
    mine = (await upload(gateway)).json()["file_id"]
    theirs = (await upload(gateway, sub="bob")).json()["file_id"]
    text = (await upload(gateway, b"plain words\n", "text/plain", "notes.txt")).json()["file_id"]
    waiting = (await upload(gateway)).json()["file_id"]  # still being scanned
    for ident in (mine, theirs, text):
        await files["index"].scanned(gateway["acme"], ident, True, None)
    async with stack(gateway, temporal):
        gateway["app"].state.runs.files = files["index"]

        async def start(invoice):
            return await gateway["client"].post(
                "/v1/agents/support-triage/runs", headers=as_role(gateway, "member"),
                json={"input": {**TRIAGE, "invoice": invoice}, "version": "1.1.0"})  # fmt: skip

        refused = await start({"file_id": theirs})
        assert refused.status_code == 422 and "no file" in refused.text  # not hers to use
        refused = await start(waiting)
        assert refused.status_code == 422 and "is scanning" in refused.text  # not yet
        refused = await start(text)
        assert refused.status_code == 422 and "takes application/pdf" in refused.text
        run = await start(mine)  # her own, clean, a PDF: by its bare ID, too
        assert run.status_code in (200, 201), run.text
        record = await temporal.client.get_workflow_handle(run.json()["id"]).query(
            AgentRunWorkflow.get_record)  # fmt: skip
        assert record["context"]["files"] == [mine]  # the run's file scope
        ref = {"file_id": mine, "name": "invoice.pdf", "media_type": "application/pdf",
               "size": len(PDF)}  # fmt: skip
        assert record["input"]["invoice"] == ref  # its canonical reference
        row = await files["index"].get(gateway["acme"], mine)
        assert (row.expires_at - row.created_at).days >= 34  # kept as long as the run's files
