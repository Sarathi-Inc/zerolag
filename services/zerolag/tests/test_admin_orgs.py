"""Level 10 plan 5, Task 2: the platform admin's organisations list, their totals, and a
fix for an organisation whose every admin is disabled."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest_asyncio
from sqlalchemy import select
from test_admin_routes import _new, _signed_in
from test_limits import _event

from zerolag.accounts.models import User
from zerolag.app import create_app
from zerolag.orgs import service
from zerolag.orgs.models import Organisation, OrgMember
from zerolag.proxy import tokens

ALREADY = "This organisation already has a working admin."


@pytest_asyncio.fixture
async def app2(settings, upstream_mock, fake_target):
    application = create_app(
        settings.model_copy(update={"admin_emails": "boss@x.io"}),
        upstream=upstream_mock.client,
        target=fake_target,
        agent_http=fake_target.client(),
    )
    yield application
    await application.state.agent_http.aclose()
    await application.state.engine.dispose()


@pytest_asyncio.fixture
async def db(app2):
    async with app2.state.sessionmaker() as s:
        yield s


@pytest_asyncio.fixture
async def founder(app2):
    c, uid = await _signed_in(app2, "boss@x.io")
    yield c, uid
    await c.aclose()


@pytest_asyncio.fixture
async def promoted(app2, db):
    c, uid = await _signed_in(app2, "deputy@x.io")
    u = await db.get(User, uid)
    u.is_admin = True
    await db.commit()
    yield c, uid
    await c.aclose()


@pytest_asyncio.fixture
async def team(app2, db):
    """An organisation `Acme` led by a@x.io with member b@x.io; c@x.io in their own one."""
    ids = {}
    for email in ("a@x.io", "b@x.io", "c@x.io"):
        c, uid = await _signed_in(app2, email)
        await c.aclose()
        ids[email] = uid
    a = await db.get(User, ids["a@x.io"])
    b = await db.get(User, ids["b@x.io"])
    await service.rename_organisation(db, a, "Acme")
    inv = await service.invite(db, a, b.email, "member")
    await service.accept(db, b, inv.id)
    await db.commit()
    org_id = (await service.membership(db, a.id)).org_id
    return org_id, ids


async def _spend(db, uid, cost):
    _, token = await tokens.issue_token(db, uid, "assistant", "t")
    await db.flush()
    db.add(_event(uid, token.id, datetime.now(UTC), cost=cost))
    await db.commit()


def _find(body, org_id):
    return next(o for o in body["organisations"] if o["id"] == org_id)


async def test_list_with_members_admins_and_spend(founder, team, db):
    c, _ = founder
    org_id, ids = team
    await _spend(db, ids["a@x.io"], "1.5")
    await _spend(db, ids["b@x.io"], "2.25")
    r = await c.get("/api/admin/organisations")
    assert r.status_code == 200, r.text
    body = r.json()
    names = [o["name"] for o in body["organisations"]]
    assert names == sorted(names)
    acme = _find(body, org_id)
    assert acme == {
        "id": org_id,
        "name": "Acme",
        "members": 2,
        "admins": ["a@x.io"],
        "no_working_admin": False,
        "enabled_members": [],
        "daily_cap_usd": None,
        "monthly_cap_usd": None,
        "spent_today": "3.75",
        "spent_this_month": "3.75",
    }


async def test_set_and_clear_totals(founder, team, db):
    c, _ = founder
    org_id, _ = team
    url = f"/api/admin/organisations/{org_id}"
    r = await c.patch(url, json={"daily_cap_usd": "12.5", "monthly_cap_usd": "300"})
    assert r.status_code == 200, r.text
    assert r.json()["daily_cap_usd"] == "12.50"
    assert r.json()["monthly_cap_usd"] == "300.00"
    org = await db.scalar(
        select(Organisation)
        .where(Organisation.id == org_id)
        .execution_options(populate_existing=True)
    )
    assert org.daily_cap_usd == Decimal("12.5") and org.monthly_cap_usd == Decimal(300)
    # Only what is sent changes; null clears it.
    r = await c.patch(url, json={"daily_cap_usd": None})
    assert r.status_code == 200
    assert r.json()["daily_cap_usd"] is None and r.json()["monthly_cap_usd"] == "300.00"
    listed = _find((await c.get("/api/admin/organisations")).json(), org_id)
    assert listed["daily_cap_usd"] is None and listed["monthly_cap_usd"] == "300.00"


async def test_bad_totals_are_refused(founder, team):
    c, _ = founder
    org_id, _ = team
    url = f"/api/admin/organisations/{org_id}"
    for bad in ("-1", "abc", "1.234"):
        assert (await c.patch(url, json={"daily_cap_usd": bad})).status_code == 422


async def test_unknown_org_is_404(founder):
    c, _ = founder
    r = await c.patch("/api/admin/organisations/org_nope", json={"daily_cap_usd": "1"})
    assert r.status_code == 404 and r.json()["detail"] == "No such organisation."
    r = await c.post("/api/admin/organisations/org_nope/admins", json={"user_id": "x"})
    assert r.status_code == 404


async def test_non_founding_admin_cannot_change_totals(promoted, team):
    c, _ = promoted
    org_id, _ = team
    r = await c.patch(f"/api/admin/organisations/{org_id}", json={"daily_cap_usd": "5"})
    assert r.status_code == 403
    assert r.json()["detail"] == "Only founding admins can change spending limits."
    # Reading the list is fine for any platform admin.
    assert (await c.get("/api/admin/organisations")).status_code == 200


async def test_non_admin_is_refused(app2, team):
    c, _ = await _signed_in(app2, "plain@x.io")
    org_id, _ = team
    assert (await c.get("/api/admin/organisations")).status_code == 403
    r = await c.patch(f"/api/admin/organisations/{org_id}", json={"daily_cap_usd": "5"})
    assert r.status_code == 403
    r = await c.post(f"/api/admin/organisations/{org_id}/admins", json={"user_id": "x"})
    assert r.status_code == 403
    await c.aclose()
    async with _new(app2) as anon:
        assert (await anon.get("/api/admin/organisations")).status_code == 401


async def _disable(db, uid):
    u = await db.get(User, uid)
    u.disabled_at = datetime.now(UTC)
    await db.commit()


async def test_promote_refused_while_a_working_admin_exists(founder, team):
    c, _ = founder
    org_id, ids = team
    r = await c.post(f"/api/admin/organisations/{org_id}/admins", json={"user_id": ids["b@x.io"]})
    assert r.status_code == 409 and r.json()["detail"] == ALREADY


async def test_no_working_admin_then_promote(founder, team, db):
    c, _ = founder
    org_id, ids = team
    await _disable(db, ids["a@x.io"])
    acme = _find((await c.get("/api/admin/organisations")).json(), org_id)
    assert acme["no_working_admin"] is True and acme["admins"] == ["a@x.io"]
    assert acme["enabled_members"] == [{"id": ids["b@x.io"], "email": "b@x.io"}]
    url = f"/api/admin/organisations/{org_id}/admins"
    r = await c.post(url, json={"user_id": ids["b@x.io"]})
    assert r.status_code == 200, r.text
    assert r.json()["no_working_admin"] is False and r.json()["enabled_members"] == []
    assert sorted(r.json()["admins"]) == ["a@x.io", "b@x.io"]
    role = await db.scalar(
        select(OrgMember.role)
        .where(OrgMember.user_id == ids["b@x.io"])
        .execution_options(populate_existing=True)
    )
    assert role == "admin"
    # Now it has one again.
    r = await c.post(url, json={"user_id": ids["b@x.io"]})
    assert r.status_code == 409 and r.json()["detail"] == ALREADY


async def test_promoted_must_be_an_enabled_member(founder, team, db):
    c, _ = founder
    org_id, ids = team
    await _disable(db, ids["a@x.io"])
    url = f"/api/admin/organisations/{org_id}/admins"
    # Someone from another organisation.
    r = await c.post(url, json={"user_id": ids["c@x.io"]})
    assert r.status_code == 400
    assert r.json()["detail"] == "Choose an enabled member of this organisation."
    # A disabled member.
    await _disable(db, ids["b@x.io"])
    r = await c.post(url, json={"user_id": ids["b@x.io"]})
    assert r.status_code == 400
    # The disabled admin themselves.
    r = await c.post(url, json={"user_id": ids["a@x.io"]})
    assert r.status_code == 400
    role = await db.scalar(
        select(OrgMember.role)
        .where(OrgMember.user_id == ids["c@x.io"])
        .execution_options(populate_existing=True)
    )
    assert role == "admin"  # their own organisation, untouched


async def test_platform_admin_still_sets_any_daily_cap(founder, team, db):
    """The organisation admin's share ceiling doesn't bind the platform admin."""
    c, _ = founder
    _, ids = team
    uid = ids["b@x.io"]
    r = await c.patch(f"/api/admin/users/{uid}", json={"daily_cap_usd": "5000"})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert (await db.get(User, uid)).daily_cap_usd == Decimal(5000)
