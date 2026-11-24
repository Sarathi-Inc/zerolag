"""`agent-worker serve`'s settings and its emitter (ADR 0012 §8, #143).

The worker it wires is exercised end to end on the local stack (docs/walkthrough.md).
"""

import json
import logging

import pytest

from agent_engine.executors import EmitCall
from agent_worker.serve import LogEmitter, missing_settings, selected_work, serve

BASE = {
    "AGENT_BUILDER_DATABASE_URL": "postgresql://x",
    "OPENBAO_ADDR": "http://bao",
    "MODEL_PROXY_URL": "http://proxy",
    "MODEL_PROXY_TOKEN": "t",
}


def test_every_missing_setting_is_reported_at_once():
    assert missing_settings({}) == [
        "AGENT_BUILDER_DATABASE_URL",
        "OPENBAO_ADDR",
        "MODEL_PROXY_URL",
        "MODEL_PROXY_TOKEN",
        "PIECE_RUNTIME_TOKEN (or SANDBOX_LAUNCHER_URL and LAUNCHER_TOKEN)",
    ]
    assert missing_settings({**BASE, "PIECE_RUNTIME_TOKEN": "p"}) == []
    assert missing_settings({**BASE, "PIECE_RUNTIME_URL": "none"}) == []  # said explicitly
    assert missing_settings({**BASE, "SANDBOX_LAUNCHER_URL": "http://l"}) == ["LAUNCHER_TOKEN"]
    assert (
        missing_settings({**BASE, "SANDBOX_LAUNCHER_URL": "http://l", "LAUNCHER_TOKEN": "x"}) == []
    )


async def test_serve_refuses_to_start_without_its_settings(monkeypatch):
    for name in [*BASE, "PIECE_RUNTIME_TOKEN", "SANDBOX_LAUNCHER_URL", "LAUNCHER_TOKEN"]:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit, match="set AGENT_BUILDER_DATABASE_URL, OPENBAO_ADDR"):
        await serve()  # before connecting to anything


def test_an_emit_is_logged_without_its_payload(caplog):
    call = EmitCall(
        execution_id="exec_1",
        node_id="send",
        instance="send",
        destination="webhook",
        payload={"reply": "the customer's card ends 4242"},
        idempotency_key="k",
        attempt=1,
        tenant_id="t-1",
    )
    with caplog.at_level(logging.INFO, logger="agent_worker.serve"):
        result = LogEmitter().run(call)
    assert result.output == {"delivered": True}
    [line] = [json.loads(r.message) for r in caplog.records]
    assert line["destination"] == "webhook" and line["execution_id"] == "exec_1"
    assert "4242" not in caplog.text


def test_worker_queues_choose_the_work():
    """#230: a cluster runs runs, connections, ingestion and maintenance apart."""
    assert selected_work(None) == ["runs", "connections", "ingestion", "maintenance"]
    assert selected_work("  ") == ["runs", "connections", "ingestion", "maintenance"]
    assert selected_work("maintenance, connections") == ["connections", "maintenance"]
    assert selected_work("runs") == ["runs"]
    for bad in ("agent-runs", "runs,nope", ","):
        with pytest.raises(ValueError, match="WORKER_QUEUES"):
            selected_work(bad)
