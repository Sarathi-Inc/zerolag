import json
from pathlib import Path

import anthropic
import httpx2
import pytest

from zerolag.proxy.metering import Usage
from zerolag.proxy.openai_compat.stream import StreamTranslator
from zerolag.proxy.sse import UsageAccumulator

FIXTURE = Path(__file__).parent / "fixtures" / "openai_stream_tool.sse"
MODEL = "openai/gpt-6-luna"


def _chunk(delta=None, finish=None, usage=None, choices=True):
    data = {"id": "chatcmpl-1", "object": "chat.completion.chunk", "usage": usage}
    data["choices"] = (
        [{"index": 0, "delta": delta or {}, "finish_reason": finish}] if choices else []
    )
    return b"data: " + json.dumps(data).encode() + b"\n\n"


def _tool(index, args=None, id=None, name=None):
    call: dict = {"index": index, "function": {}}
    if id is not None:
        call["id"] = id
        call["type"] = "function"
    if name is not None:
        call["function"]["name"] = name
    if args is not None:
        call["function"]["arguments"] = args
    return _chunk({"tool_calls": [call]})


DONE = b"data: [DONE]\n\n"


def _events(raw: bytes) -> list[tuple[str, dict]]:
    out = []
    for block in raw.decode().split("\n\n"):
        if not block:
            continue
        lines = block.split("\n")
        assert lines[0].startswith("event: ")
        assert lines[1].startswith("data: ")
        assert len(lines) == 2
        out.append((lines[0][7:], json.loads(lines[1][6:])))
    return out


def _run(*chunks: bytes) -> tuple[StreamTranslator, list[tuple[str, dict]]]:
    t = StreamTranslator(MODEL)
    raw = b"".join(t.feed(c) for c in chunks) + t.close()
    return t, _events(raw)


def _names(events):
    return [name for name, _ in events]


