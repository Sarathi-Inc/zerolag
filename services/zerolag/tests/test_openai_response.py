import json

import pytest

from zerolag.proxy.metering import Usage
from zerolag.proxy.openai_compat.response import (
    STOP_REASON,
    error_from_openai,
    from_openai_response,
    usage_from_openai,
)


def _reply(message, finish="stop", usage=None):
    data = {
        "id": "chatcmpl-1",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
    }
    if usage is not None:
        data["usage"] = usage
    return data


def _tool_call(args, id="call_1"):
    call = {"type": "function", "function": {"name": "get_weather", "arguments": args}}
    if id is not None:
        call["id"] = id
    return call


def test_text_reply():
    usage = {"prompt_tokens": 10, "completion_tokens": 3}
    msg, u = from_openai_response(
        _reply({"role": "assistant", "content": "hi"}, usage=usage), "openai/gpt-6-luna"
    )
    assert msg["id"].startswith("msg_")
    assert msg["type"] == "message"
    assert msg["role"] == "assistant"
    assert msg["model"] == "openai/gpt-6-luna"
    assert msg["content"] == [{"type": "text", "text": "hi"}]
    assert msg["stop_reason"] == "end_turn"
    assert msg["stop_sequence"] is None
    assert msg["usage"] == {
        "input_tokens": 10,
        "output_tokens": 3,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    assert u == Usage(input_tokens=10, output_tokens=3)


def test_no_usage_gives_zeros():
    msg, u = from_openai_response(_reply({"content": "x"}), "m")
    assert u is None
    assert msg["usage"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }


@pytest.mark.parametrize("content", [None, ""])
def test_tool_only_reply_has_no_empty_text_block(content):
    msg, _ = from_openai_response(
        _reply(
            {"content": content, "tool_calls": [_tool_call('{"city": "Paris"}')]},
            finish="tool_calls",
        ),
        "m",
    )
    assert msg["content"] == [
        {"type": "tool_use", "id": "call_1", "name": "get_weather", "input": {"city": "Paris"}}
    ]
    assert msg["stop_reason"] == "tool_use"


def test_text_then_tool_blocks_in_order():
    msg, _ = from_openai_response(
        _reply(
            {
                "content": "ok",
                "tool_calls": [_tool_call("{}", "a"), _tool_call("{}", "b")],
            }
        ),
        "m",
    )
    assert [b["type"] for b in msg["content"]] == ["text", "tool_use", "tool_use"]
    assert [b.get("id") for b in msg["content"][1:]] == ["a", "b"]


def test_tool_calls_force_tool_use_stop():
    msg, _ = from_openai_response(
        _reply({"content": None, "tool_calls": [_tool_call("{}")]}, finish="stop"), "m"
    )
    assert msg["stop_reason"] == "tool_use"


@pytest.mark.parametrize("args", ["not json", "", None, "[1]", '"s"', "{"])
def test_unparseable_arguments_become_empty_input(args):
    msg, _ = from_openai_response(_reply({"content": None, "tool_calls": [_tool_call(args)]}), "m")
    assert msg["content"][0]["input"] == {}


def test_missing_tool_call_id_is_generated():
    msg, _ = from_openai_response(
        _reply({"content": None, "tool_calls": [_tool_call("{}", id=None)]}), "m"
    )
    assert msg["content"][0]["id"].startswith("toolu_")


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("tool_calls", "tool_use"),
        ("function_call", "tool_use"),
        ("content_filter", "end_turn"),
        ("weird", "end_turn"),
        (None, "end_turn"),
    ],
)
def test_stop_reason_mapping(finish, expected):
    msg, _ = from_openai_response(_reply({"content": "x"}, finish=finish), "m")
    assert msg["stop_reason"] == expected


def test_stop_reason_table():
    assert STOP_REASON["length"] == "max_tokens"


