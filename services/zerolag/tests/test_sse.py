import json

from zerolag.proxy.sse import Usage, UsageAccumulator


def _ev(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


STREAM = b"".join(
    [
        _ev(
            "message_start",
            {
                "type": "message_start",
                "message": {"usage": {"input_tokens": 25, "output_tokens": 1}},
            },
        ),
        _ev("content_block_delta", {"type": "content_block_delta", "delta": {"text": "a"}}),
        _ev("content_block_delta", {"type": "content_block_delta", "delta": {"text": "b"}}),
        _ev("message_delta", {"type": "message_delta", "usage": {"output_tokens": 42}}),
        _ev("message_stop", {"type": "message_stop"}),
    ]
)


def test_sse_accumulates_across_chunk_boundaries():
    acc = UsageAccumulator()
    for i in range(0, len(STREAM), 7):
        acc.feed(STREAM[i : i + 7])
    assert acc.usage == Usage(input_tokens=25, output_tokens=42)
    assert acc.error is None


def test_sse_crlf_separators():
    acc = UsageAccumulator()
    acc.feed(STREAM.replace(b"\n", b"\r\n"))
    assert acc.usage == Usage(input_tokens=25, output_tokens=42)


def test_sse_ignores_non_json_data():
    acc = UsageAccumulator()
    acc.feed(b"event: ping\ndata: not json\n\n")
    acc.feed(STREAM)
    assert acc.usage == Usage(input_tokens=25, output_tokens=42)


def test_sse_message_delta_overrides_other_fields():
    acc = UsageAccumulator()
    acc.feed(
        _ev(
            "message_start",
            {"message": {"usage": {"input_tokens": 5, "cache_read_input_tokens": 1}}},
        )
    )
    acc.feed(_ev("message_delta", {"usage": {"input_tokens": 9, "output_tokens": 4}}))
    assert acc.usage == Usage(input_tokens=9, output_tokens=4, cache_read_tokens=1)


def test_sse_error_event():
    acc = UsageAccumulator()
    acc.feed(
        _ev(
            "error",
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        )
    )
    assert acc.error["error"]["type"] == "overloaded_error"


def test_sse_null_fields_never_erase_counts():
    acc = UsageAccumulator()
    acc.feed(
        _ev(
            "message_start",
            {"message": {"usage": {"input_tokens": 25, "cache_read_input_tokens": 7}}},
        )
    )
    acc.feed(
        _ev(
            "message_delta",
            {
                "usage": {
                    "input_tokens": None,
                    "cache_read_input_tokens": None,
                    "output_tokens": 42,
                }
            },
        )
    )
    assert acc.usage == Usage(input_tokens=25, cache_read_tokens=7, output_tokens=42)


def test_sse_close_processes_final_event_without_blank_line():
    acc = UsageAccumulator()
    tail = _ev("message_delta", {"type": "message_delta", "usage": {"output_tokens": 9}})
    acc.feed(STREAM.split(b"event: message_delta")[0] + tail.rstrip(b"\n"))
    assert acc.usage.output_tokens == 1
    acc.close()
    assert acc.usage.output_tokens == 9
    acc.close()  # idempotent
    assert acc.usage.output_tokens == 9


def test_sse_unicode_line_separators_inside_data_do_not_split():
    data = {"type": "message_delta", "note": "a b\u0085c d", "usage": {"output_tokens": 7}}
    raw = f"event: message_delta\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()
    acc = UsageAccumulator()
    acc.feed(raw)
    assert acc.usage == Usage(output_tokens=7)