def test_text_stream_event_sequence():
    t, events = _run(
        _chunk({"role": "assistant", "content": ""}),
        _chunk({"content": "Hel"}),
        _chunk({"content": "lo"}),
        _chunk({"content": "!"}),
        _chunk(finish="stop"),
        _chunk(usage={"prompt_tokens": 9, "completion_tokens": 12}, choices=False),
        DONE,
    )
    assert _names(events) == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    start = events[0][1]["message"]
    assert start["id"].startswith("msg_")
    assert start["model"] == MODEL
    assert start["role"] == "assistant"
    assert start["content"] == []
    assert start["stop_reason"] is None
    assert start["usage"] == {"input_tokens": 0, "output_tokens": 0}
    assert events[1][1] == {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "text", "text": ""},
    }
    assert events[2][1] == {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": "Hel"},
    }
    assert events[5][1] == {"type": "content_block_stop", "index": 0}
    delta = events[6][1]
    assert delta["delta"] == {"stop_reason": "end_turn", "stop_sequence": None}
    assert delta["usage"] == {
        "input_tokens": 9,
        "output_tokens": 12,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    assert events[7][1] == {"type": "message_stop"}
    assert t.usage == Usage(input_tokens=9, output_tokens=12)
    assert t.saw_usage is True
    assert t.output_chars == 6


def _blocks(events):
    """Anthropic block index -> (start event, concatenated delta text / json)."""
    blocks: dict[int, list] = {}
    stopped: set[int] = set()
    for name, data in events:
        if name == "content_block_start":
            assert data["index"] not in blocks
            blocks[data["index"]] = [data["content_block"], ""]
        elif name == "content_block_delta":
            assert data["index"] not in stopped
            d = data["delta"]
            blocks[data["index"]][1] += d.get("partial_json", d.get("text", ""))
        elif name == "content_block_stop":
            stopped.add(data["index"])
    assert stopped == set(blocks)
    return blocks


def test_parallel_tool_calls_interleaved():
    t, events = _run(
        _tool(0, "", id="call_a", name="get_weather"),
        _tool(1, "", name="get_weather"),
        _tool(0, '{"city":'),
        _tool(1, '{"city":'),
        _tool(1, '"Rome"}'),
        _tool(0, '"Paris"}'),
        _chunk(finish="tool_calls"),
        DONE,
    )
    blocks = _blocks(events)
    assert sorted(blocks) == [0, 1]
    first, second = blocks[0], blocks[1]
    assert first[0] == {"type": "tool_use", "id": "call_a", "name": "get_weather", "input": {}}
    assert first[1] == '{"city":"Paris"}'
    assert second[0]["type"] == "tool_use"
    assert second[0]["id"].startswith("toolu_")
    assert second[0]["name"] == "get_weather"
    assert second[0]["input"] == {}
    assert second[1] == '{"city":"Rome"}'
    delta = next(d for n, d in events if n == "message_delta")
    assert delta["delta"]["stop_reason"] == "tool_use"
    assert t.output_chars == len('{"city":"Paris"}{"city":"Rome"}')


def test_tool_id_stable_and_blocks_never_overlap():
    _, events = _run(
        _chunk({"content": "Let me look."}),
        _tool(0, '{"a":1}', id="call_x", name="f"),
        _tool(1, "{", name="g"),
        _tool(1, "}"),
        _chunk(finish="stop"),
        DONE,
    )
    open_blocks = 0
    for name, _ in events:
        if name == "content_block_start":
            assert open_blocks == 0
            open_blocks += 1
        elif name == "content_block_stop":
            open_blocks -= 1
    blocks = _blocks(events)
    assert blocks[0] == [{"type": "text", "text": ""}, "Let me look."]
    assert blocks[1][0]["id"] == "call_x"
    assert blocks[2][0]["name"] == "g"
    assert blocks[2][1] == "{}"
    # tool calls force tool_use whatever finish_reason said
    delta = next(d for n, d in events if n == "message_delta")
    assert delta["delta"]["stop_reason"] == "tool_use"


def test_name_arriving_late_buffers_arguments():
    _, events = _run(
        _tool(0, '{"q":', id="call_1"),
        _tool(0, '"x"}', name="search"),
        DONE,
    )
    blocks = _blocks(events)
    assert blocks[0][0]["name"] == "search"
    assert blocks[0][1] == '{"q":"x"}'


def test_name_never_arriving_is_unknown_tool():
    _, events = _run(_tool(0, "{}", id="call_1"), DONE)
    blocks = _blocks(events)
    assert blocks[0][0]["name"] == "unknown_tool"
    assert blocks[0][1] == "{}"


def test_split_at_every_byte():
    raw = FIXTURE.read_bytes()
    whole = StreamTranslator(MODEL)
    expected = whole.feed(raw) + whole.close()
    split = StreamTranslator(MODEL)
    got = b"".join(split.feed(raw[i : i + 1]) for i in range(len(raw))) + split.close()

    def normalise(b: bytes) -> list:
        evs = _events(b)
        for _, data in evs:
            if data["type"] == "message_start":
                data["message"]["id"] = "msg_x"
        return evs

    assert normalise(got) == normalise(expected)
    assert split.usage == whole.usage
    assert split.output_chars == whole.output_chars


def test_crlf_separators():
    raw = FIXTURE.read_bytes().replace(b"\n", b"\r\n")
    t = StreamTranslator(MODEL)
    events = _events(t.feed(raw) + t.close())
    assert _names(events)[-2:] == ["message_delta", "message_stop"]
    assert t.usage == Usage(input_tokens=100, output_tokens=30, cache_read_tokens=20)


def test_garbage_line_ignored():
    _, events = _run(
        b"data: not json at all\n\n",
        b": a comment\n\n",
        b"event: ping\ndata: {\n\n",
        b"data: [1, 2]\n\n",
        _chunk({"content": "ok"}),
        b'data: {"choices": "weird"}\n\n',
        _chunk(finish="stop"),
        DONE,
    )
    blocks = _blocks(events)
    assert blocks[0][1] == "ok"
    assert _names(events)[0] == "message_start"
    assert _names(events).count("message_start") == 1


def test_close_without_done_finishes_once():
    t = StreamTranslator(MODEL)
    out = t.feed(_chunk({"content": "hi"}))
    first = t.close()
    assert t.close() == b""
    assert t.feed(_chunk({"content": "late"})) == b""
    events = _events(out + first)
    assert _names(events) == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]


def test_done_then_close_sends_nothing_more():
    t = StreamTranslator(MODEL)
    out = t.feed(_chunk({"content": "hi"}) + DONE)
    assert _names(_events(out))[-1] == "message_stop"
    assert t.close() == b""


def test_close_before_anything_still_valid():
    t = StreamTranslator(MODEL)
    events = _events(t.close())
    assert _names(events) == ["message_start", "message_delta", "message_stop"]
    assert events[1][1]["usage"] == {"output_tokens": 0}


def test_final_event_without_trailing_blank_line():
    t = StreamTranslator(MODEL)
    raw = t.feed(
        _chunk({"content": "hi"}) + b'data: {"choices":[],"usage":'
        b'{"prompt_tokens":1,"completion_tokens":2}}'
    )
    raw += t.close()
    assert t.usage == Usage(input_tokens=1, output_tokens=2)
    assert _names(_events(raw))[-1] == "message_stop"


