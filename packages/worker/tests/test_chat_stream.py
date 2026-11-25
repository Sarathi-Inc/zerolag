"""A chat reply's text, from the proxy's stream to the conversation's channel (#251)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agent_engine import ModelCall
from agent_worker.chat_stream import MAX_PAYLOAD, pieces
from agent_worker.models import ProxyModels


class Heard:
    def __init__(self):
        self.events = []

    def send(self, channel, event):
        self.events.append((channel, event))


def proxy(lines):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for line in lines:
                self.wfile.write(json.dumps(line).encode() + b"\n")

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}", seen


def call(stream):
    return ModelCall(execution_id="exec_1", node_id="answer", instance="answer", model="m",
                     provider="local", model_id="q", instructions="Reply.",
                     input={"message": "hi"}, output_schema={"type": "object"},
                     max_output_tokens=50, attempt=1, stream=stream)  # fmt: skip


RESULT = {"ok": True, "output": {"reply": "Hi there"}, "model_id": "q",
          "usage": {"input_tokens": 5, "output_tokens": 3}}  # fmt: skip


def test_the_reply_is_relayed_on_its_channel_and_the_result_returned():
    url, seen = proxy([{"delta": "Hi "}, {"restart": True}, {"delta": "Hi there"},
                       {"result": RESULT}])  # fmt: skip
    heard = Heard()
    result = ProxyModels(url, "t", notifier=heard).run(call("chat_abc"))
    assert seen[0]["stream"] is True and result.output == {"reply": "Hi there"}
    assert heard.events == [
        ("chat_abc", {"run": "exec_1", "text": "Hi "}),
        ("chat_abc", {"run": "exec_1", "restart": True}),
        ("chat_abc", {"run": "exec_1", "text": "Hi there"}),
        ("chat_abc", {"run": "exec_1", "end": True}),
    ]


def test_a_call_that_doesnt_stream_isnt_streamed():
    url, _ = proxy([RESULT])  # the unstreamed answer: one JSON object

    class Plain(ProxyModels):
        def _post(self, body, read=None):
            assert "stream" not in body and read is None
            return RESULT

    heard = Heard()
    Plain(url, "t", notifier=heard).run(call(None))
    assert heard.events == []


def test_a_long_piece_is_split_to_fit_a_notification():
    long = {"run": "exec_1", "text": "é" * 20000}
    out = pieces(long)
    assert len(out) > 1 and all(len(p.encode()) <= MAX_PAYLOAD for p in out)
    assert "".join(json.loads(p)["text"] for p in out) == long["text"]
