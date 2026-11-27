import httpx
from fastapi import FastAPI

from zerolag.config import Settings
from zerolag.db import make_engine, make_sessionmaker


def create_app(
    settings: Settings | None = None, *, upstream: httpx.AsyncClient | None = None
) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="zerolag")
    engine = make_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.upstream = upstream or httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
