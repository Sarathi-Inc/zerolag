"""The numbered sources of a final answer.

The model cites `[n]` in its text and lists the sources in `final_answer.sources`. A cited
URL is kept as a link only when a tool step of that task saw it (a search result, a page
read, a browser start page) in any job of its thread, so a reply re-citing an earlier job's
page keeps the link. Any other cited source shows as plain text, so a page that told the
model to cite a link can't put one in front of the person.
"""

from typing import Any
from urllib.parse import urlsplit

MAX_SOURCES = 12
TITLE_MAX = 200
URL_MAX = 2000


def normalise(url: str) -> str | None:
    """scheme://host/path, lower-cased scheme and host, no query or fragment, no trailing
    slash; None for anything that isn't an http(s) URL."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    return f"{parts.scheme.lower()}://{host.lower()}{port}{parts.path.rstrip('/')}"


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _inner(result: Any) -> dict:
    """A gateway tool's own result inside its body `{ok, result: {...}}`."""
    return _dict(_dict(result).get("result"))


def seen_urls(steps: list[tuple[str, dict]]) -> set[str]:
    """The URLs a job's tool steps saw, from `(tool name, step body)` pairs."""
    urls: list[Any] = []
    for name, body in steps:
        body = _dict(body)
        data = _dict(body.get("input"))
        result = _inner(body.get("result"))
        if name == "web_search":
            urls += [_dict(r).get("url") for r in result.get("results") or []]
        elif name == "read_page":
            urls += [data.get("url"), result.get("url"), result.get("final_url")]
        elif name == "browser_task":
            urls.append(data.get("start_url"))
    return {u for u in urls if isinstance(u, str) and u}


def validate(cited: Any, seen_urls: set[str]) -> list[dict]:
    """Number the cited sources from 1; a URL the job didn't see becomes None."""
    seen = {n for n in (normalise(u) for u in seen_urls) if n}
    out: list[dict] = []
    for item in cited if isinstance(cited, list) else []:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        title = " ".join(title.split())[:TITLE_MAX] if isinstance(title, str) else ""
        if not title:
            continue
        url = item.get("url")
        keep = (
            isinstance(url, str)
            and len(url) <= URL_MAX
            and normalise(url) is not None
            and normalise(url) in seen
        )
        out.append({"n": len(out) + 1, "title": title, "url": url if keep else None})
        if len(out) == MAX_SOURCES:
            break
    return out
