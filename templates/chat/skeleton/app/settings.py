"""Settings, read from the environment (see `.env.example`)."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    agent_api_key: str
    model_api_key: str
    model: str = ""
    model_base_url: str | None = None
    database_url: str = ""
    public_url: str | None = None  # the agent card's base URL; else the request's
    # Zerolag's tool gateway (set by Zerolag). Unset: the tools run in the agent itself.
    zerolag_tools_url: str | None = None
    # Standalone web search: SearXNG (Tavily as the fallback when a key is set), or Tavily only.
    search_provider: str = "searxng"
    searxng_url: str = "http://searxng:8080"
    tavily_api_key: str = field(default="", repr=False)
    root: Path = ROOT
    spec: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        spec = self.spec or yaml.safe_load((self.root / "agent.yaml").read_text())
        object.__setattr__(self, "spec", spec)
        object.__setattr__(self, "model", self.model or spec["model"])
        object.__setattr__(
            self, "database_url", _async_url(self.database_url) or _sqlite(self.root)
        )
        if not self.agent_api_key:
            raise ValueError("AGENT_API_KEY is required: callers send it as a Bearer token.")
        if not self.model_api_key:
            raise ValueError("MODEL_API_KEY is required.")
        if self.search_provider not in ("searxng", "tavily"):
            raise ValueError("SEARCH_PROVIDER must be searxng or tavily.")

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            agent_api_key=os.environ.get("AGENT_API_KEY", ""),
            model_api_key=os.environ.get("MODEL_API_KEY", ""),
            model=os.environ.get("MODEL", ""),
            model_base_url=os.environ.get("MODEL_BASE_URL") or None,
            database_url=os.environ.get("DATABASE_URL", ""),
            public_url=os.environ.get("PUBLIC_URL") or None,
            zerolag_tools_url=os.environ.get("ZEROLAG_TOOLS_URL") or None,
            search_provider=os.environ.get("SEARCH_PROVIDER", "").strip().lower() or "searxng",
            searxng_url=os.environ.get("SEARXNG_URL", "").strip() or "http://searxng:8080",
            tavily_api_key=os.environ.get("TAVILY_API_KEY", "").strip(),
        )

    @property
    def tools(self) -> list[dict[str, Any]]:
        """The tools the model is offered, from agent.yaml: `{name, description, input_schema}`."""
        return list(self.spec.get("tools") or [])

    @property
    def prompt(self) -> str:
        return (self.root / "prompt.md").read_text()


def _sqlite(root: Path) -> str:
    path = root / "data" / "runs.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{path}"


def _async_url(url: str) -> str:
    """Accept plain Postgres URLs and use the async driver for them."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url
