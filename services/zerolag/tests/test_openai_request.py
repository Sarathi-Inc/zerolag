import json

import pytest

from zerolag.config import Settings
from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.routing import Route
from zerolag.proxy.openai_compat.request import (
    BadRequest,
    UnsupportedFeature,
    to_openai_request,
)


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return Catalog.load(Settings(_env_file=None).models_config)


@pytest.fixture(scope="module")
def openai_model(catalog):
    return catalog.get("openai/gpt-6-luna")


@pytest.fixture(scope="module")
def openai_route(catalog, openai_model):
    return Route(catalog.provider("openai"), openai_model.api_model, "k")


@pytest.fixture(scope="module")
def groq_model(catalog):
    return catalog.get("groq/gpt-oss-20b")


@pytest.fixture(scope="module")
def groq_route(catalog, groq_model):
    return Route(catalog.provider("groq"), groq_model.api_model, "k")


def convert(body, model, route, **kw):
    base = {"max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]}
    return to_openai_request({**base, **body}, model, route, **kw)


def test_basic_model_and_message(openai_model, openai_route):
    out = convert({}, openai_model, openai_route)
    assert out["model"] == "gpt-6-luna"
    assert out["messages"] == [{"role": "user", "content": "hi"}]


def test_system_string_and_blocks(openai_model, openai_route):
    out = convert({"system": "be brief"}, openai_model, openai_route)
    assert out["messages"][0] == {"role": "system", "content": "be brief"}
    blocks = [
        {"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "b"},
    ]
    out = convert({"system": blocks}, openai_model, openai_route)
    assert out["messages"][0] == {"role": "system", "content": "a\nb"}
    assert out["messages"][1]["role"] == "user"


def test_text_and_image_parts(openai_model, openai_route):
    content = [
        {"type": "text", "text": "look"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAA"}},
        {"type": "image", "source": {"type": "url", "url": "https://x/y.png"}},
    ]
    out = convert({"messages": [{"role": "user", "content": content}]}, openai_model, openai_route)
    assert out["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
                {"type": "image_url", "image_url": {"url": "https://x/y.png"}},
            ],
        }
    ]


def test_text_blocks_without_images_are_a_string(openai_model, openai_route):
    content = [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
    out = convert({"messages": [{"role": "user", "content": content}]}, openai_model, openai_route)
    assert out["messages"] == [{"role": "user", "content": "a\nb"}]


def test_assistant_tool_use_to_tool_calls(openai_model, openai_route):
    msgs = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "ok"},
                {"type": "text", "text": "sure"},
                {"type": "tool_use", "id": "t1", "name": "f", "input": {"a": 1}},
                {"type": "tool_use", "id": "t2", "name": "g", "input": {}},
            ],
        },
    ]
    out = convert({"messages": msgs}, openai_model, openai_route)
    assert out["messages"][1] == {
        "role": "assistant",
        "content": "ok\nsure",
        "tool_calls": [
            {
                "id": "t1",
                "type": "function",
                "function": {"name": "f", "arguments": json.dumps({"a": 1})},
            },
            {"id": "t2", "type": "function", "function": {"name": "g", "arguments": "{}"}},
        ],
    }


def test_assistant_tool_use_only_has_null_content(openai_model, openai_route):
    msgs = [
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t", "name": "f", "input": {}}],
        }
    ]
    out = convert({"messages": msgs}, openai_model, openai_route)
    assert out["messages"][0]["content"] is None


def test_tool_results_then_text(openai_model, openai_route):
    content = [
        {"type": "tool_result", "tool_use_id": "A", "content": "ra"},
        {"type": "tool_result", "tool_use_id": "B", "content": "rb"},
        {"type": "text", "text": "go on"},
    ]
    out = convert({"messages": [{"role": "user", "content": content}]}, openai_model, openai_route)
    assert out["messages"] == [
        {"role": "tool", "tool_call_id": "A", "content": "ra"},
        {"role": "tool", "tool_call_id": "B", "content": "rb"},
        {"role": "user", "content": "go on"},
    ]


def test_text_before_tool_result_keeps_order(openai_model, openai_route):
    content = [
        {"type": "text", "text": "first"},
        {"type": "tool_result", "tool_use_id": "A", "content": "ra"},
    ]
    out = convert({"messages": [{"role": "user", "content": content}]}, openai_model, openai_route)
    assert [m["role"] for m in out["messages"]] == ["user", "tool"]


def test_tool_result_list_content_and_error(openai_model, openai_route):
    content = [
        {
            "type": "tool_result",
            "tool_use_id": "A",
            "content": [{"type": "text", "text": "l1"}, {"type": "text", "text": "l2"}],
        },
        {"type": "tool_result", "tool_use_id": "B", "content": "boom", "is_error": True},
        {"type": "tool_result", "tool_use_id": "C"},
    ]
    out = convert({"messages": [{"role": "user", "content": content}]}, openai_model, openai_route)
    assert [m["content"] for m in out["messages"]] == ["l1\nl2", "Error: boom", ""]


