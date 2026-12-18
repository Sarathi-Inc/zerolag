"""Shared fixtures for the agent templates' own tests.

Each test renders its template's skeleton into a temp dir with a fixture PRD, imports the
rendered `app` package under a unique module name, and drives it in-process. The model is
faked with an `httpx2.MockTransport` that answers in the Anthropic Messages format; the
Zerolag tool gateway (for agents with tools) with another that answers like `/tools/{name}`.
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
# templates/_shared/<dir> -> where it goes in every package (as in Zerolag's renderer)
SHARED_DIRS = {"tools": "app/zltools", "searxng": "searxng"}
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

TASK_PRD: dict[str, Any] = {
    **PRD,
    "template": "task",
    "task": {
        "shape": "research",
        "output": "text",
        "limits": {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0},
        "concurrency": 3,
        "itemConcurrency": 4,
        "summary": False,
    },
}

PROMPT = "You help customers of a small online shop with refund questions.\n"
CASES = """\
- example: 0
  input: I want my money back
  checks:
    - {kind: contains, value: order number}
"""


def render(
    template: str,
    prd: dict[str, Any],
    slots: dict[str, str],
    dest: Path,
    tools: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
    skills: list[dict[str, Any]] | None = None,
) -> Path:
    """Render `templates/<template>/skeleton` into `dest`: `*.j2` files through Jinja
    (StrictUndefined, suffix dropped), everything else copied as is, then the slots.
    `extra` adds template variables (`build`, `model_prices`). `tools` (the agent's tool specs) is left out of the context when None, as Zerolag's
    renderer did before tools existed."""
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
        "memory": prd.get("memory"),
    }
    if tools is not None:
        context["tools"] = tools
    context["knowledge"] = any(t["name"] == "knowledge_search" for t in tools or [])
    if skills:  # {name, description, version, body, files}: as Zerolag packs them
        context["skills"] = [
            {k: sk[k] for k in ("name", "description", "version")} for sk in skills
        ]
    context.update(extra or {})  # e.g. `build`, `model_prices` (the task template)
    for shared, into in SHARED_DIRS.items():  # as Zerolag's renderer does
        shutil.copytree(
            TEMPLATES / "_shared" / shared,
            dest / into,
            ignore=shutil.ignore_patterns("__pycache__"),
            dirs_exist_ok=True,
        )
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
    for sk in skills or []:
        base = dest / "skills" / sk["name"]
        base.mkdir(parents=True, exist_ok=True)
        (base / "SKILL.md").write_text(sk["body"])
        for rel, content in sk.get("files", {}).items():
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            (base / rel).write_text(content)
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


# Tool specs as Zerolag's registry renders them into agent.yaml (name, description, schema).
TOOLS: list[dict[str, Any]] = [
    {
        "name": "web_search",
        "description": "Search the web. Returns titles, URLs and snippets.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 400},
                "num_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_page",
        "description": "Read a public web page <and> return its main text & title.",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "maxLength": 2048}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
]
TOOLS_URL = "http://zerolag.test"

Reply = str | tuple[int, str] | tuple[int, str, dict[str, str]] | dict[str, Any]


def tool_use(name: str, input: dict[str, Any], id: str | None = None) -> dict[str, Any]:
    """A `tool_use` content block, as the model sends it."""
    return {
        "type": "tool_use",
        "id": id or f"toolu_{uuid.uuid4().hex[:8]}",
        "name": name,
        "input": input,
    }


def wants(*blocks: dict[str, Any], text: str | None = None) -> dict[str, Any]:
    """A model reply asking for the given tool calls (optionally after some text)."""
    content = ([{"type": "text", "text": text}] if text else []) + list(blocks)
    return {"content": content, "stop_reason": "tool_use"}


@dataclass
class FakeModel:
    """Answers each Messages call with the next scripted reply: a text, `(status, message)`
    for an upstream error (a third element sets its response headers), `{"text": …, "stop_reason": …}`, or `{"content": [blocks…],
    "stop_reason": …}`; a dict reply may add `"delay": seconds` to answer late. Records
    every request. `respond(body)`, when set, picks the reply instead (for requests that
    arrive in no fixed order); `max_in_flight` is the most requests answered at once."""

    replies: list[Reply] = field(default_factory=list)
    default: str = "Hello from the fake model."
    requests: list[dict[str, Any]] = field(default_factory=list)
    respond: Callable[[dict[str, Any]], Reply] | None = None
    in_flight: int = 0
    max_in_flight: int = 0

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            return await self._answer(request)
        finally:
            self.in_flight -= 1

    async def _answer(self, request: httpx2.Request) -> httpx2.Response:
        import asyncio

        assert request.url.path.endswith("/v1/messages"), request.url
        body = json.loads(request.content)
        self.requests.append({"body": body, "headers": dict(request.headers)})
        if self.respond is not None:
            reply = self.respond(body)
        else:
            reply = self.replies.pop(0) if self.replies else self.default
        if isinstance(reply, dict) and reply.get("delay"):
            await asyncio.sleep(reply["delay"])
        if isinstance(reply, tuple):
            status, message, *rest = reply
            return httpx2.Response(
                status,
                # a 3rd element sets the headers exactly; else keep the SDK from retrying
                headers=rest[0] if rest else {"x-should-retry": "false"},
                json={"type": "error", "error": {"type": "api_error", "message": message}},
            )
        if isinstance(reply, dict) and "content" in reply:
            content, stop_reason = reply["content"], reply["stop_reason"]
        elif isinstance(reply, dict):
            content = [{"type": "text", "text": reply["text"]}]
            stop_reason = reply["stop_reason"]
        else:
            content, stop_reason = [{"type": "text", "text": reply}], "end_turn"
        return httpx2.Response(
            200,
            headers=reply.get("headers", {}) if isinstance(reply, dict) else {},
            json={
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 11, "output_tokens": 7},
            },
        )


GatewayReply = dict[str, Any] | tuple[int, dict[str, Any]] | Exception


@dataclass
class FakeGateway:
    """Zerolag's tool gateway: answers each `POST /tools/{name}` with the next scripted reply
    for that tool (a result dict, `(status, body)`, or an exception to raise), else a default
    result. Records every request. `delay` sleeps before answering."""

    replies: dict[str, list[GatewayReply]] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)
    delay: float = 0.0

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        import asyncio

        assert request.url.path.startswith("/tools/"), request.url
        name = request.url.path.removeprefix("/tools/")
        self.requests.append(
            {
                "name": name,
                "url": str(request.url),
                "body": json.loads(request.content or b"{}"),
                "headers": dict(request.headers),
                "timeout": request.extensions.get("timeout"),
            }
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        queue = self.replies.get(name) or []
        reply = queue.pop(0) if queue else {"echo": name}
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, tuple):
            status, body = reply
            return httpx2.Response(status, json=body)
        return httpx2.Response(
            200,
            json={
                "ok": True,
                "result": reply,
                "provider": "searxng" if name == "web_search" else None,
                "cost_usd": 0.0,
                "latency_ms": 3,
            },
        )

    def names(self) -> list[str]:
        return [r["name"] for r in self.requests]


def a2a_message(text: str, context_id: str | None = None) -> dict[str, Any]:
    """A JSON-RPC `message/send` request body (A2A v0.3)."""
    message: dict[str, Any] = {
        "role": "user",
        "messageId": f"m-{uuid.uuid4().hex[:6]}",
        "parts": [{"kind": "text", "text": text}],
    }
    if context_id:
        message["contextId"] = context_id
    return {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": message}}


@dataclass
class Agent:
    app: Any
    client: httpx2.AsyncClient
    model: FakeModel
    package: Path
    gateway: FakeGateway = field(default_factory=FakeGateway)
    auth: dict[str, str] = field(default_factory=lambda: {"Authorization": f"Bearer {AGENT_KEY}"})

    @asynccontextmanager
    async def mcp(self) -> AsyncIterator[Any]:
        """An MCP client session over streamable HTTP against the app."""
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app),
            base_url="http://agent.test",
            headers=self.auth,
        )
        async with (
            http,
            Client(streamable_http_client("http://agent.test/mcp", http_client=http)) as c,
        ):
            yield c

    async def a2a(self, text: str, context_id: str | None = None) -> dict[str, Any]:
        r = await self.client.post("/a2a", json=a2a_message(text, context_id), headers=self.auth)
        return r.json()

    async def runs(self) -> list[dict[str, Any]]:
        return (await self.client.get("/v1/runs", headers=self.auth)).json()["runs"]

    def break_model(self) -> None:
        """Make the next model calls raise an unexpected error (not a ModelError)."""

        async def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("kaboom")

        self.app.state.runner.model.complete = boom


@pytest.fixture
def template_name(request: pytest.FixtureRequest) -> str:
    """The template under test, from the test file's path: templates/<name>/tests/…"""
    return request.path.parent.parent.name


@pytest.fixture
def make_agent(tmp_path: Path, template_name: str) -> Callable[..., Any]:
    @asynccontextmanager
    async def _make(
        replies: list[Reply] | None = None,
        prd: dict[str, Any] | None = None,
        settings: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        gateway: FakeGateway | None = None,
        standalone: bool = False,
        local_tools: dict[str, Any] | None = None,
        skills: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Agent]:
        """`tools` renders the agent with those tool specs and points it at a fake gateway
        (`ZEROLAG_TOOLS_URL` set); without it the agent is a Level 1 agent. `standalone`
        leaves `ZEROLAG_TOOLS_URL` unset, so the agent runs its tools itself; `local_tools`
        overrides their network (`http`, `public_http`, `resolver`) with fakes."""
        data = copy.deepcopy(PRD)
        data["template"] = template_name
        data.update(prd or {})
        package = render(
            template_name,
            data,
            {"prompt.md": PROMPT, "tests/cases.yaml": CASES},
            tmp_path / f"pkg_{uuid.uuid4().hex[:6]}",
            tools=tools,
            skills=skills,
        )
        main = import_main(package)
        fake = FakeModel(replies=list(replies or []))
        gw = gateway or FakeGateway()
        gateway_mode = bool(tools) and not standalone
        extra: dict[str, Any] = {"zerolag_tools_url": TOOLS_URL} if gateway_mode else {}
        config = main.Settings(
            **{
                "model": data["modelTier"]["modelId"],
                "model_api_key": "test-model-key",
                "model_base_url": "http://gateway.test/gateway",
                "agent_api_key": AGENT_KEY,
                "database_url": f"sqlite+aiosqlite:///{package / 'runs.db'}",
                **extra,
                **(settings or {}),
            }
        )
        model_http = httpx2.AsyncClient(transport=httpx2.MockTransport(fake.handler))
        tools_http = httpx2.AsyncClient(transport=httpx2.MockTransport(gw.handler))
        app = main.create_app(
            config, http_client=model_http, tools_http=tools_http, local_tools=local_tools
        )
        async with (
            model_http,
            tools_http,
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://agent.test"
            ) as client,
        ):
            yield Agent(app=app, client=client, model=fake, package=package, gateway=gw)

    return _make
