import pytest
from pydantic import ValidationError

from zerolag.builder.prd import (
    TOOL_WORDS,
    Prd,
    TaskLimits,
    TaskPlan,
    diff_fields,
    task_words,
    tier_for,
    tool_words,
)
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
        "knowledge_search": "Search its documents",
        "apps_list": "See the apps connected",
        "app_actions": "See what an app can do",
        "app_run": "Use connected apps",
        "app_propose": "Propose app actions for approval",
        "approval_status": "Check an approval",
        "browser_task": "Do a job in a web browser",
        "browser_status": "Check a browser job",
    }
    assert tool_words(["calculator", "web_search"]) == ["Calculate exactly", "Search the web"]


def test_submit_prd_schema_offers_the_tool_names_as_an_enum():
    from zerolag.builder.tools import TOOLS

    [submit] = [t for t in TOOLS if t["name"] == "submit_prd"]
    items = submit["input_schema"]["properties"]["tools"]["items"]
    app_tools = {"apps_list", "app_actions", "app_run", "app_propose", "approval_status"}
    browser_tools = {"browser_task", "browser_status"}
    assert sorted(items["enum"]) == sorted(set(REGISTRY) - app_tools - browser_tools)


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


def task_plan(**over):
    return {"shape": "research", "limits": {}, **over}


def task_prd(**over):
    over.setdefault("task", task_plan())
    return make(template="task", tools=["web_search"], **over)


def test_task_plan_defaults():
    plan = task_prd().task
    assert plan == TaskPlan(shape="research")
    assert plan.limits == TaskLimits(time_minutes=30, tool_calls=150, cost_usd=2.0)
    assert (plan.concurrency, plan.item_concurrency, plan.summary) == (3, 4, False)
    assert plan.model_dump(by_alias=True) == {
        "shape": "research",
        "limits": {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0},
        "concurrency": 3,
        "itemConcurrency": 4,
        "summary": False,
    }


def test_prd_without_task_still_validates():
    assert make().task is None
    assert make(template="task", tools=["web_search"], task={"shape": "batch"}).task.limits


@pytest.mark.parametrize(
    "plan",
    [
        {"limits": {"timeMinutes": 0}},
        {"limits": {"timeMinutes": 241}},
        {"limits": {"toolCalls": 0}},
        {"limits": {"toolCalls": 1001}},
        {"limits": {"costUsd": 0.0}},
        {"limits": {"costUsd": 20.01}},
        {"concurrency": 0},
        {"concurrency": 11},
        {"itemConcurrency": 0},
        {"itemConcurrency": 9},
        {"shape": "other"},
    ],
)
def test_task_plan_bounds(plan):
    with pytest.raises(ValidationError):
        task_prd(task=task_plan(**plan))


@pytest.mark.parametrize(
    "plan",
    [
        {"limits": {"timeMinutes": 240, "toolCalls": 1000, "costUsd": 20.0}},
        {"limits": {"timeMinutes": 1, "toolCalls": 1, "costUsd": 0.01}},
        {"concurrency": 10, "itemConcurrency": 8},
        {"concurrency": 1, "itemConcurrency": 1},
    ],
)
def test_task_plan_accepts_the_edges(plan):
    task_prd(task=task_plan(**plan))


def test_a_task_template_needs_task_settings():
    with pytest.raises(ValidationError, match="A long-running agent needs its task settings."):
        make(template="task", tools=["web_search"])


@pytest.mark.parametrize("template", ["chat", "io"])
def test_only_a_task_template_has_task_settings(template):
    with pytest.raises(ValidationError, match="Only a long-running agent has task settings."):
        make(template=template, task=task_plan())


def test_a_research_task_needs_a_tool():
    with pytest.raises(ValidationError, match="A research task needs at least one tool."):
        make(template="task", task=task_plan())
    make(template="task", task=task_plan(shape="batch"))


def test_task_words_for_research():
    plan = TaskPlan(shape="research")
    assert task_words(plan) == [
        "Works on long tasks: research, writes a report",
        "Stops after 30 minutes, 150 searches/reads or $2.00, whichever comes first",
        "Tells you when it's done (webhook)",
    ]


def test_task_words_for_batch():
    plan = TaskPlan(shape="batch", item_concurrency=4)
    assert task_words(plan)[0] == "Works through a list, one item at a time (up to 4 at once)"


def test_diff_fields_notices_a_limits_change():
    old = task_prd()
    new = task_prd(task=task_plan(limits={"costUsd": 5}))
    assert diff_fields(old, new) == ["task"]
    assert diff_fields(old, task_prd()) == []


def test_submit_prd_schema_offers_the_task_plan():
    from zerolag.builder.tools import TOOLS

    [submit] = [t for t in TOOLS if t["name"] == "submit_prd"]
    props = submit["input_schema"]["properties"]
    assert "task" in props
    assert "task" in props["template"]["enum"]
    assert str(props["task"]).count("itemConcurrency") == 1


def test_task_words_for_a_batch_with_a_summary():
    plan = TaskPlan(shape="batch", summary=True)
    assert task_words(plan)[-1] == "Ends with one short summary of all the items"
    assert "summary" not in " ".join(task_words(TaskPlan(shape="batch")))


def test_only_a_batch_task_can_end_with_a_summary():
    with pytest.raises(ValidationError, match="Only a batch task can end with a summary."):
        task_prd(task=task_plan(summary=True))
    make(template="task", task=task_plan(shape="batch", summary=True))
