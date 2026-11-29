"""Builds the agent's app. Skeleton: /health only; the task API arrives in later steps."""

from fastapi import FastAPI

from .auth import BearerAuth
from .settings import Settings

__all__ = ["Settings", "create_app"]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    spec = settings.spec
    app = FastAPI(
        title=spec["name"],
        description=spec["job"],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.add_middleware(BearerAuth, api_key=settings.agent_api_key)
    return app
