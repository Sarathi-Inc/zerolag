"""A whole run on a real model, through the model proxy (ADR 0011, #125).

examples/support-triage.yaml runs on Temporal. Its model step goes through
`ProxyModels` to the model proxy, then to a real, self-hosted, open-weights model.
Its connector is the example fake. Needs AGENT_BUILDER_MODEL_URL: an OpenAI-compatible
base URL, such as Ollama's http://127.0.0.1:11435/v1 from deploy/compose, serving
AGENT_BUILDER_MODEL_ID (default qwen2.5:0.5b).
"""

import os
import threading
from http.server import ThreadingHTTPServer

import pytest
from worker_support import running, spec_of

from agent_engine import FakeConnectors, RunStatus
from agent_model_proxy import ModelCatalog
from agent_model_proxy.service import Secrets, make_handler
from agent_worker.models import ProxyModels

MODEL_URL = os.environ.get("AGENT_BUILDER_MODEL_URL")
MODEL_ID = os.environ.get("AGENT_BUILDER_MODEL_ID", "qwen2.5:0.5b")
pytestmark = pytest.mark.skipif(not MODEL_URL, reason="set AGENT_BUILDER_MODEL_URL")
TOKEN = "model-proxy-test-token-0123456789"


@pytest.fixture
def proxy():
    catalog = ModelCatalog.parse(
        {
            "providers": {"example_provider": {"type": "openai_compatible", "base_url": MODEL_URL}},
            "models": [
                {
                    "provider": "example_provider",
                    "model_id": "example-small-2026-01-01",  # what the spec pins
                    "served_model": MODEL_ID,
                    "context_window": 8192,
                    "max_output_tokens": 512,
                }
            ],
        }
    )
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), make_handler(catalog, Secrets(None, None), TOKEN)
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


async def test_support_triage_classifies_with_a_real_model(env, proxy):
    connectors = FakeConnectors({"file_ticket": {"ticket_id": "T-1"}})
    models = ProxyModels(proxy, TOKEN)
    async with running(
        env, spec_of("support-triage"), models=models, connectors=connectors
    ) as engine:
        engine.settle_timeout = 300  # a small model on a CPU can take tens of seconds
        run = await engine.start(
            {
                "message": "I was charged twice for my subscription this month. Please refund one.",
                "customer_email": "ana@example.com",
            }
        )
    assert run.status is RunStatus.SUCCEEDED, run.error
    # The model's answer passed the classify node's output schema (enforced twice),
    # and the run's output follows from it.
    assert isinstance(run.output["category"], str) and run.output["category"]
    classified = run.journal["classify"]
    assert classified["status"] == "succeeded"
    assert classified.get("tokens", 0) > 0  # real usage, from the server
