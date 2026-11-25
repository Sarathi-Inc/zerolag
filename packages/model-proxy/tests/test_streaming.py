"""The reply's text as the model writes its JSON (#251), however the pieces fall."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_model_proxy import run_call
from agent_model_proxy.service import Secrets
from agent_model_proxy.streaming import ReplyText

ANSWER = {"topic": "billing", "nested": {"reply": "not this one"},
          "reply": 'Hi "Sam" \\ ok\nCafé ☕ ✓', "after": "x"}  # fmt: skip


def pieces(text, size):
    return [text[i : i + size] for i in range(0, len(text), size)]


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 64])
def test_the_reply_comes_out_decoded_whatever_the_pieces(size):
    raw = json.dumps(ANSWER, ensure_ascii=True)  # \u escapes too
    reader = ReplyText()
    assert "".join(reader.feed(p) for p in pieces(raw, size)) == ANSWER["reply"]


def test_only_the_top_level_key_and_only_a_string():
    assert ReplyText().feed('{"a": {"reply": "no"}, "reply": "yes"}') == "yes"
    assert ReplyText().feed('{"reply": 3, "x": "no"}') == ""
    assert ReplyText().feed('{"say": "reply", "reply": "yes"}') == "yes"


def test_it_grows_as_the_model_writes():
    reader = ReplyText()
    assert reader.feed('{"reply": "Hel') == "Hel"
    assert reader.feed("lo \\") == "lo "
    assert reader.feed('u00e9!"}') == "é!"
    assert reader.feed(" trailing") == ""


# --- the proxy, streaming from an OpenAI-compatible server --------------------------------

REPLY_SCHEMA = {"type": "object", "required": ["reply"],
                "properties": {"reply": {"type": "string"}}}  # fmt: skip


def sse_server(*answers):
    """Each request gets the next answer: streamed pieces (a list), or an HTTP status."""
    answers, seen = list(answers), []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            answer = answers.pop(0)
            if isinstance(answer, int):
                self.send_response(answer)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in answer:
                event = {"id": "chatcmpl-s", "choices": [{"delta": {"content": piece}}]}
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            done = {"id": "chatcmpl-s", "choices": [{"delta": {}, "finish_reason": "stop"}]}
            usage = {"id": "chatcmpl-s", "choices": [],
                     "usage": {"prompt_tokens": 30, "completion_tokens": 9}}  # fmt: skip
            self.wfile.write(f"data: {json.dumps(done)}\n\ndata: {json.dumps(usage)}\n\n"
                             "data: [DONE]\n\n".encode())  # fmt: skip

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}/v1", seen


def two_providers(first, second):
    from agent_model_proxy import ModelCatalog

    def p(url):
        return {"type": "openai_compatible", "base_url": url, "timeout_seconds": 5}

    def m(name):
        return {"provider": name, "model_id": "pinned-2026-01-01", "served_model": "s",
                "context_window": 4096, "max_output_tokens": 512}  # fmt: skip

    return ModelCatalog.parse({"providers": {"p0": p(first), "p1": p(second)},
                               "models": [m("p0"), m("p1")]})  # fmt: skip


def chat_call():
    return {"provider": "p0", "model_id": "pinned-2026-01-01", "instructions": "Reply.",
            "input": {"message": "hi"}, "output_schema": REPLY_SCHEMA, "max_output_tokens": 64,
            "fallbacks": ["p1/pinned-2026-01-01"], "stream": True}  # fmt: skip


def test_the_proxy_streams_the_reply_and_still_validates_the_whole_answer():
    url, seen = sse_server(['{"re', 'ply": "Hel', "lo, Sam", '!"}'])
    events = []
    result = run_call(two_providers(url, url), Secrets(None, None), chat_call(), events.append)
    assert seen[0]["stream"] is True and seen[0]["stream_options"] == {"include_usage": True}
    assert [e["delta"] for e in events] == ["Hel", "lo, Sam", "!"]
    assert result["ok"] and result["output"] == {"reply": "Hello, Sam!"}
    assert result["usage"]["output_tokens"] == 9 and result["event_id"] == "chatcmpl-s"


def test_a_fallback_starts_the_reply_again():
    down, _ = sse_server(503)
    up, _ = sse_server(['{"reply": "From the fallback"}'])
    events = []
    result = run_call(two_providers(down, up), Secrets(None, None), chat_call(), events.append)
    assert events == [{"restart": True}, {"delta": "From the fallback"}]
    assert result["ok"] and [a["provider"] for a in result["attempts"]] == ["p0", "p1"]
