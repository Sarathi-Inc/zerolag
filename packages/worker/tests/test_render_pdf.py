"""PDFs from a run's data (ADR 0019 §6, #246): the spec's own template, by the renderer;
the PDF is a file of the run (its tenant's, encrypted), made once however often the
step is retried, and usable by the run's later steps."""

import threading

import pytest

from agent_engine import ConnectorCall, NodeError
from agent_spec import CanonicalError
from agent_worker.encryption import InMemoryKeyService
from agent_worker.files import FileVault, file_key
from agent_worker.payloads import InMemoryObjectStore
from agent_worker.platform_actions import PlatformActions
from agent_worker.renderer_client import RenderedPdf, RendererClient, RendererError
from agent_worker.run_files import MARK, RunFiles

from .test_run_files import Index

PDF = b"%PDF-1.7\n% rendered\n%%EOF\n"
TEMPLATE = "<h1>Invoice {{ number }}</h1>"


class Renderer:
    def __init__(self, fail=None, answer=PDF):
        self.fail, self.answer, self.calls = fail, answer, []

    async def render(self, template, data, *, max_pages):
        self.calls.append((template, data, max_pages))
        if self.fail:
            raise self.fail
        return RenderedPdf(self.answer, 2)


def call(key="k1", **input):
    return ConnectorCall(
        execution_id="exec_1", node_id="pdf", instance="pdf", connector="docs",
        action="files.render_pdf",
        input={"template": TEMPLATE, "data": {"number": "INV-246"},
               "filename": "invoice.pdf", **input},
        idempotency_key=key, side_effects=False, attempt=1, tenant_id="t1",
        principal_id="sam", platform={"agent_id": "a"},
    )  # fmt: skip


def world(renderer):
    store, index = InMemoryObjectStore(), Index()
    files = RunFiles(index, FileVault(store, InMemoryKeyService()))
    return PlatformActions(files=files, renderer=renderer), files, store, index


async def test_the_pdf_becomes_one_of_the_runs_files_encrypted():
    renderer = Renderer()
    platform, files, store, index = world(renderer)
    out = (await platform.run(call())).output
    ref = out["file"]
    assert (out["pages"], out["size"]) == (2, len(PDF))
    assert ref["name"] == "invoice.pdf" and ref["media_type"] == "application/pdf"
    row = index.rows[ref["file_id"]]
    assert row.run_id == "exec_1" and row.state == "clean"  # the run's, and usable now
    stored = store.objects[file_key("t1", ref["file_id"])]  # under its tenant
    assert stored.startswith(b"ABF1") and b"rendered" not in stored
    assert renderer.calls == [(TEMPLATE, {"number": "INV-246"}, 50)]
    # A later step of the same run may use it: as the piece's file value.
    later = await files.inline(call(), {"attachment": {"file_id": ref["file_id"]}})
    assert later["attachment"][MARK] is True


class UniqueViolationError(Exception):
    """As asyncpg names it: the row is there already."""


async def test_a_retried_step_finds_its_pdf_and_never_rewrites_it():
    platform, _, store, index = world(Renderer())
    writes = []
    put = store.put
    store.put = lambda key, data: (writes.append(key), put(key, data))[1]
    first = (await platform.run(call("k1"))).output["file"]
    again = (await platform.run(call("k1"))).output["file"]
    assert first == again and len(writes) == 1  # the stored bytes are the first render's
    # Two attempts at once: the one that loses the insert takes the winner's row.
    add = index.add

    async def taken(*args, **kw):
        await add(*args, **kw)
        raise UniqueViolationError("files_pkey")

    index.add = taken
    raced = (await platform.run(call("k3"))).output["file"]
    assert raced["file_id"] in index.rows


async def test_a_retried_step_makes_its_pdf_once():
    platform, _, _, index = world(Renderer())
    first = (await platform.run(call("k1"))).output["file"]
    again = (await platform.run(call("k1"))).output["file"]
    other = (await platform.run(call("k2"))).output["file"]
    assert first == again and other["file_id"] != first["file_id"]
    assert len(index.rows) == 2


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RendererError("invalid_input", "the template doesn't fill", retryable=False),
         CanonicalError.INVALID_INPUT),
        (RendererError("limit_reached", "the render took over 30 seconds", retryable=False),
         CanonicalError.LIMIT_REACHED),
        (RendererError("unavailable", "the renderer is busy", retryable=True),
         CanonicalError.CONNECTOR_ERROR),  # retried
    ],
)  # fmt: skip
async def test_the_renderers_failures_say_whether_to_retry(error, code):
    platform, _, _, index = world(Renderer(fail=error))
    with pytest.raises(NodeError) as failed:
        await platform.run(call())
    assert failed.value.code is code and index.rows == {}


