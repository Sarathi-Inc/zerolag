import pytest

from zerolag.tools.registry import (
    REGISTRY,
    ToolContext,
    ToolDef,
    ToolInputError,
    ToolResult,
    register,
    validate_input,
)

NAMES = {
    "web_search",
    "read_page",
    "fetch_json",
    "calculator",
    "datetime_now",
    "knowledge_search",
    "apps_list",
    "app_actions",
    "app_run",
    "app_propose",
    "approval_status",
    "browser_task",
    "browser_status",
}


def test_registry_has_exactly_the_five_tools():
    assert set(REGISTRY) == NAMES
    for name, tool in REGISTRY.items():
        assert tool.name == name
        assert tool.description
        assert tool.input_schema["additionalProperties"] is False
        assert tool.timeout_s == 20


def test_every_built_in_tool_is_repeatable():
    """A step re-run after a crash may call a tool twice: fine for these read-only tools.
    A tool with `repeatable=False` gets the unknown-outcome guard instead (task agents and
    the Assistant's jobs): the service-only tools that may send or start a browser job."""
    acting = {"app_run", "app_propose", "browser_task"}
    assert {n for n, t in REGISTRY.items() if not t.repeatable} <= acting
    assert all(t.repeatable is True for n, t in REGISTRY.items() if n not in acting)
    assert ToolDef("x", "x", {}, REGISTRY["calculator"].run).repeatable is True


def test_schema_rejects_extra_keys():
    with pytest.raises(ToolInputError):
        validate_input(REGISTRY["calculator"], {"expression": "1+1", "extra": 1})


def test_schema_rejects_missing_and_wrong_types():
    with pytest.raises(ToolInputError) as e:
        validate_input(REGISTRY["calculator"], {})
    assert e.value.args[0].endswith(".")
    with pytest.raises(ToolInputError):
        validate_input(REGISTRY["calculator"], {"expression": "1" * 201})
    with pytest.raises(ToolInputError):
        validate_input(REGISTRY["web_search"], {"query": "", "num_results": 5})
    with pytest.raises(ToolInputError):
        validate_input(REGISTRY["web_search"], {"query": "x", "num_results": 11})


def test_validate_returns_data_with_defaults():
    assert validate_input(REGISTRY["web_search"], {"query": "x"}) == {
        "query": "x",
        "num_results": 5,
    }
    assert validate_input(
        REGISTRY["fetch_json"], {"url": "https://a.b/c", "query": {"a": 1, "b": True}}
    )


def test_register_replaces_by_name():
    old = REGISTRY["read_page"]

    async def run(data, ctx):
        return ToolResult(ok=True, result={})

    try:
        register(
            ToolDef(
                name="read_page",
                description=old.description,
                input_schema=old.input_schema,
                run=run,
            )
        )
        assert REGISTRY["read_page"].run is run
    finally:
        REGISTRY["read_page"] = old


async def test_calculator_and_clock_run_through_registry():
    r = await REGISTRY["calculator"].run({"expression": "2+3*4"}, ToolContext())
    assert r.ok and r.result == {"result": 14} and r.provider is None
    r = await REGISTRY["calculator"].run({"expression": "9**9**9"}, ToolContext())
    assert not r.ok and r.error == "That number is too large."
    r = await REGISTRY["datetime_now"].run({"timezone": "Nope/Zone"}, ToolContext())
    assert not r.ok and r.error


def test_error_messages_do_not_echo_long_values():
    with pytest.raises(ToolInputError) as e:
        validate_input(REGISTRY["calculator"], {"expression": "1" * 5000})
    assert len(e.value.args[0]) < 200 and "111" not in e.value.args[0]
    with pytest.raises(ToolInputError) as e:
        validate_input(REGISTRY["datetime_now"], {"timezone": 5, "x" * 5000: 1})
    assert len(e.value.args[0]) <= 210


def test_importing_the_package_registers_all_five_real_tools():
    import zerolag.tools  # noqa: F401
    from zerolag.tools import web

    assert set(REGISTRY) == NAMES
    assert REGISTRY["read_page"].run is web.read_page
    assert REGISTRY["fetch_json"].run is web.fetch_json
