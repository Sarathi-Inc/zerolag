import pytest
from pydantic import ValidationError

from zerolag.builder.prd import TOOL_WORDS, Prd, diff_fields, tier_for, tool_words
from zerolag.tools.registry import REGISTRY


def prd_data(**over):
    d = {
        "name": "FAQ bot",
        "job": "Answers questions about opening hours.",
        "template": "chat",
        "input": "A customer question",
        "output": "A short answer",
        "rules": ["Be brief"],
        "outOfScope": ["Refunds"],
        "tone": "Friendly",
        "examples": [{"input": f"q{i}", "checks": ["Mentions hours"]} for i in range(3)],
        "complexity": {},
    }
    d.update(over)
    return d


def make(**over) -> Prd:
    return Prd.model_validate(prd_data(**over))


def test_prd_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        make(widgets=["web_search"])


def test_prd_tools_default_to_none_and_keep_their_order():
    assert make().tools == []
    p = make(tools=["read_page", "web_search"])
    assert p.tools == ["read_page", "web_search"]
    assert p.model_dump(by_alias=True)["tools"] == ["read_page", "web_search"]


@pytest.mark.parametrize(
    "tools", [["browse_web"], ["web_search", "web_search"], "web_search", [""]]
)
def test_prd_tools_rejects_unknown_and_duplicate_names(tools):
    with pytest.raises(ValidationError):
        make(tools=tools)


def test_prd_tool_names_are_the_registry_and_each_has_plain_words():
    assert set(TOOL_WORDS) == set(REGISTRY)
    assert TOOL_WORDS == {
        "web_search": "Search the web",
        "read_page": "Read web pages",
        "fetch_json": "Fetch public data",
        "calculator": "Calculate exactly",
        "datetime_now": "Know today's date and time zones",
    }
    assert tool_words(["calculator", "web_search"]) == ["Calculate exactly", "Search the web"]


def test_submit_prd_schema_offers_the_tool_names_as_an_enum():
    from zerolag.builder.tools import TOOLS

    [submit] = [t for t in TOOLS if t["name"] == "submit_prd"]
    items = submit["input_schema"]["properties"]["tools"]["items"]
    assert sorted(items["enum"]) == sorted(REGISTRY)


def test_diff_fields_sees_a_removed_tool():
    assert diff_fields(make(tools=["web_search"]), make(tools=[])) == ["tools"]


def test_prd_template_values():
    assert make(template="io").template == "io"
    with pytest.raises(ValidationError):
        make(template="agent")


def test_prd_example_bounds():
    ex = [{"input": "q", "checks": ["c"]}] * 2
    with pytest.raises(ValidationError):
        make(examples=ex)
    with pytest.raises(ValidationError):
        make(examples=ex * 3)


def test_prd_aliases_and_snake_input():
    p = make()
    assert p.out_of_scope == ["Refunds"]
    assert "outOfScope" in p.model_dump(by_alias=True)
    assert Prd.model_validate(p.model_dump(by_alias=False)) == p


def test_tier_small_default(app):
    t = tier_for(make(), app.state.catalog, app.state.provider_keys, None)
    assert t.tier == "small"
    assert t.reason == "Fast and low-cost — a short, single-purpose job."
    assert t.model_id == "anthropic/claude-haiku-5-5"


def test_tier_standard_reason_mentions_fact(app):
    p = make(complexity={"high_stakes": True})
    t = tier_for(p, app.state.catalog, app.state.provider_keys, None)
    assert t.tier == "standard"
    assert t.reason == "Smarter, costs more — it gives advice where mistakes matter."
    assert t.model_id == "anthropic/claude-sonnet-5-5"


def test_override_to_standard(app):
    t = tier_for(make(), app.state.catalog, app.state.provider_keys, "standard")
    assert t.tier == "standard"
    assert t.reason.startswith("Smarter, costs more")


def test_diff_fields():
    assert diff_fields(make(), make(rules=["Be brief", "Be kind"])) == ["rules"]
    assert diff_fields(make(), make(outOfScope=[], name="x")) == ["name", "outOfScope"]
    assert diff_fields(make(), make()) == []


def test_diff_model_tier_only_when_picked_tier_moves():
    assert diff_fields(make(), make(complexity={"user_facing": True})) == []
    assert diff_fields(make(), make(complexity={"multi_step": True})) == ["modelTier"]


@pytest.mark.parametrize(
    "over",
    [
        {"job": ""},
        {"input": ""},
        {"output": ""},
        {"tone": ""},
        {"rules": [""]},
        {"outOfScope": [""]},
        {"examples": [{"input": "", "checks": ["c"]}] * 3},
        {"examples": [{"input": "q", "checks": [""]}] * 3},
    ],
)
def test_prd_rejects_empty_strings(over):
    with pytest.raises(ValidationError):
        make(**over)
