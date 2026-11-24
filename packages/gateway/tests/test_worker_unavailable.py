"""No run worker answering (#230): REST answers 503 with Retry-After, retryable; A2A and
MCP give the same canonical error, never an internal failure."""

import pytest

from agent_engine.errors import WorkerUnavailable

from .test_registry import as_role


class NoWorker:
    """Runs whose workers are all stopped."""

    async def get(self, identity, execution_id):
        raise WorkerUnavailable(f"no worker answered for run {execution_id}; ask again shortly")


async def test_rest_says_unavailable_and_when_to_ask_again(gateway):
    gateway["app"].state.runs = NoWorker()
    answer = await gateway["client"].get("/v1/runs/exec_1", headers=as_role(gateway, "member"))
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "5"
    assert answer.json()["error"] == {
        "code": "unavailable",
        "message": "no worker answered for run exec_1; ask again shortly",
        "retryable": True,
    }


async def test_a2a_gives_the_canonical_retryable_error():
    from a2a.utils.errors import InternalError

    from agent_gateway import a2a_tasks

    with pytest.raises(InternalError) as raised:
        await a2a_tasks._view(NoWorker(), identity=None, agent_id="a", task_id="exec_1")
    assert raised.value.data["code"] == "unavailable"
    assert raised.value.data["retryable"] == "true"


async def test_mcp_task_reads_give_an_error_not_a_crash():
    from mcp.shared.exceptions import MCPError

    from agent_gateway import mcp_runs

    with pytest.raises(MCPError, match="ask again shortly"):
        await mcp_runs._task_run(NoWorker(), identity=None, task_id="exec_1")
