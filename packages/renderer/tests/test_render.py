"""The renderer (ADR 0019 §6, #246): renders a reviewed template with a run's data,
reaches no network, and stays within its limits. Needs WeasyPrint's system libraries
(Pango); on macOS with Homebrew, run with DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib."""

import http.server
import json
import threading
import urllib.error
import urllib.request

import pytest

try:
    import weasyprint  # noqa: F401

    HAVE_WEASYPRINT = True
except OSError:  # Pango isn't on the library path
    HAVE_WEASYPRINT = False

from agent_renderer.render import RenderRefused, RenderTimedOut, fill, render, render_bounded

needs_weasyprint = pytest.mark.skipif(not HAVE_WEASYPRINT, reason="WeasyPrint can't load Pango")

INVOICE = """<html><head><style>body { font-family: sans-serif }</style></head><body>
<h1>Invoice {{ invoice.number }}</h1>
<p>For {{ customer }}</p>
<table>{% for line in invoice.lines %}<tr><td>{{ line.item }}</td><td>{{ line.amount }}</td></tr>
{% endfor %}</table></body></html>"""
LINES = [{"item": "Support", "amount": "40.00"}, {"item": "Setup", "amount": "2.00"}]
DATA = {"customer": "Acme Ltd", "invoice": {"number": "INV-246", "lines": LINES}}
PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
       "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")  # fmt: skip


def test_the_template_is_filled_with_the_data_escaped():
    html = fill(INVOICE, DATA | {"customer": "<script>alert(1)</script>"})
    assert "Invoice INV-246" in html and "<td>Support</td><td>40.00</td>" in html
    assert "<script>" not in html and "&lt;script&gt;" in html  # data can't add markup


@pytest.mark.parametrize(
    ("template", "why"),
    [
        ("{{ ''.__class__.__mro__[1].__subclasses__() }}", "doesn't fill"),  # Python, no
        ("{{ customer }} {{ missing }}", "doesn't fill"),  # a name the data lacks
        ("{% for x in range(10**7) %}{% endfor %}", "doesn't fill"),  # the sandbox's range cap
        ("x" * 200_001, "over 200000 bytes"),
    ],
)
def test_what_a_template_cant_do(template, why):
    with pytest.raises(RenderRefused, match=why):
        fill(template, {"customer": "Acme"})


@needs_weasyprint
def test_it_renders_a_pdf():
    done = render(INVOICE, DATA)
    assert done.pdf.startswith(b"%PDF-") and done.pages == 1 and done.refused == []


@needs_weasyprint
def test_it_reaches_no_network_and_no_files_only_embedded_data():
    hits = []

    class Spy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Spy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    template = f"""<html><head>
<link rel="stylesheet" href="{base}/style.css">
<style>@import url("{base}/import.css");
@font-face {{ font-family: X; src: url("{base}/font.woff") }}
body {{ background: url("{base}/bg.png") }}</style></head><body>
<img src="{base}/pixel.png"><img src="file:///etc/passwd"><img src="{PNG}">
<p>Hello {{{{ name }}}}</p></body></html>"""
    try:
        done = render(template, {"name": "Sam"})
    finally:
        server.shutdown()
    assert hits == []  # nothing reached the server
    assert done.pdf.startswith(b"%PDF-")
    assert any("file:///etc/passwd" in r for r in done.refused)
    assert {"/style.css", "/pixel.png"} <= {r.removeprefix(base) for r in done.refused}
    assert not any(r.startswith("data:") for r in done.refused)  # embedded: allowed


@needs_weasyprint
def test_pages_and_bytes_are_bounded():
    many = "<html><body>" + "<p style='page-break-after: always'>x</p>" * 60 + "</body></html>"
    with pytest.raises(RenderRefused, match=r"60 pages: at most 50"):
        render(many, {})
    with pytest.raises(RenderRefused, match="at most 100"):
        render(INVOICE, DATA, max_bytes=100)
    with pytest.raises(RenderRefused, match="the data is over"):
        render(INVOICE, {"blob": "x" * 1_000_001})


@needs_weasyprint
def test_a_render_is_stopped_at_its_time_limit():
    assert render_bounded(INVOICE, DATA).pages == 1  # in its own process
    with pytest.raises(RenderTimedOut):
        render_bounded(INVOICE, DATA, timeout=0.001)
    with pytest.raises(RenderRefused):  # refusals come back from the child as refusals
        render_bounded("{{ missing }}", {})


@needs_weasyprint
def test_the_service_needs_its_token_and_says_what_went_wrong():
    from agent_renderer.server import serve

    server = serve("127.0.0.1", 0, "t" * 20)
    busy = serve("127.0.0.1", 0, "t" * 20, concurrency=0)  # every slot taken
    for s in (server, busy):
        threading.Thread(target=s.serve_forever, daemon=True).start()

    def post(body, token="t" * 20, at=server):
        url = f"http://127.0.0.1:{at.server_port}/render"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {token}"})  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, json.loads(e.read())

    try:
        assert post({"template": INVOICE, "data": DATA}, token="wrong")[0] == 401
        status, headers, pdf = post({"template": INVOICE, "data": DATA})
        assert status == 200 and pdf.startswith(b"%PDF-") and headers["X-Pages"] == "1"
        status, _, error = post({"template": "{{ nope }}", "data": {}})
        assert status == 422 and not error["error"]["retryable"]
        assert post({"data": {}})[0] == 422
        status, _, error = post({"template": INVOICE, "data": DATA}, at=busy)
        assert status == 503 and error["error"]["retryable"]  # busy: try again
    finally:
        server.shutdown()
        busy.shutdown()
