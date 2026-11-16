"""Replay recorded histories against the current workflow code (#58, acceptance #18).

A failure here means a change would make in-flight runs take different steps
than they already took. Either keep the old behaviour behind
`workflow.patched(...)`, or, if the change is safe, see `record_histories.py`.
"""

from pathlib import Path

import pytest
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

from agent_worker import AgentRunWorkflow

HISTORIES = sorted((Path(__file__).parent / "histories").glob("*.json"))


def test_histories_are_recorded():
    assert len(HISTORIES) >= 20
    # Runs recorded before concurrent scopes (#59) and schema 0.2.0 must still replay.
    assert any(p.stem.endswith("_v1") for p in HISTORIES)


@pytest.mark.parametrize("path", HISTORIES, ids=lambda p: p.stem)
async def test_replay(path):
    history = WorkflowHistory.from_json(path.stem, path.read_text(encoding="utf-8"))
    await Replayer(workflows=[AgentRunWorkflow]).replay_workflow(history)
