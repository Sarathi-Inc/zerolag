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


# --- The platform admin's per-person cap is a ceiling an organisation admin can't exceed ---


def _too_high(amount: str) -> str:
    return f"A share can't be more than ${amount}. Zerolag sets your organisation's totals."


async def _fresh_user(db, uid) -> User:
    return await db.scalar(
        select(User).where(User.id == uid).execution_options(populate_existing=True)
    )


async def test_platform_admin_cap_writes_and_clears_the_ceiling(founder, team, db):
    c, _ = founder
    uid = team[1]["b@x.io"]
    r = await c.patch(f"/api/admin/users/{uid}", json={"daily_cap_usd": "3"})
    assert r.status_code == 200, r.text
    u = await _fresh_user(db, uid)
    assert (u.daily_cap_usd, u.max_share_usd) == (Decimal(3), Decimal(3))
    r = await c.patch(f"/api/admin/users/{uid}", json={"daily_cap_usd": None})
    assert r.status_code == 200, r.text
    u = await _fresh_user(db, uid)
    assert (u.daily_cap_usd, u.max_share_usd) == (None, None)


async def test_scenario_a_a_lowered_person_cant_undo_it_as_their_own_admin(app2, founder, db):
    c, _ = founder
    x, x_id = await _signed_in(app2, "x@x.io")
    r = await c.patch(f"/api/admin/users/{x_id}", json={"daily_cap_usd": "2"})
    assert r.status_code == 200, r.text
    url = f"/api/organisation/members/{x_id}/share"
    for body in ({"daily_cap_usd": None}, {"daily_cap_usd": "2.01"}, {"daily_cap_usd": "20"}):
        r = await x.put(url, json=body)
        assert (r.status_code, r.json()["detail"]) == (400, _too_high("2.00")), body
    assert (await _fresh_user(db, x_id)).daily_cap_usd == Decimal(2)
    # Lowering is always allowed; back up to the ceiling too.
    assert (await x.put(url, json={"daily_cap_usd": "1"})).json()["share_usd"] == "1.00"
    r = await x.put(url, json={"daily_cap_usd": "2"})
    assert r.status_code == 200 and r.json()["share_ceiling_usd"] == "2.00"
    member = next(m for m in (await x.get("/api/organisation")).json()["members"])
    assert member["share_ceiling_usd"] == "2.00"
    await x.aclose()


async def test_scenario_b_totals_clearing_on_join_dont_lift_max_share(app2, db):
    x, x_id = await _signed_in(app2, "x@x.io")
    y, y_id = await _signed_in(app2, "y@x.io")
    # As migrated: X's own cap became their organisation's total and their ceiling.
    u = await db.get(User, x_id)
    u.daily_cap_usd = u.max_share_usd = Decimal(2)
    org_id = (await service.membership(db, x_id)).org_id
    (await db.get(Organisation, org_id)).daily_cap_usd = Decimal(2)
    await db.commit()
    inv = await x.post("/api/organisation/invites", json={"email": "y@x.io", "role": "member"})
    assert inv.status_code == 201, inv.text
    r = await y.post(f"/api/organisation/invites/{inv.json()['id']}/accept", json={})
    assert r.status_code == 200, r.text
    org = await db.scalar(
        select(Organisation)
        .where(Organisation.id == org_id)
        .execution_options(populate_existing=True)
    )
    assert org.daily_cap_usd is None
    url = f"/api/organisation/members/{x_id}/share"
    for body in ({"daily_cap_usd": None}, {"daily_cap_usd": "20"}):
        r = await x.put(url, json=body)
        assert (r.status_code, r.json()["detail"]) == (400, _too_high("2.00")), body
    # Y has no ceiling of their own: X can raise Y to the default.
    r = await x.put(f"/api/organisation/members/{y_id}/share", json={"daily_cap_usd": "20"})
    assert r.status_code == 200, r.text
    await x.aclose()
    await y.aclose()


async def test_without_max_share_a_share_rises_to_the_org_total(app2, founder, team, db):
    c, _ = founder
    org_id, ids = team
    assert (
        await c.patch(f"/api/admin/organisations/{org_id}", json={"daily_cap_usd": "50"})
    ).status_code == 200
    a = await db.get(User, ids["a@x.io"])
    await service.set_share(db, a, ids["b@x.io"], Decimal(50), Decimal(20))
    await db.commit()
    assert (await _fresh_user(db, ids["b@x.io"])).daily_cap_usd == Decimal(50)


# --- Lowering or clearing a total clamps shares above the new ceiling ---


async def _caps(db, ids):
    return {e: (await _fresh_user(db, uid)).daily_cap_usd for e, uid in ids.items()}


async def test_lowering_a_total_clamps_shares_above_it(founder, team, db):
    c, _ = founder
    org_id, ids = team
    a = await db.get(User, ids["a@x.io"])
    b = await db.get(User, ids["b@x.io"])
    a.daily_cap_usd = Decimal(30)
    b.daily_cap_usd = Decimal(4)
    await db.commit()
    r = await c.patch(f"/api/admin/organisations/{org_id}", json={"daily_cap_usd": "10"})
    assert r.status_code == 200, r.text
    caps = await _caps(db, {e: ids[e] for e in ("a@x.io", "b@x.io")})
    assert caps == {"a@x.io": Decimal(10), "b@x.io": Decimal(4)}
    # A default share (20) is above the new total: it becomes the total.
    b = await _fresh_user(db, ids["b@x.io"])
    b.daily_cap_usd = None
    await db.commit()
    r = await c.patch(f"/api/admin/organisations/{org_id}", json={"daily_cap_usd": "5"})
    assert r.status_code == 200
    caps = await _caps(db, {e: ids[e] for e in ("a@x.io", "b@x.io")})
    assert caps == {"a@x.io": Decimal(5), "b@x.io": Decimal(5)}
    # The other organisation is untouched.
    assert (await _fresh_user(db, ids["c@x.io"])).daily_cap_usd is None


async def test_clearing_a_total_clamps_shares_to_the_default_or_max_share(founder, team, db):
    c, _ = founder
    org_id, ids = team
    url = f"/api/admin/organisations/{org_id}"
    assert (await c.patch(url, json={"daily_cap_usd": "100"})).status_code == 200
    a = await db.get(User, ids["a@x.io"])
    b = await db.get(User, ids["b@x.io"])
    a.daily_cap_usd = Decimal(80)
    b.daily_cap_usd, b.max_share_usd = Decimal(60), Decimal(60)
    await db.commit()
    assert (await c.patch(url, json={"daily_cap_usd": None})).status_code == 200
    caps = await _caps(db, {e: ids[e] for e in ("a@x.io", "b@x.io")})
    assert caps == {"a@x.io": Decimal(20), "b@x.io": Decimal(20)}


async def test_join_clearing_totals_clamps_shares(app2, db):
    x, x_id = await _signed_in(app2, "x@x.io")
    y, _ = await _signed_in(app2, "y@x.io")
    # An organisation admin raised X's share to a $50 total before anyone joined.
    org_id = (await service.membership(db, x_id)).org_id
    (await db.get(Organisation, org_id)).daily_cap_usd = Decimal(50)
    (await db.get(User, x_id)).daily_cap_usd = Decimal(50)
    await db.commit()
    inv = await x.post("/api/organisation/invites", json={"email": "y@x.io", "role": "member"})
    r = await y.post(f"/api/organisation/invites/{inv.json()['id']}/accept", json={})
    assert r.status_code == 200, r.text
    assert (await _fresh_user(db, x_id)).daily_cap_usd == Decimal(20)
    await x.aclose()
    await y.aclose()