@pytest.mark.parametrize("data", [{}, {"choices": []}, {"choices": None}])
def test_missing_choices_gives_empty_content(data):
    msg, _ = from_openai_response(data, "m")
    assert msg["content"] == []
    assert msg["stop_reason"] == "end_turn"


@pytest.mark.parametrize("data", [None, [], "x", 3])
def test_non_dict_raises(data):
    with pytest.raises(ValueError):
        from_openai_response(data, "m")


def test_usage_cached_inclusive():
    u = usage_from_openai(
        {
            "prompt_tokens": 100,
            "completion_tokens": 7,
            "prompt_tokens_details": {"cached_tokens": 40},
        }
    )
    assert u == Usage(input_tokens=60, output_tokens=7, cache_read_tokens=40)


def test_usage_deepseek_cache_hit():
    u = usage_from_openai(
        {"prompt_tokens": 100, "completion_tokens": 7, "prompt_cache_hit_tokens": 30}
    )
    assert u == Usage(input_tokens=70, output_tokens=7, cache_read_tokens=30)


def test_usage_none_and_empty():
    assert usage_from_openai(None) is None
    assert usage_from_openai({}) is None


def test_usage_cached_exceeding_prompt_clamps():
    u = usage_from_openai(
        {"prompt_tokens": 5, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 9}}
    )
    assert u.input_tokens == 0


def test_usage_cached_clamped_to_prompt():
    u = usage_from_openai(
        {"prompt_tokens": 5, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 9}}
    )
    assert u == Usage(input_tokens=0, output_tokens=1, cache_read_tokens=5)


@pytest.mark.parametrize(
    "u",
    [
        {"total_tokens": 10},
        {"prompt_tokens": None, "completion_tokens": None},
        {"prompt_tokens": "10", "completion_tokens": 2.0},
        {"prompt_tokens": True, "completion_tokens": False},
        {"prompt_tokens_details": {"cached_tokens": 4}},
        {"prompt_tokens": -1},
        {"prompt_tokens": -1, "completion_tokens": -1},
    ],
)
def test_usage_without_counts_is_unknown(u):
    assert usage_from_openai(u) is None


@pytest.mark.parametrize(
    ("u", "expected"),
    [
        ({"prompt_tokens": 10}, Usage(input_tokens=10)),
        ({"completion_tokens": 3}, Usage(output_tokens=3)),
        ({"prompt_tokens": 0, "completion_tokens": 0}, Usage()),
    ],
)
def test_usage_with_one_count_is_known(u, expected):
    assert usage_from_openai(u) == expected


def test_dict_arguments_used_as_is():
    msg, _ = from_openai_response(
        _reply({"content": None, "tool_calls": [_tool_call({"city": "Paris"})]}), "m"
    )
    assert msg["content"][0]["input"] == {"city": "Paris"}


_UNREADABLE = "The model provider returned an error"
_CREDS = "The model provider rejected Zerolag's credentials"


def _body(msg="boom"):
    return json.dumps({"error": {"message": msg, "type": "x", "code": "y"}}).encode()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, (400, "invalid_request_error", "boom")),
        (401, (502, "api_error", _CREDS)),
        (403, (502, "api_error", _CREDS)),
        (404, (404, "not_found_error", "boom")),
        (429, (429, "rate_limit_error", "boom")),
        (500, (500, "api_error", "boom")),
        (529, (529, "api_error", "boom")),
    ],
)
def test_error_mapping(status, expected):
    assert error_from_openai(status, _body()) == expected


@pytest.mark.parametrize(
    "body",
    [
        b"<html>bad gateway</html>",
        b"",
        b"[]",
        b'{"error": "plain"}',
        b'{"error": {"message": 5}}',
        b"\xff\xfe",
    ],
)
def test_error_unreadable_body(body):
    assert error_from_openai(502, body) == (502, "api_error", _UNREADABLE)
    assert error_from_openai(400, body)[2] == _UNREADABLE


def test_other_4xx_is_invalid_request():
    assert error_from_openai(422, _body()) == (422, "invalid_request_error", "boom")
