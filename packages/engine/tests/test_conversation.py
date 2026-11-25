"""A chat agent's run gets its conversation (ADR 0020 §2): as data, in its model steps'
input, a fixed snapshot of what came before."""

from pathlib import Path

import yaml

from agent_engine import Engine, FakeModels, InMemoryStore, RunStatus
from agent_spec import parse_spec

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "support-chat.yaml"
SPEC = parse_spec(yaml.safe_load(EXAMPLE.read_text()))
HISTORY = [
    {"role": "user", "text": "Hi, my order hasn't arrived.", "at": "2026-11-25T10:00:00Z"},
    {"role": "agent", "text": "Sorry! What's the order number?", "at": "2026-11-25T10:00:03Z"},
]


def models():
    def answer(call):
        return {"reply": f"Got it: {call.input['message']}"}

    return FakeModels({"classify": {"topic": "other"}, "answer": answer})


def test_the_history_reaches_the_model_as_data():
    fake = models()
    engine = Engine(SPEC, store=InMemoryStore(), models=fake)
    run = engine.start({"message": "It's 4411."},
                       conversation={"id": "cnv_1", "history": HISTORY})  # fmt: skip
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert run.output["reply"] == "Got it: It's 4411."
    answer = next(c for c in fake.calls if c.node_id == "answer")
    assert answer.input["earlier"] == HISTORY and answer.input["message"] == "It's 4411."
    assert "4411" not in answer.instructions and "order" not in answer.instructions  # data only


def test_a_first_message_has_an_empty_history_and_without_one_it_is_absent():
    fake = models()
    Engine(SPEC, store=InMemoryStore(), models=fake).start(
        {"message": "Hello"}, conversation={"id": "cnv_2", "history": []}
    )
    assert next(c for c in fake.calls if c.node_id == "answer").input["earlier"] == []
    fake = models()
    Engine(SPEC, store=InMemoryStore(), models=fake).start({"message": "Hello"})
    assert "earlier" not in next(c for c in fake.calls if c.node_id == "answer").input


def test_only_the_reply_node_of_a_conversations_run_streams():
    from agent_engine import stream_channel

    fake = models()
    Engine(SPEC, store=InMemoryStore(), models=fake).start(
        {"message": "Hi"}, conversation={"id": "cnv_1", "history": []}
    )
    streams = {c.node_id: c.stream for c in fake.calls}
    assert streams == {"classify": None, "answer": stream_channel(None, "cnv_1")}
    assert stream_channel("t1", "cnv_1") != stream_channel("t2", "cnv_1")  # per tenant
    assert len(stream_channel("t1", "cnv_1")) <= 63  # PostgreSQL's limit on a channel name
    fake = models()
    Engine(SPEC, store=InMemoryStore(), models=fake).start({"message": "Hi"})
    assert {c.stream for c in fake.calls} == {None}  # no conversation: nothing to stream to