async def test_what_it_refuses():
    platform, _, _, index = world(Renderer(answer=b"<html>not a pdf"))
    with pytest.raises(NodeError, match="didn't answer a PDF"):
        await platform.run(call())
    platform, _, _, _ = world(Renderer())
    with pytest.raises(NodeError, match=r"ending \.pdf"):
        await platform.run(call(filename="invoice.exe"))
    with pytest.raises(NodeError, match="isn't available"):
        await PlatformActions().run(call())
    assert index.rows == {}


def test_the_template_is_the_specs_own_never_the_runs_data():
    import copy

    from agent_spec.validation import validate_data

    spec = {
        "schema_version": "0.2.0", "id": "invoice-pdf", "version": "1.0.0",
        "metadata": {"name": "Invoice PDF", "description": "Renders an invoice.",
                     "tags": ["example"], "owner": "team-platform"},
        "contract": {
            "input": {"type": "object", "required": ["number"], "additionalProperties": False,
                      "properties": {"number": {"type": "string"}}},
            "output": {"type": "object", "required": ["invoice"],
                       "properties": {"invoice": {"type": "object", "format": "file"}}},
        },
        "connectors": {"docs": {"connector_id": "platform", "version": "1.0.0",
                                "actions": ["files.render_pdf"]}},
        "permissions": {"connector_actions": ["docs.files.render_pdf"]},
        "limits": {"max_duration_seconds": 60, "max_cost_credits": 1, "max_model_tokens": 1,
                   "max_connector_calls": 1, "max_parallel_nodes": 1,
                   "max_payload_bytes": 262144, "max_nesting_depth": 1,
                   "max_expression_length": 200, "max_expression_depth": 8},
        "workflow": {"nodes": [
            {"id": "start", "type": "start", "on_success": "pdf"},
            {"id": "pdf", "type": "connector", "connector": "docs", "action": "files.render_pdf",
             "input": {"template": {"const": TEMPLATE}, "data": {"ref": "input"},
                       "filename": {"const": "invoice.pdf"}},
             "output_schema": {"type": "object", "required": ["file"],
                               "properties": {"file": {"type": "object"}}},
             "on_success": "done"},
            {"id": "done", "type": "end", "output": {"invoice": {"ref": "nodes.pdf.output.file"}}},
        ]},
    }  # fmt: skip
    report = validate_data(spec)
    assert not report.errors and not report.warnings, [*report.errors, *report.warnings]
    bad = copy.deepcopy(spec)
    bad["contract"]["input"]["properties"]["html"] = {"type": "string"}
    bad["workflow"]["nodes"][1]["input"]["template"] = {"ref": "input.html"}
    assert "render_template_not_reviewed" in {i.code for i in validate_data(bad).errors}


try:
    import weasyprint  # noqa: F401

    HAVE_WEASYPRINT = True
except OSError:
    HAVE_WEASYPRINT = False


@pytest.mark.skipif(not HAVE_WEASYPRINT, reason="WeasyPrint can't load Pango")
async def test_through_the_real_renderer_service():
    from agent_renderer.server import serve

    server = serve("127.0.0.1", 0, "r" * 20)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = RendererClient(f"http://127.0.0.1:{server.server_port}", "r" * 20)
        platform, files, _, _ = world(client)
        out = (await platform.run(call())).output
        assert out["pages"] == 1 and out["size"] > 500
        _, data = await files.load(call(), out["file"], max_bytes=10**7)
        assert data.startswith(b"%PDF-")
        with pytest.raises(NodeError) as refused:  # a name the data lacks: not retried
            await platform.run(call("k2", template="{{ missing }}"))
        assert refused.value.code is CanonicalError.INVALID_INPUT
        wrong = RendererClient(f"http://127.0.0.1:{server.server_port}", "x" * 20)
        with pytest.raises(RendererError) as denied:
            await wrong.render(TEMPLATE, {"number": "1"}, max_pages=1)
        assert denied.value.code == "not_authenticated"
    finally:
        server.shutdown()
