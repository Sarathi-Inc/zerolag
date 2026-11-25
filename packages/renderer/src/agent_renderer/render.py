"""A reviewed template and a run's data, as a PDF (ADR 0019 §6, #246).

- **The template** comes from the agent's published version, never from the run's
  data. It's filled with Jinja2 in its sandbox, with autoescaping: data can't add
  markup, and the template can't reach Python.
- **No network:** WeasyPrint fetches through `NoNetwork`, which serves `data:` URLs
  (images and fonts embedded in the template) and refuses everything else: no
  `http(s)`, no `file:`. A refused resource is left out, and listed in `refused`.
  The renderer also runs on a network that reaches nothing; this is the second wall.
- **Bounded:** the template and data in size, the PDF in pages and bytes, and each
  render in time (`render_bounded`, in a child process that is killed at the limit).
"""

from __future__ import annotations

import multiprocessing
from dataclasses import dataclass, field
from typing import Any

MAX_TEMPLATE_BYTES = 200_000
MAX_DATA_BYTES = 1_000_000
MAX_PAGES = 50
MAX_PDF_BYTES = 10 * 1024 * 1024
TIMEOUT_SECONDS = 30.0


class RenderRefused(Exception):
    """The template, its data or the PDF is outside what the renderer takes."""


class RenderTimedOut(Exception):
    pass


@dataclass
class Rendered:
    pdf: bytes
    pages: int
    refused: list[str] = field(default_factory=list)  # resources it wouldn't fetch


def fill(template: str, data: dict[str, Any]) -> str:
    """The template filled with the data: sandboxed, autoescaped, strict about names."""
    from jinja2 import StrictUndefined, TemplateError
    from jinja2.sandbox import SandboxedEnvironment

    if len(template.encode()) > MAX_TEMPLATE_BYTES:
        raise RenderRefused(f"the template is over {MAX_TEMPLATE_BYTES} bytes")
    env = SandboxedEnvironment(autoescape=True, undefined=StrictUndefined)
    try:
        return env.from_string(template).render(**data)
    except (TemplateError, OverflowError, TypeError, ValueError) as exc:  # the sandbox's too
        raise RenderRefused(f"the template doesn't fill: {exc}") from None


def _no_network():  # type: ignore[no-untyped-def]
    from weasyprint.urls import URLFetcher

    class NoNetwork(URLFetcher):
        """Only `data:` URLs: what's embedded in the template itself."""

        def __init__(self) -> None:
            super().__init__(allowed_protocols={"data"}, allow_redirects=False, timeout=1)
            self.refused: list[str] = []

        def fetch(self, url, headers=None):  # type: ignore[no-untyped-def]
            if not url.lower().startswith("data:"):
                self.refused.append(url[:200])
                raise ValueError(f"the renderer fetches nothing: {url[:200]}")
            return super().fetch(url, headers)

    return NoNetwork()


def render(
    template: str,
    data: dict[str, Any],
    *,
    max_pages: int = MAX_PAGES,
    max_bytes: int = MAX_PDF_BYTES,
) -> Rendered:
    import json

    if len(json.dumps(data, default=str).encode()) > MAX_DATA_BYTES:
        raise RenderRefused(f"the data is over {MAX_DATA_BYTES} bytes")
    html = fill(template, data)
    from weasyprint import HTML

    fetcher = _no_network()
    document = HTML(string=html, base_url=None, url_fetcher=fetcher).render()
    if len(document.pages) > max_pages:
        raise RenderRefused(f"it would be {len(document.pages)} pages: at most {max_pages}")
    pdf = document.write_pdf()
    if len(pdf) > max_bytes:
        raise RenderRefused(f"the PDF would be {len(pdf)} bytes: at most {max_bytes}")
    return Rendered(pdf, len(document.pages), fetcher.refused)


def _child(conn, template, data, max_pages, max_bytes):  # type: ignore[no-untyped-def]
    try:
        conn.send(("ok", render(template, data, max_pages=max_pages, max_bytes=max_bytes)))
    except RenderRefused as exc:
        conn.send(("refused", str(exc)))
    except Exception as exc:
        conn.send(("error", f"{type(exc).__name__}: {exc}"[:500]))
    finally:
        conn.close()


def render_bounded(
    template: str,
    data: dict[str, Any],
    *,
    max_pages: int = MAX_PAGES,
    max_bytes: int = MAX_PDF_BYTES,
    timeout: float = TIMEOUT_SECONDS,
) -> Rendered:
    """`render`, in a child process killed after `timeout` seconds: a template that
    loops, or a layout that never ends, can't hold the renderer."""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, template, data, max_pages, max_bytes))
    proc.start()
    child.close()
    try:
        if not parent.poll(timeout):
            raise RenderTimedOut(f"the render took over {timeout:g} seconds")
        kind, value = parent.recv()
    except EOFError:
        raise RuntimeError("the render process died") from None
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join(5)
        parent.close()
    if kind == "refused":
        raise RenderRefused(value)
    if kind == "error":
        raise RuntimeError(value)
    return value
