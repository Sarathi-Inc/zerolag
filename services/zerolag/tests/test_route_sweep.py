import re
from collections.abc import Callable

import httpx

PW = "correct-horse-battery"
PUBLIC = {("POST", "/api/auth/signup"), ("POST", "/api/auth/login")}
_PARAM = re.compile(r"\{[^}]+\}")


def _walk(routes):
    """Flatten app.routes. FastAPI >=0.16x wraps include_router() results in lazy
    _IncludedRouter objects; older versions hold APIRoutes directly."""
    for route in routes:
        if hasattr(route, "effective_candidates"):
            yield from _walk(route.effective_candidates())
        else:
            yield route


def _api_routes(app) -> list[tuple[str, str]]:
    out = []
    for route in _walk(app.routes):
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None)
        if path.startswith("/api/") and methods:
            for method in sorted(methods - {"HEAD", "OPTIONS"}):
                out.append((method, path))
    return out


async def _user_client(app, email: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def _create_token(client: httpx.AsyncClient) -> str:
    r = await client.post("/api/model-tokens", json={"name": "t"})
    assert r.status_code == 201
    return r.json()["id"]


# (method, path) -> setup(client_of_user_A) -> resource id
ISOLATION_CASES: dict[tuple[str, str], Callable] = {
    ("DELETE", "/api/model-tokens/{id}"): _create_token,
}


async def test_route_sweep_requires_login(app):
    routes = [r for r in _api_routes(app) if r not in PUBLIC]
    assert routes
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for method, path in routes:
            url = _PARAM.sub("x", path)
            r = await c.request(method, url, json={}, headers={"Content-Type": "application/json"})
            assert r.status_code == 401, f"{method} {path} -> {r.status_code}"


async def test_route_sweep_isolation(app):
    parametrised = [r for r in _api_routes(app) if "{" in r[1]]
    missing = [r for r in parametrised if r not in ISOLATION_CASES]
    assert not missing, f"routes without an isolation case: {missing}"

    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    try:
        for (method, path), setup in ISOLATION_CASES.items():
            rid = await setup(a)
            url = path.replace("{id}", rid)
            r = await b.request(method, url, json={} if method != "DELETE" else None)
            assert r.status_code == 404, f"{method} {path} as B -> {r.status_code}"
            listed = (await a.get("/api/model-tokens")).json()
            assert [t["id"] for t in listed] == [rid]
            assert listed[0]["revoked_at"] is None
    finally:
        await a.aclose()
        await b.aclose()
