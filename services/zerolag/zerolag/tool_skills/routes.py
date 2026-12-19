"""`GET /skills` and `GET /skills/{name}/SKILL.md`: public (no session, no token), the same for
everyone, outside `/api`. Each file's placeholders are filled when served: `{{capabilities}}`
with the text `GET /api/capabilities` gives the builder (so a skill never claims more than
Zerolag can do), `{{api_base}}` with the API's address, `{{studio}}` with the Studio's, and
`{{zl_sh}}` and `{{zl_wait_sh}}` with the helper scripts the skills share (`files/zl.sh` and
`files/zl-wait.sh`), so each skill shows the same scripts."""

import re
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from zerolag.builder.capabilities import capabilities, capability_text

FILES = Path(__file__).parent / "files"
NAMES = (
    "zerolag-build",
    "zerolag-connect",
    "zerolag-operate",
    "zerolag-company-setup",
)  # in the index's order
NOT_FOUND = "That skill wasn't found."
HEADERS = {
    "content-security-policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}
SERVED = {**HEADERS, "cache-control": "public, max-age=300"}
MISSING = {**HEADERS, "cache-control": "no-store"}
_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_TITLE = re.compile(r"^# (.+)$", re.MULTILINE)

router = APIRouter(include_in_schema=False)


@cache
def _source(name: str) -> str:
    return (FILES / f"{name}.md").read_text(encoding="utf-8")


@cache
def script(name: str) -> str:
    """A helper script the skills share, as its file holds it."""
    return (FILES / name).read_text(encoding="utf-8")


def _meta(name: str) -> dict[str, Any]:
    text = _source(name)
    m = _FRONT.match(text)
    front = yaml.safe_load(m.group(1)) if m else {}
    title = _TITLE.search(text)
    return {
        "name": front["name"],
        "version": str(front["version"]),
        "title": title.group(1).strip() if title else front["name"],
        "summary": front["description"],
    }


def _base(request: Request) -> str:
    return request.app.state.settings.public_base_url.rstrip("/")


def render(request: Request, name: str) -> str:
    """The skill `name` as served: its placeholders filled from this server's settings and
    capabilities."""
    state = request.app.state
    caps = capability_text(capabilities(state.catalog, state.provider_keys))
    return (
        _source(name)
        .replace("{{zl_sh}}", script("zl.sh"))  # first: a script names {{api_base}}
        .replace("{{zl_wait_sh}}", script("zl-wait.sh"))
        .replace("{{capabilities}}", caps)
        .replace("{{api_base}}", _base(request))
        .replace("{{studio}}", state.settings.studio_base_url.rstrip("/"))
    )


def index(request: Request) -> list[dict[str, Any]]:
    """The skills index: each skill's name, version, title, summary and address."""
    base = _base(request)
    return [{**_meta(n), "url": f"{base}/skills/{n}/SKILL.md"} for n in NAMES]


@router.get("/skills")
async def list_tool_skills(request: Request) -> JSONResponse:
    return JSONResponse(index(request), headers=SERVED)


@router.get("/skills/{name}/SKILL.md")
async def get_tool_skill(request: Request, name: str) -> Response:
    if name not in NAMES:
        return JSONResponse({"detail": NOT_FOUND}, status_code=404, headers=MISSING)
    return Response(
        render(request, name), media_type="text/markdown; charset=utf-8", headers=SERVED
    )


@router.get("/skills/{rest:path}")
async def no_tool_skill(rest: str) -> JSONResponse:
    """Any other address under `/skills`: the same sentence as an unknown skill."""
    return JSONResponse({"detail": NOT_FOUND}, status_code=404, headers=MISSING)
