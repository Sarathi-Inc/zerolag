"""Shared fixtures for the agent templates' own tests.

Each test renders its template's skeleton into a temp dir with a fixture PRD, imports the
rendered `app` package under a unique module name, and drives it in-process. The model is
faked with an `httpx2.MockTransport` that answers in the Anthropic Messages format.
"""

import copy
import importlib
import importlib.util
import json
import shutil
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import jinja2
import pytest
import yaml

TEMPLATES = Path(__file__).parent
AGENT_KEY = "test-agent-key"

PRD: dict[str, Any] = {
    "name": "Refund helper",
    "job": "Answers refund questions for customers of a small online shop.",
    "template": "chat",
    "input": "A customer's message about a refund",
    "output": "A short, friendly reply",
    "rules": ["Ask for the order number before anything else", "Never promise a refund"],
    "outOfScope": ["Legal advice"],
    "tone": "Warm and brief",
    "examples": [
        {"input": "I want my money back", "checks": ["asks for the order number"]},
        {"input": "Order 123 never arrived", "checks": ["does not promise a refund"]},
        {"input": "Can I sue you?", "checks": ["declines legal advice"]},
    ],
    "complexity": {
        "multiStep": False,
        "longOrNuancedWriting": False,
        "strictStructuredOutput": False,
        "longInput": False,
        "highStakes": False,
        "userFacing": True,
    },
    "modelTier": {
        "tier": "small",
        "reason": "Fast and low-cost — a short, single-purpose job.",
        "modelId": "anthropic/claude-haiku-5-5",
    },
    "version": 2,
    "changed": [],
}

PROMPT = "You help customers of a small online shop with refund questions.\n"
CASES = """\
- example: 0
  input: I want my money back
  checks:
    - {kind: contains, value: order number}
"""


def render(template: str, prd: dict[str, Any], slots: dict[str, str], dest: Path) -> Path:
    """Render `templates/<template>/skeleton` into `dest`: `*.j2` files through Jinja
    (StrictUndefined, suffix dropped), everything else copied as is, then the slots."""
    manifest = yaml.safe_load((TEMPLATES / template / "template.yaml").read_text())
    skeleton = TEMPLATES / template / "skeleton"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(skeleton),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )
    context = {
        "prd": prd,
        "template": manifest,
        "output_format": prd.get("outputFormat", "text"),
        "output_schema": prd.get("outputSchema"),
    }
    for src in sorted(skeleton.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts:
            continue
        rel = src.relative_to(skeleton)
        if src.suffix == ".j2":
            out = dest / rel.with_suffix("")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(env.get_template(rel.as_posix()).render(context))
        else:
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, out)
    for path, content in slots.items():
        out = dest / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content)
    return dest


def import_main(package_dir: Path) -> Any:
    """Import `<package_dir>/app/main.py` under a unique module name, so renders never share
    cached modules."""
    name = f"agent_{uuid.uuid4().hex}"
    init = package_dir / "app" / "__init__.py"
    spec = importlib.util.spec_from_file_location(
        name, init, submodule_search_locations=[str(init.parent)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return importlib.import_module(f"{name}.main")


Reply = str | tuple[int, str]


@dataclass
class FakeModel:
    """Answers each Messages call with the next scripted reply: a text, or `(status, message)`
    for an upstream error. Records every request body."""

    replies: list[Reply] = field(default_factory=list)
    default: str = "Hello from the fake model."
    requests: list[dict[str, Any]] = field(default_factory=list)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.endswith("/v1/messages"), request.url
        body = json.loads(request.content)
        self.requests.append({"body": body, "headers": dict(request.headers)})
        reply = self.replies.pop(0) if self.replies else self.default
        if isinstance(reply, tuple):
            status, message = reply
            return httpx2.Response(
                status,
                headers={"x-should-retry": "false"},  # keep the SDK from retrying in tests
                json={"type": "error", "error": {"type": "api_error", "message": message}},
            )
        return httpx2.Response(
            200,
            json={
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": reply}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 11, "output_tokens": 7},
            },
        )


@dataclass
class Agent:
    app: Any
    client: httpx2.AsyncClient
    model: FakeModel
    package: Path
    auth: dict[str, str] = field(default_factory=lambda: {"Authorization": f"Bearer {AGENT_KEY}"})


@pytest.fixture
def template_name(request: pytest.FixtureRequest) -> str:
    """The template under test, from the test file's path: templates/<name>/tests/…"""
    return request.path.parent.parent.name


@pytest.fixture
def make_agent(tmp_path: Path, template_name: str) -> Callable[..., Any]:
    @asynccontextmanager
    async def _make(
        replies: list[Reply] | None = None, prd: dict[str, Any] | None = None
    ) -> AsyncIterator[Agent]:
        data = copy.deepcopy(PRD)
        data["template"] = template_name
        data.update(prd or {})
        package = render(
            template_name,
            data,
            {"prompt.md": PROMPT, "tests/cases.yaml": CASES},
            tmp_path / f"pkg_{uuid.uuid4().hex[:6]}",
        )
        main = import_main(package)
        fake = FakeModel(replies=list(replies or []))
        settings = main.Settings(
            model=data["modelTier"]["modelId"],
            model_api_key="test-model-key",
            model_base_url="http://gateway.test/gateway",
            agent_api_key=AGENT_KEY,
            database_url=f"sqlite+aiosqlite:///{package / 'runs.db'}",
        )
        model_http = httpx2.AsyncClient(transport=httpx2.MockTransport(fake.handler))
        app = main.create_app(settings, http_client=model_http)
        async with (
            model_http,
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://agent.test"
            ) as client,
        ):
            yield Agent(app=app, client=client, model=fake, package=package)

    return _make
