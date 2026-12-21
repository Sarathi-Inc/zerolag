import json

import httpx
import pytest

from zerolag.connections.composio import (
    ACTION_VERSIONS,
    MSG_DOWN,
    MSG_RECONNECT,
    MSG_REFUSED,
    UPLOAD_TIMEOUT_S,
    ComposioError,
    ComposioProvider,
    composio_configured,
    map_status,
)
from zerolag.connections.models import Connection

KEY = "ak_secret_key_123"
BASE = "https://composio.test/api/v3"


def make(handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ComposioProvider(KEY, BASE, http)


def con(ref="ca_1", app="gmail"):
    return Connection(id="con_1", owner_id="u1", provider="composio", app=app, provider_ref=ref)


async def test_listing_maps_fields_and_filters():
    def h(req):
        assert req.headers["x-api-key"] == KEY
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "slug": "gmail",
                        "name": "Gmail",
                        "auth_schemes": ["OAUTH2"],
                        "composio_managed_auth_schemes": ["OAUTH2"],
                        "meta": {"logo": "l.png", "categories": [{"name": "email"}]},
                    },
                    {"slug": "tavily", "name": "Tavily", "auth_schemes": ["API_KEY"]},
                    {"slug": "twitter", "name": "Twitter", "auth_schemes": ["OAUTH2"]},
                    {"slug": "composio", "name": "Composio", "no_auth": True},
                ]
            },
        )

    p = make(h)
    apps = await p.list_apps("u1", "", 10)
    assert [(a.slug, a.auth) for a in apps] == [("gmail", "oauth"), ("tavily", "api_key")]
    assert apps[0].categories == ["email"] and apps[0].logo_url == "l.png"
    assert [a.slug for a in await p.list_apps("u1", "MAIL", 10)] == ["gmail"]


async def test_catalogue_cached():
    n = 0

    def h(req):
        nonlocal n
        n += 1
        return httpx.Response(200, json={"items": []})

    p = make(h)
    await p.list_apps("u1", "", 5)
    await p.list_apps("u1", "x", 5)
    assert n == 1


async def test_actions_cap_and_schema():
    def h(req):
        assert req.url.params["toolkit_slug"] == "gmail"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "slug": "GMAIL_FETCH_EMAILS",
                        "description": "x" * 900,
                        "input_parameters": {"type": "object"},
                    }
                ]
            },
        )

    acts = await make(h).list_actions("u1", "gmail")
    assert acts[0].name == "GMAIL_FETCH_EMAILS"
    assert len(acts[0].description) == 400
    assert acts[0].input_schema == {"type": "object"}


async def test_connect_reuses_auth_config():
    posts = []

    def h(req):
        if req.url.path.endswith("/auth_configs"):
            assert req.method == "GET"
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "custom", "toolkit": {"slug": "gmail"}, "type": "custom"},
                        {
                            "id": "ac_1",
                            "toolkit": {"slug": "gmail"},
                            "is_composio_managed": True,
                        },
                    ]
                },
            )
        posts.append(json.loads(req.content))
        return httpx.Response(
            200, json={"redirect_url": "https://r", "connected_account_id": "ca_9"}
        )

    p = make(h)
    s = await p.connect("u1", "gmail", "https://cb")
    assert s.connection_id == "ca_9" and s.redirect_url == "https://r"
    assert posts[0] == {"auth_config_id": "ac_1", "user_id": "zl_u1", "callback_url": "https://cb"}
    await p.connect("u1", "gmail", "https://cb")  # cached, no second auth_configs GET


async def test_connect_creates_managed_auth_config():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        if req.url.path.endswith("/auth_configs") and req.method == "GET":
            return httpx.Response(
                200, json={"items": [{"id": "other", "toolkit": {"slug": "slack"}}]}
            )
        if req.url.path.endswith("/auth_configs"):
            assert json.loads(req.content)["auth_config"]["type"] == "use_composio_managed_auth"
            return httpx.Response(200, json={"auth_config": {"id": "ac_new"}})
        return httpx.Response(200, json={"redirect_url": "https://r", "id": "ca_1"})

    s = await make(h).connect("u1", "gmail", "https://cb")
    assert s.connection_id == "ca_1"
    assert ("POST", "/api/v3/auth_configs") in seen


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("ACTIVE", "active"),
        ("EXPIRED", "expired"),
        ("INACTIVE", "expired"),
        ("INITIATED", "pending"),
        ("INITIALIZING", "pending"),
        ("FAILED", "error"),
        ("WHATEVER", "error"),
    ],
)
def test_status_map(raw, want):
    assert map_status(raw) == want