def test_usage_after_finish_reason_is_included():
    _, events = _run(
        _chunk({"content": "x"}, finish="length"),
        _chunk(usage={"prompt_tokens": 3, "completion_tokens": 4}, choices=False),
        DONE,
    )
    delta = next(d for n, d in events if n == "message_delta")
    assert delta["delta"]["stop_reason"] == "max_tokens"
    assert delta["usage"]["output_tokens"] == 4


def test_no_usage_stream():
    t, events = _run(_chunk({"content": "héllo"}), _chunk(finish="stop"), DONE)
    assert t.saw_usage is False
    assert t.usage is None
    assert t.output_chars == len("héllo")
    delta = next(d for n, d in events if n == "message_delta")
    assert delta["usage"] == {"output_tokens": 0}


def test_usage_without_counts_is_not_seen():
    t, _ = _run(_chunk({"content": "a"}), _chunk(usage={"total_tokens": 5}, choices=False), DONE)
    assert t.saw_usage is False
    assert t.usage is None


def _translate_fixture() -> tuple[StreamTranslator, bytes]:
    t = StreamTranslator(MODEL)
    return t, t.feed(FIXTURE.read_bytes()) + t.close()


def test_sdk_reconstructs_tool_use():
    t, raw = _translate_fixture()
    acc = UsageAccumulator()
    acc.feed(raw)
    acc.close()
    assert acc.error is None
    assert acc.usage == Usage(input_tokens=100, output_tokens=30, cache_read_tokens=20)
    assert acc.usage == t.usage
    for name, data in _events(raw):
        assert data["type"] == name
    assert t.output_chars == len("Checking the weather — één moment.") + len(
        '{"city":"Paris","unit":"c"}'
    )


async def test_official_sdk_parses_translated_stream():
    _, raw = _translate_fixture()

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=raw)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        sdk = anthropic.AsyncAnthropic(
            base_url="http://test", api_key="x", http_client=http, max_retries=0
        )
        async with sdk.messages.stream(
            model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "hi"}]
        ) as stream:
            msg = await stream.get_final_message()
    assert msg.model == MODEL
    assert msg.stop_reason == "tool_use"
    assert msg.content[0].type == "text"
    assert msg.content[0].text == "Checking the weather — één moment."
    assert msg.content[1].type == "tool_use"
    assert msg.content[1].id == "call_abc123"
    assert msg.content[1].name == "get_weather"
    assert msg.content[1].input == {"city": "Paris", "unit": "c"}
    assert msg.usage.input_tokens == 100
    assert msg.usage.output_tokens == 30
    assert msg.usage.cache_read_input_tokens == 20


def test_unicode_line_separators_in_text_are_preserved():
    text = "a\u0085b c d"
    t = StreamTranslator(MODEL)
    raw_in = b"".join(
        [
            b"data: "
            + json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False).encode()
            + b"\n\n",
            _chunk({"content": "c d"}),
            DONE,
        ]
    )
    raw = t.feed(raw_in) + t.close()
    # emitted bytes are pure ASCII, so no downstream splitter can tear them
    raw.decode("ascii")
    blocks = _blocks(_events(raw))
    assert blocks[0][1] == text + "c d"
    assert t.output_chars == len(text) + 3


ERROR_CHUNK = b'data: {"error": {"message": "upstream exploded", "type": "server_error"}}\n\n'


def test_mid_stream_error_ends_with_error_event():
    t = StreamTranslator(MODEL)
    raw = t.feed(_chunk({"content": "par"}) + ERROR_CHUNK + _chunk({"content": "late"}) + DONE)
    assert t.close() == b""
    assert t.errored is True
    events = _events(raw)
    assert _names(events) == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "error",
    ]
    assert events[-1][1] == {
        "type": "error",
        "error": {"type": "api_error", "message": "The model provider returned an error"},
    }
    assert "upstream exploded" not in raw.decode()


def test_error_as_first_chunk():
    t = StreamTranslator(MODEL)
    raw = t.feed(ERROR_CHUNK)
    assert _names(_events(raw)) == ["message_start", "error"]
    assert t.errored is True
    assert t.close() == b""


def test_not_errored_on_normal_stream():
    t, _ = _run(_chunk({"content": "x"}), DONE)
    assert t.errored is False


async def test_official_sdk_raises_on_mid_stream_error():
    t = StreamTranslator(MODEL)
    raw = t.feed(_chunk({"content": "par"}) + ERROR_CHUNK) + t.close()

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=raw)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        sdk = anthropic.AsyncAnthropic(
            base_url="http://test", api_key="x", http_client=http, max_retries=0
        )
        with pytest.raises(anthropic.APIError):
            async with sdk.messages.stream(
                model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "hi"}]
            ) as stream:
                await stream.get_final_message()
