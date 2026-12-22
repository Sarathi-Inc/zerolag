"""The organisation API: shapes, errors in the exact sentences, `me` fields and commit-before-response."""

import httpx
import pytest
from test_commit_before_response import ProbeOnResponse, _as, _client
from test_route_sweep import PW

ADMIN_ONLY = "Only an organisation admin can do that."
LAST_ADMIN = "Your organisation needs at least one admin. Make someone else an admin first."
ALREADY_IN = "They're already in your organisation."
OTHERS_IN_YOURS = (
    "You can't move to another organisation while others are still in yours. "
    "Remove them or ask them to leave first."
)
EXPIRED = "That invite has expired. Ask for a new one."
DUPLICATE = "There's already a department with that name."
EVERYONE_FIXED = (
    "Everyone always includes the whole organisation, so it can't be renamed or removed."
)


async def _person(app, email: str) -> httpx.AsyncClient:
    c = _client(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def _id(c: httpx.AsyncClient) -> str:
    return (await c.get("/api/auth/me")).json()["id"]


async def _join(admin: httpx.AsyncClient, person: httpx.AsyncClient, email: str, role="member"):
    r = await admin.post("/api/organisation/invites", json={"email": email, "role": role})
    assert r.status_code == 201
    r = await person.post(f"/api/organisation/invites/{r.json()['id']}/accept", json={})
    assert r.status_code == 200, r.text


@pytest.fixture
async def pair(app):
    a = await _person(app, "a@example.com")
    b = await _person(app, "b@example.com")
    yield a, b
    await a.aclose()
    await b.aclose()


async def test_get_organisation_shapes(pair):
    a, b = pair
    await _join(a, b, "b@example.com")
    r = await a.get("/api/organisation")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"id", "name", "role", "members", "departments", "invites", "budget"}
    assert body["role"] == "admin" and body["name"] == "My organisation"
    everyone = next(d for d in body["departments"] if d["is_default"])
    assert everyone["name"] == "Everyone"
    assert sorted(everyone["member_ids"]) == sorted([await _id(a), await _id(b)])
    by_email = {m["email"]: m for m in body["members"]}
    assert by_email["a@example.com"]["role"] == "admin"
    assert by_email["b@example.com"]["role"] == "member"
    assert by_email["b@example.com"]["departments"] == [everyone["id"]]
    await a.post("/api/organisation/invites", json={"email": "c@example.com", "role": "member"})
    inv = (await a.get("/api/organisation")).json()["invites"]
    assert [i["email"] for i in inv] == ["c@example.com"]
    # The member sees colleagues but no invites.
    seen = (await b.get("/api/organisation")).json()
    assert seen["role"] == "member" and seen["invites"] == []
    assert {m["email"] for m in seen["members"]} == {"a@example.com", "b@example.com"}


async def test_rename_organisation(pair):
    a, b = pair
    assert (await a.patch("/api/organisation", json={"name": "Acme"})).json()["name"] == "Acme"
    assert (await a.patch("/api/organisation", json={"name": "  "})).status_code == 422
    assert (await a.patch("/api/organisation", json={"name": "x" * 81})).status_code == 422
    await _join(a, b, "b@example.com")
    r = await b.patch("/api/organisation", json={"name": "Mine"})
    assert (r.status_code, r.json()["detail"]) == (403, ADMIN_ONLY)


async def test_me_includes_organisation_and_pending_invites(pair):
    a, b = pair
    me = (await a.get("/api/auth/me")).json()
    assert me["organisation"]["role"] == "admin" and me["pending_invites"] == []
    org_id = me["organisation"]["id"]
    assert me["organisation"] == {"id": org_id, "name": "My organisation", "role": "admin"}
    inv = (
        await a.post("/api/organisation/invites", json={"email": "b@example.com", "role": "admin"})
    ).json()
    pending = (await b.get("/api/auth/me")).json()["pending_invites"]
    assert len(pending) == 1
    assert pending[0]["id"] == inv["id"]
    assert pending[0]["organisation_name"] == "My organisation"
    assert pending[0]["invited_by_email"] == "a@example.com"
    assert pending[0]["role"] == "admin" and pending[0]["expires_at"]
    assert (await a.get("/api/auth/me")).json()["pending_invites"] == []