def test_abandoned_expired_is_error():
    assert (
        map_status("EXPIRED", "Connection initiation did not complete within 10 minutes") == "error"
    )


async def test_refresh_status_expired():
    def h(req):
        assert req.url.path.endswith("/connected_accounts/ca_1")
        return httpx.Response(200, json={"status": "EXPIRED", "status_reason": "invalid_grant"})

    assert await make(h).refresh_status("u1", con()) == "expired"


async def test_execute_passes_user_and_account():
    def h(req):
        assert req.url.path.endswith("/tools/execute/GMAIL_FETCH_EMAILS")
        assert json.loads(req.content) == {
            "user_id": "zl_u1",
            "connected_account_id": "ca_1",
            "arguments": {"q": "a"},
        }
        return httpx.Response(200, json={"successful": True, "data": {"messages": []}})

    assert await make(h).execute("u1", con(), "GMAIL_FETCH_EMAILS", {"q": "a"}) == {"messages": []}


async def test_storage_actions_ask_for_the_version_that_has_them():
    def h(req):
        body = json.loads(req.content)
        assert body["version"] == ACTION_VERSIONS["SUPABASE_UPLOAD_STORAGE_OBJECT"]
        assert req.extensions["timeout"]["read"] == UPLOAD_TIMEOUT_S
        return httpx.Response(200, json={"successful": True, "data": {"ok": 1}})

    assert await make(h).execute("u1", con(), "SUPABASE_UPLOAD_STORAGE_OBJECT", {}) == {"ok": 1}


async def test_disconnect_deletes():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"success": True})

    await make(h).disconnect("u1", con())
    assert seen == [("DELETE", "/api/v3/connected_accounts/ca_1")]


@pytest.mark.parametrize(
    ("status", "msg"),
    [
        (500, MSG_DOWN),
        (429, MSG_DOWN),
        (401, MSG_RECONNECT),
        (400, MSG_REFUSED),
        (403, MSG_REFUSED),
    ],
)
async def test_error_sentences_do_not_leak(status, msg):
    def h(req):
        return httpx.Response(status, text=f"bad {KEY} {BASE}")

    with pytest.raises(ComposioError) as e:
        await make(h).execute("u1", con(), "A_B", {})
    assert str(e.value) == msg
    assert KEY not in str(e.value) and "composio.test" not in str(e.value)


async def test_network_error_and_failed_action():
    def boom(req):
        raise httpx.ConnectError(f"cannot reach {BASE} with {KEY}")

    with pytest.raises(ComposioError) as e:
        await make(boom).list_actions("u1", "gmail")
    assert str(e.value) == MSG_DOWN and e.value.__cause__ is None

    def failed(req):
        return httpx.Response(200, json={"successful": False, "error": f"x {KEY}"})

    with pytest.raises(ComposioError) as e2:
        await make(failed).execute("u1", con(), "A_B", {})
    assert str(e2.value) == MSG_REFUSED


async def test_missing_account_is_reconnect():
    def h(req):
        return httpx.Response(404, json={})

    with pytest.raises(ComposioError) as e:
        await make(h).refresh_status("u1", con())
    assert str(e.value) == MSG_RECONNECT


def test_not_configured():
    from zerolag.config import Settings

    assert composio_configured(Settings(_env_file=None, composio_api_key="")) is False
    assert composio_configured(Settings(_env_file=None, composio_api_key="k")) is True


async def test_actions_paginate_and_join_tags():
    def h(req):
        assert req.url.params["limit"] == "100"
        if req.url.params.get("cursor") == "c2":
            return httpx.Response(200, json={"items": [{"slug": "B_GET", "tags": []}]})
        return httpx.Response(
            200,
            json={
                "items": [{"slug": "A_GET", "tags": ["readOnlyHint", "important"]}],
                "next_cursor": "c2",
            },
        )

    acts = await make(h).list_actions("u1", "a")
    assert [a.name for a in acts] == ["A_GET", "B_GET"]
    assert acts[0].risk_hint == "readOnlyHint,important"


async def test_execute_404_is_reconnect():
    def h(req):
        return httpx.Response(404, json={})

    with pytest.raises(ComposioError) as e:
        await make(h).execute("u1", con(), "A_B", {})
    assert str(e.value) == MSG_RECONNECT
