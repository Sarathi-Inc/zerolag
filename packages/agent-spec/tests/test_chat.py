"""Chat agents in the spec (ADR 0020 §1-2): a fixed contract, one reply node, and the
`conversation` root, only for them."""

import copy
from pathlib import Path

import pytest
import yaml

from agent_spec import parse_reference
from agent_spec.catalog import load_catalog
from agent_spec.refs import InvalidReferenceError, Root
from agent_spec.validation import validate_data

ROOT = Path(__file__).resolve().parents[3]
CATALOG = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
CHAT = yaml.safe_load((ROOT / "examples" / "support-chat.yaml").read_text())


def codes(data):
    report = validate_data(data, CATALOG)
    return {i.code for i in [*report.errors, *report.warnings]}


def node(spec, node_id):
    return next(n for n in spec["workflow"]["nodes"] if n["id"] == node_id)


def test_the_example_chat_agent_is_valid():
    assert codes(CHAT) == set()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda s: s["contract"]["input"]["properties"].pop("message"), "chat_contract"),
        (lambda s: s["contract"]["input"]["properties"]["message"].pop("maxLength"),
         "chat_contract"),
        (lambda s: s["contract"]["input"]["properties"]["message"].update(maxLength=9000),
         "chat_contract"),
        (lambda s: s["contract"]["output"]["required"].clear(), "chat_contract"),
        (lambda s: s["chat"].update(reply="route"), "chat_reply_node"),  # a condition
        (lambda s: node(s, "answer")["output_schema"]["required"].clear(), "chat_reply_node"),
        (lambda s: s.update(triggers={"nightly": {"schedule": {"cron": "0 9 * * *"},
                                                  "input": {"message": {"const": "hi"}}}}),
         "chat_triggers"),
    ],
)  # fmt: skip
def test_what_a_chat_agent_must_be(change, code):
    spec = copy.deepcopy(CHAT)
    change(spec)
    assert code in codes(spec)


def test_only_a_chat_agent_has_a_conversation():
    spec = copy.deepcopy(CHAT)
    del spec["chat"]
    errors = validate_data(spec, CATALOG).errors
    assert {(i.code, i.path) for i in errors} == {
        ("invalid_reference", "workflow.classify.input.earlier"),
        ("invalid_reference", "workflow.answer.input.earlier"),
    }
    assert all("only a chat agent" in i.message for i in errors)


def test_conversation_references():
    assert parse_reference("conversation.history").root is Root.CONVERSATION
    assert parse_reference("conversation.history[0].text").root is Root.CONVERSATION
    assert parse_reference("conversation.id").root is Root.CONVERSATION
    for bad in ("conversation", "conversation.owner", "conversation.id.x"):
        with pytest.raises(InvalidReferenceError):
            parse_reference(bad)
