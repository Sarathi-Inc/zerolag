import pytest

from agent_spec import InvalidReferenceError, parse_reference
from agent_spec.refs import Index, Key, Name, Root


@pytest.mark.parametrize(
    ("text", "root", "segments"),
    [
        ("input", Root.INPUT, ()),
        ("input.amount", Root.INPUT, (Name("amount"),)),
        ('input.headers["x-request-id"]', Root.INPUT, (Name("headers"), Key("x-request-id"))),
        ("input.items[0].sku", Root.INPUT, (Name("items"), Index(0), Name("sku"))),
        (
            "nodes.lookup.output.email",
            Root.NODES,
            (Name("lookup"), Name("output"), Name("email")),
        ),
        ("nodes.lookup.error", Root.NODES, (Name("lookup"), Name("error"))),
        ("nodes.lookup.error.code", Root.NODES, (Name("lookup"), Name("error"), Name("code"))),
        ("each.drafts.item.id", Root.EACH, (Name("drafts"), Name("item"), Name("id"))),
        ("each.drafts.index", Root.EACH, (Name("drafts"), Name("index"))),
        ("run.execution_id", Root.RUN, (Name("execution_id"),)),
    ],
)
def test_valid_references(text, root, segments):
    ref = parse_reference(text)
    assert ref.root is root
    assert ref.segments == segments


def test_node_id_property():
    assert parse_reference("nodes.lookup.output").node_id == "lookup"
    assert parse_reference("each.drafts.item").node_id == "drafts"
    assert parse_reference("input.x").node_id is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Input.amount",  # uppercase
        "secrets.api_key",  # unknown root
        "tenant.id",  # identity is never referenceable
        "input.",  # dangling dot
        "input.items[i]",  # computed index
        "input.items[-1]",  # negative index
        "input.items[01]",  # leading zero
        "input.items[*]",  # wildcard
        "input['single']",  # single quotes
        "input.a b",  # whitespace
        "nodes",  # missing node ID
        "nodes.lookup",  # missing output/error
        "nodes.lookup.result",  # unknown node field
        "nodes.in.output",  # CEL reserved word as node ID
        "nodes.lookup.error.stack",  # not a canonical error field
        "nodes.lookup.error.code.x",  # too deep
        "each.drafts",  # missing item/index
        "each.drafts.index.x",  # index has no sub-fields
        "run.started_at",  # not exposed (ADR 0004)
        "run.execution_id.x",
        "run",
    ],
)
def test_invalid_references(text):
    with pytest.raises(InvalidReferenceError):
        parse_reference(text)