async def test_invite_accept_round_trip_over_http(pair):
    a, b = pair
    r = await a.post(
        "/api/organisation/invites", json={"email": " B@Example.com", "role": "member"}
    )
    assert r.status_code == 201
    iid = r.json()["id"]
    r = await b.post(f"/api/organisation/invites/{iid}/accept", json={})
    assert r.status_code == 200
    assert (await b.get("/api/auth/me")).json()["organisation"]["role"] == "member"
    assert (await b.get("/api/auth/me")).json()["pending_invites"] == []
    assert (await b.get("/api/organisation")).json()["id"] == (
        await a.get("/api/organisation")
    ).json()["id"]
    # Decline and revoke
    c = await _person(b._transport.app, "c@example.com")
    d = await _person(b._transport.app, "d@example.com")
    try:
        i1 = (
            await a.post(
                "/api/organisation/invites", json={"email": "c@example.com", "role": "member"}
            )
        ).json()["id"]
        assert (await c.post(f"/api/organisation/invites/{i1}/decline", json={})).status_code == 204
        assert (await c.get("/api/auth/me")).json()["pending_invites"] == []
        i2 = (
            await a.post(
                "/api/organisation/invites", json={"email": "d@example.com", "role": "member"}
            )
        ).json()["id"]
        assert (await a.delete(f"/api/organisation/invites/{i2}")).status_code == 204
        r = await d.post(f"/api/organisation/invites/{i2}/accept", json={})
        assert (r.status_code, r.json()["detail"]) == (410, EXPIRED)
    finally:
        await c.aclose()
        await d.aclose()


async def test_members_roles_and_leave(kdb, pair):
    a, b = pair
    await _join(a, b, "b@example.com")
    bid, aid = await _id(b), await _id(a)
    assert (
        await a.patch(f"/api/organisation/members/{bid}", json={"role": "admin"})
    ).status_code == 200
    assert (
        await a.patch(f"/api/organisation/members/{aid}", json={"role": "member"})
    ).status_code == 200
    # a is now a member and cannot act; b is the only admin
    r = await a.patch(f"/api/organisation/members/{bid}", json={"role": "member"})
    assert (r.status_code, r.json()["detail"]) == (403, ADMIN_ONLY)
    r = await b.patch(f"/api/organisation/members/{bid}", json={"role": "member"})
    assert (r.status_code, r.json()["detail"]) == (409, LAST_ADMIN)
    r = await b.post("/api/organisation/leave", json={})
    assert (r.status_code, r.json()["detail"]) == (409, LAST_ADMIN)
    assert (await a.post("/api/organisation/leave", json={})).status_code == 204
    assert (await a.get("/api/organisation")).json()["members"][0]["email"] == "a@example.com"
    assert (await b.delete(f"/api/organisation/members/{aid}")).status_code == 404


async def test_remove_member(kdb, pair):
    a, b = pair
    await _join(a, b, "b@example.com")
    assert (await a.delete(f"/api/organisation/members/{await _id(b)}")).status_code == 204
    me = (await b.get("/api/auth/me")).json()
    assert me["organisation"]["role"] == "admin"


async def test_errors_are_the_exact_sentences(pair, app):
    a, b = pair
    # already in
    await _join(a, b, "b@example.com")
    r = await a.post("/api/organisation/invites", json={"email": "b@example.com", "role": "member"})
    assert (r.status_code, r.json()["detail"]) == (409, ALREADY_IN)
    # member calls admin-only routes
    for method, url, body in [
        ("POST", "/api/organisation/invites", {"email": "z@example.com", "role": "member"}),
        ("POST", "/api/organisation/departments", {"name": "Ops"}),
    ]:
        r = await b.request(method, url, json=body)
        assert (r.status_code, r.json()["detail"]) == (403, ADMIN_ONLY)
    # accept while others are in yours
    e = await _person(app, "e@example.com")
    try:
        iid = (
            await e.post(
                "/api/organisation/invites", json={"email": "a@example.com", "role": "member"}
            )
        ).json()["id"]
        r = await a.post(f"/api/organisation/invites/{iid}/accept", json={})
        assert (r.status_code, r.json()["detail"]) == (409, OTHERS_IN_YOURS)
    finally:
        await e.aclose()
    # departments: duplicate, Everyone fixed, bad name
    r = await a.post("/api/organisation/departments", json={"name": "Sales"})
    assert r.status_code == 201
    dep = r.json()
    assert dep == {"id": dep["id"], "name": "Sales", "is_default": False, "member_ids": []}
    r = await a.post("/api/organisation/departments", json={"name": "sales"})
    assert (r.status_code, r.json()["detail"]) == (409, DUPLICATE)
    r = await a.post("/api/organisation/departments", json={"name": " "})
    assert (r.status_code, r.json()["detail"]) == (
        422,
        "A department name must be 1 to 60 characters.",
    )
    everyone = next(
        d for d in (await a.get("/api/organisation")).json()["departments"] if d["is_default"]
    )
    for method, url, body in [
        ("PATCH", f"/api/organisation/departments/{everyone['id']}", {"name": "All"}),
        ("DELETE", f"/api/organisation/departments/{everyone['id']}", None),
        ("PUT", f"/api/organisation/departments/{everyone['id']}/members", {"user_ids": []}),
    ]:
        r = await a.request(method, url, **({"json": body} if body is not None else {}))
        assert (r.status_code, r.json()["detail"]) == (409, EVERYONE_FIXED)