def test_tools_and_tool_choice(openai_model, openai_route):
    tools = [
        {"name": "f", "description": "d", "input_schema": {"type": "object", "properties": {}}},
        {"type": "custom", "name": "g", "input_schema": {"type": "object"}},
    ]
    out = convert({"tools": tools}, openai_model, openai_route)
    assert out["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "f",
                "description": "d",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {"type": "function", "function": {"name": "g", "parameters": {"type": "object"}}},
    ]
    assert "tool_choice" not in out
    cases = [
        ({"type": "auto"}, "auto"),
        ({"type": "any"}, "required"),
        ({"type": "tool", "name": "f"}, {"type": "function", "function": {"name": "f"}}),
        ({"type": "none"}, "none"),
    ]
    for choice, expected in cases:
        out = convert({"tools": tools, "tool_choice": choice}, openai_model, openai_route)
        assert out["tool_choice"] == expected
    out = convert(
        {"tools": tools, "tool_choice": {"type": "auto", "disable_parallel_tool_use": True}},
        openai_model,
        openai_route,
    )
    assert out["parallel_tool_calls"] is False


def test_max_tokens_field_by_provider(openai_model, openai_route, groq_model, groq_route):
    out = convert({"max_tokens": 50}, openai_model, openai_route)
    assert out["max_completion_tokens"] == 50 and "max_tokens" not in out
    out = convert({"max_tokens": 50}, groq_model, groq_route)
    assert out["max_tokens"] == 50 and "max_completion_tokens" not in out


def test_sampling_and_stop(openai_model, openai_route):
    out = convert(
        {"stop_sequences": ["X"], "temperature": 0.2, "top_p": 0.9}, openai_model, openai_route
    )
    assert out["stop"] == ["X"] and out["temperature"] == 0.2 and out["top_p"] == 0.9


def test_reasoning_off_for_openai_with_tools(openai_model, openai_route, groq_model, groq_route):
    tools = [{"name": "f", "input_schema": {"type": "object"}}]
    assert convert({"tools": tools}, openai_model, openai_route)["reasoning_effort"] == "none"
    # R14: hidden reasoning would spend max_completion_tokens and leave the reply empty
    assert convert({}, openai_model, openai_route)["reasoning_effort"] == "none"
    off = convert({"tools": tools}, openai_model, openai_route, reasoning_off=False)
    assert "reasoning_effort" not in off
    forced = convert({}, openai_model, openai_route, reasoning_off=True)
    assert forced["reasoning_effort"] == "none"
    assert "reasoning_effort" not in convert({"tools": tools}, groq_model, groq_route)


def test_stream_options(openai_model, openai_route):
    out = convert({"stream": True}, openai_model, openai_route)
    assert out["stream"] is True and out["stream_options"] == {"include_usage": True}
    out = convert({"stream": True}, openai_model, openai_route, include_usage=False)
    assert out["stream"] is True and "stream_options" not in out
    out = convert({}, openai_model, openai_route)
    assert "stream" not in out and "stream_options" not in out


def test_cache_control_and_metadata_dropped(openai_model, openai_route):
    msgs = [
        {
            "role": "user",
            "content": [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}],
        }
    ]
    out = convert({"messages": msgs, "metadata": {"user_id": "u"}}, openai_model, openai_route)
    assert "metadata" not in out
    assert "cache_control" not in json.dumps(out)


_TEXT = [{"type": "text", "text": "x"}]


@pytest.mark.parametrize(
    ("body", "feature"),
    [
        ({"thinking": {"type": "enabled", "budget_tokens": 1024}}, "thinking"),
        ({"tools": [{"type": "web_search_20260209", "name": "web_search"}]}, "server tools"),
        (
            {"tools": [{"type": "code_execution_20260521", "name": "code_execution"}]},
            "server tools",
        ),
        ({"tools": [{"type": "bash_20250124", "name": "bash"}]}, "server tools"),
        (
            {"messages": [{"role": "user", "content": [{"type": "document", "source": {}}]}]},
            "document",
        ),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "x", "citations": [{"a": 1}]}],
                    }
                ]
            },
            "citations",
        ),
        ({"container": "c1"}, "container"),
        ({"mcp_servers": [{"type": "url", "url": "https://m", "name": "m"}]}, "mcp_servers"),
        (
            {
                "messages": [
                    {
                        "role": "assistant",
                        "content": [{"type": "thinking", "thinking": "hm", "signature": "s"}],
                    }
                ]
            },
            "thinking blocks",
        ),
        (
            {
                "messages": [
                    {"role": "assistant", "content": [{"type": "redacted_thinking", "data": "d"}]}
                ]
            },
            "thinking blocks",
        ),
        ({"output_config": {"format": {"type": "json_schema", "schema": {}}}}, "output_config"),
        ({"top_k": 5}, "top_k"),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "A",
                                "content": [
                                    {
                                        "type": "image",
                                        "source": {"type": "url", "url": "https://x/i.png"},
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
            "images in tool results",
        ),
    ],
)
def test_unsupported_features(body, feature, openai_model, openai_route):
    with pytest.raises(UnsupportedFeature) as exc:
        convert(body, openai_model, openai_route)
    assert exc.value.feature == feature


