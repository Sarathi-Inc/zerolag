import httpx
from fastapi import FastAPI

from zerolag.accounts.routes import router as auth_router
from zerolag.config import Settings
from zerolag.db import make_engine, make_sessionmaker
from zerolag.models_catalog.catalog import Catalog
from zerolag.proxy.routes import router as proxy_router
from zerolag.proxy.token_routes import router as token_router
from zerolag.usage.routes import router as usage_router


def create_app(
    settings: Settings | None = None, *, upstream: httpx.AsyncClient | None = None
) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="zerolag")
    engine = make_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.catalog = Catalog.load(settings.models_config)
    app.state.upstream = upstream or httpx.AsyncClient()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(token_router)
    app.include_router(proxy_router)
    app.include_router(usage_router)

    return app