async def test_department_members_and_rename_delete(kdb, pair):
    a, b = pair
    await _join(a, b, "b@example.com")
    bid = await _id(b)
    dep = (await a.post("/api/organisation/departments", json={"name": "Sales"})).json()
    r = await a.put(f"/api/organisation/departments/{dep['id']}/members", json={"user_ids": [bid]})
    assert r.status_code == 200 and r.json()["member_ids"] == [bid]
    org = (await a.get("/api/organisation")).json()
    mine = next(m for m in org["members"] if m["user_id"] == bid)
    assert dep["id"] in mine["departments"]
    r = await a.patch(f"/api/organisation/departments/{dep['id']}", json={"name": "Revenue"})
    assert r.json()["name"] == "Revenue"
    assert (await a.delete(f"/api/organisation/departments/{dep['id']}")).status_code == 204
    r = await a.put(f"/api/organisation/departments/{dep['id']}/members", json={"user_ids": []})
    assert r.status_code == 404


async def test_org_writes_committed_before_response(app):
    probed = ProbeOnResponse(app)
    a = _client(probed)
    assert (
        await a.post("/api/auth/signup", json={"email": "a@example.com", "password": PW})
    ).status_code == 201
    b = await _person(probed, "b@example.com")
    try:

        async def departments(_: bytes) -> list[str]:
            async with _as(app, a) as raw:
                org = (await raw.get("/api/organisation")).json()
                return [d["name"] for d in org["departments"]]

        probed.arm("POST", "/api/organisation/departments", departments)
        assert (
            await a.post("/api/organisation/departments", json={"name": "Ops"})
        ).status_code == 201
        assert "Ops" in probed.result

        async def invited(_: bytes) -> int:
            async with _as(app, b) as raw:
                return len((await raw.get("/api/auth/me")).json()["pending_invites"])

        probed.arm("POST", "/api/organisation/invites", invited)
        r = await a.post(
            "/api/organisation/invites", json={"email": "b@example.com", "role": "member"}
        )
        assert r.status_code == 201
        assert probed.result == 1

        async def joined(_: bytes) -> str:
            async with _as(app, b) as raw:
                return (await raw.get("/api/auth/me")).json()["organisation"]["role"]

        iid = r.json()["id"]
        probed.arm("POST", f"/api/organisation/invites/{iid}/accept", joined)
        assert (await b.post(f"/api/organisation/invites/{iid}/accept", json={})).status_code == 200
        assert probed.result == "member"

        async def share(_: bytes) -> str:
            async with _as(app, a) as raw:
                org = (await raw.get("/api/organisation")).json()
                return next(m for m in org["members"] if m["email"] == "b@example.com")["share_usd"]

        b_id = await _id(b)
        probed.arm("PUT", f"/api/organisation/members/{b_id}/share", share)
        r = await a.put(f"/api/organisation/members/{b_id}/share", json={"daily_cap_usd": "3"})
        assert r.status_code == 200
        assert probed.result == "3.00"
    finally:
        await a.aclose()
        await b.aclose()


async def test_invite_email_is_validated_like_signup(pair):
    a, _ = pair
    for bad in ("not-an-email", "a@", "@example.com", "a b@example.com", "x" * 250 + "@ex.io"):
        r = await a.post("/api/organisation/invites", json={"email": bad, "role": "member"})
        assert r.status_code == 422, (bad, r.status_code)
    r = await a.post(
        "/api/organisation/invites", json={"email": "  New@Example.COM ", "role": "member"}
    )
    assert r.status_code == 201
    listed = (await a.get("/api/organisation")).json()["invites"]
    assert "new@example.com" in [i["email"] for i in listed]