def test_thinking_disabled_is_not_refused(openai_model, openai_route):
    out = convert({"thinking": {"type": "disabled"}}, openai_model, openai_route)
    assert "thinking" not in out


def test_image_on_non_vision_model(catalog, openai_model, openai_route):
    from dataclasses import replace

    model = replace(openai_model, supports_vision=False)
    content = [{"type": "image", "source": {"type": "url", "url": "https://x/y.png"}}]
    with pytest.raises(BadRequest) as exc:
        convert({"messages": [{"role": "user", "content": content}]}, model, openai_route)
    assert exc.value.message == f"images are not supported for model '{model.id}'"


def test_max_tokens_over_limit(openai_model, openai_route):
    n = openai_model.max_output
    with pytest.raises(BadRequest) as exc:
        convert({"max_tokens": n + 1}, openai_model, openai_route)
    assert exc.value.message == f"max_tokens exceeds this model's limit of {n}"
    assert convert({"max_tokens": n}, openai_model, openai_route)


def test_unknown_block_type_is_bad_request(openai_model, openai_route):
    msgs = [{"role": "user", "content": [{"type": "mystery"}]}]
    with pytest.raises(BadRequest):
        convert({"messages": msgs}, openai_model, openai_route)


@pytest.mark.parametrize(
    "key", ["context_management", "service_tier", "inference_geo", "speed", "made_up"]
)
def test_unknown_top_level_key_refused(key, openai_model, openai_route):
    with pytest.raises(UnsupportedFeature) as exc:
        convert({key: "x"}, openai_model, openai_route)
    assert exc.value.feature == key


def test_top_level_cache_control_dropped(openai_model, openai_route):
    out = convert({"cache_control": {"type": "ephemeral"}}, openai_model, openai_route)
    assert "cache_control" not in out


@pytest.mark.parametrize("key", ["defer_loading", "input_examples", "made_up"])
def test_unknown_tool_key_refused(key, openai_model, openai_route):
    tool = {"name": "f", "input_schema": {"type": "object"}, key: True}
    with pytest.raises(UnsupportedFeature) as exc:
        convert({"tools": [tool]}, openai_model, openai_route)
    assert exc.value.feature == key


def test_tool_cache_control_dropped(openai_model, openai_route):
    tool = {"name": "f", "input_schema": {"type": "object"}, "cache_control": {"type": "ephemeral"}}
    out = convert({"tools": [tool]}, openai_model, openai_route)
    assert "cache_control" not in json.dumps(out)


def test_strict_tools(openai_model, openai_route, groq_model, groq_route):
    def tool(**kw):
        return {"name": "f", "input_schema": {"type": "object"}, **kw}

    out = convert({"tools": [tool(strict=True)]}, openai_model, openai_route)
    assert out["tools"][0]["function"]["strict"] is True
    for kw in ({"strict": False}, {}):
        out = convert({"tools": [tool(**kw)]}, openai_model, openai_route)
        assert "strict" not in out["tools"][0]["function"]
        convert({"tools": [tool(**kw)]}, groq_model, groq_route)
    with pytest.raises(UnsupportedFeature) as exc:
        convert({"tools": [tool(strict=True)]}, groq_model, groq_route)
    assert exc.value.feature == "strict tools"


def test_document_in_tool_result_refused(openai_model, openai_route):
    content = [
        {
            "type": "tool_result",
            "tool_use_id": "A",
            "content": [{"type": "document", "source": {}}],
        }
    ]
    with pytest.raises(UnsupportedFeature) as exc:
        convert({"messages": [{"role": "user", "content": content}]}, openai_model, openai_route)
    assert exc.value.feature == "document"


@pytest.mark.parametrize("choice", [{"type": "any"}, {"type": "tool", "name": "f"}])
def test_tool_choice_requires_tools(choice, openai_model, openai_route):
    with pytest.raises(BadRequest) as exc:
        convert({"tool_choice": choice}, openai_model, openai_route)
    assert exc.value.message == "tool_choice requires tools"


@pytest.mark.parametrize("choice", [{"type": "auto"}, {"type": "none"}])
def test_tool_choice_auto_none_without_tools_dropped(choice, openai_model, openai_route):
    out = convert({"tool_choice": choice}, openai_model, openai_route)
    assert "tool_choice" not in out


def test_reasoning_off_by_default_for_openai_only(
    openai_model, openai_route, groq_model, groq_route
):
    assert convert({}, openai_model, openai_route)["reasoning_effort"] == "none"
    assert "reasoning_effort" not in convert({}, groq_model, groq_route)
    assert "reasoning_effort" not in convert({}, openai_model, openai_route, reasoning_off=False)
