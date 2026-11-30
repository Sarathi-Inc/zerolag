"""Settings, read from the environment (see `.env.example`)."""

import base64
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from .limits import Limits

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class TaskSpec:
    shape: Literal["research", "batch"]
    output: Literal["text", "json"]
    output_schema: dict | None
    limits: Limits
    concurrency: int
    item_concurrency: int
    summary: bool


def _check_secret(secret: str) -> None:
    """A webhook secret is `whsec_` plus base64 text (Standard Webhooks)."""
    raw = secret.removeprefix("whsec_")
    try:
        ok = (
            secret.startswith("whsec_")
            and bool(raw)
            and base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
        )
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("WEBHOOK_SECRET must be whsec_ followed by base64 text.")


@dataclass(frozen=True)
class Settings:
    agent_api_key: str
    model_api_key: str
    model: str = ""
    model_base_url: str | None = None
    database_url: str = ""
    public_url: str | None = None  # the agent card's base URL; else the request's
    webhook_secret: str = field(default="", repr=False)  # empty: no webhooks
    # Zerolag's tool gateway (set by Zerolag). Unset: the tools run in the agent itself.
    zerolag_tools_url: str | None = None
    # Standalone web search: SearXNG (Tavily as the fallback when a key is set), or Tavily only.
    search_provider: str = "searxng"
    searxng_url: str = "http://searxng:8080"
    tavily_api_key: str = field(default="", repr=False)
    grace_s: int = 20
    root: Path = ROOT
    spec: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        spec = self.spec or yaml.safe_load((self.root / "agent.yaml").read_text())
        object.__setattr__(self, "spec", spec)
        object.__setattr__(self, "model", self.model or spec["model"])
        object.__setattr__(
            self, "database_url", _async_url(self.database_url) or _sqlite(self.data_dir)
        )
        if not self.agent_api_key:
            raise ValueError("AGENT_API_KEY is required: callers send it as a Bearer token.")
        if not self.model_api_key:
            raise ValueError("MODEL_API_KEY is required.")
        if self.search_provider not in ("searxng", "tavily"):
            raise ValueError("SEARCH_PROVIDER must be searxng or tavily.")
        if self.webhook_secret:
            _check_secret(self.webhook_secret)
        _ = self.task  # validate the task section now, not at the first task

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            agent_api_key=os.environ.get("AGENT_API_KEY", ""),
            model_api_key=os.environ.get("MODEL_API_KEY", ""),
            model=os.environ.get("MODEL", ""),
            model_base_url=os.environ.get("MODEL_BASE_URL") or None,
            database_url=os.environ.get("DATABASE_URL", ""),
            public_url=os.environ.get("PUBLIC_URL") or None,
            webhook_secret=os.environ.get("WEBHOOK_SECRET", "").strip(),
            zerolag_tools_url=os.environ.get("ZEROLAG_TOOLS_URL") or None,
            search_provider=os.environ.get("SEARCH_PROVIDER", "").strip().lower() or "searxng",
            searxng_url=os.environ.get("SEARXNG_URL", "").strip() or "http://searxng:8080",
            tavily_api_key=os.environ.get("TAVILY_API_KEY", "").strip(),
        )

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def dbos_url(self) -> str:
        """Where DBOS keeps its checkpoints: its own SQLite file, or the agent's Postgres
        (in the plain `postgresql://` form DBOS takes)."""
        if self.database_url.startswith("postgresql+asyncpg://"):
            return "postgresql://" + self.database_url.removeprefix("postgresql+asyncpg://")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{self.data_dir}/dbos.sqlite"

    @property
    def build(self) -> str:
        return str(self.spec.get("build") or "local")

    @property
    def template_version(self) -> str:
        return str(self.spec["template"]).partition("@")[2] or "1.0"

    @property
    def app_version(self) -> str:
        return f"task@{self.template_version}+{self.build}"

    @property
    def task(self) -> TaskSpec:
        t = self.spec.get("task") or {}
        limits = Limits.from_spec(t.get("limits") or {})
        limits.check_ceiling()
        concurrency = int(t.get("concurrency", 3))
        item_concurrency = int(t.get("item_concurrency", 4))
        if not 1 <= concurrency <= 10:
            raise ValueError("The agent's concurrency must be between 1 and 10.")
        if not 1 <= item_concurrency <= 8:
            raise ValueError("The agent's item concurrency must be between 1 and 8.")
        out = self.spec.get("output") or {}
        shape = t.get("shape", "research")
        output = t.get("output", out.get("format", "text"))
        if shape not in ("research", "batch"):
            raise ValueError("The agent's task shape must be research or batch.")
        if output not in ("text", "json"):
            raise ValueError("The agent's task output must be text or json.")
        return TaskSpec(
            shape=shape,
            output=output,
            output_schema=out.get("schema"),
            limits=limits,
            concurrency=concurrency,
            item_concurrency=item_concurrency,
            summary=bool(t.get("summary", False)),
        )

    @property
    def tools(self) -> list[dict[str, Any]]:
        """The tools the model is offered, from agent.yaml: `{name, description, input_schema}`."""
        return list(self.spec.get("tools") or [])

    @property
    def prompt(self) -> str:
        return (self.root / "prompt.md").read_text()

    def plan_snapshot(self, limits: Limits) -> dict[str, Any]:
        """What a task keeps from the plan when it is created, so a redeploy never changes
        it halfway (spec §6.3): prompt text, shape, tool names, limits, output and schema,
        and whether a batch ends with a summary."""
        task = self.task
        return {
            "shape": task.shape,
            "prompt": self.prompt,
            "tools": [t["name"] for t in self.tools],
            "limits": asdict(limits),
            "output": task.output,
            "output_schema": task.output_schema,
            "summary": task.summary,
        }


def _sqlite(data_dir: Path) -> str:
    data_dir.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{data_dir / 'tasks.db'}"


def _async_url(url: str) -> str:
    """Accept plain Postgres URLs and use the async driver for them."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url
