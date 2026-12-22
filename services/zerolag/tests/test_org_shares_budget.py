"""Level 10 plan 5, Task 3: each person's share and today's spend on the Organisation page,
the organisation's budget for admins, and the invites limit."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from test_limits import _event
from test_orgs_routes import _id, _join, _person

from zerolag.accounts.models import User
from zerolag.orgs.models import Organisation, OrgMember
from zerolag.proxy import tokens
from zerolag.proxy.limits import limit_refusal

MEMBER_KEYS = {"user_id", "email", "role", "departments"}
ADMIN_MEMBER_KEYS = MEMBER_KEYS | {
    "share_usd",
    "share_ceiling_usd",
    "share_is_default",
    "spent_today",
}
INVITES_LIMIT = "Your organisation has sent 20 invites today. Try again tomorrow."


@pytest.fixture
async def pair(app):
    a = await _person(app, "a@example.com")
    b = await _person(app, "b@example.com")
    await _join(a, b, "b@example.com")
    yield a, b
    await a.aclose()
    await b.aclose()


async def _spend(app, user_id: str, cost: str) -> None:
    async with app.state.sessionmaker() as s:
        _, token = await tokens.issue_token(s, user_id, "assistant", "t")
        s.add(_event(user_id, token.id, datetime.now(UTC), cost=cost))
        await s.commit()


async def _refusal(app, user_id: str):
    async with app.state.sessionmaker() as s:
        user = await s.get(User, user_id)
        return await limit_refusal(s, user, app.state.settings, datetime.now(UTC))


async def test_admin_sees_shares_spend_and_budget_member_does_not(app, pair):
    a, b = pair
    b_id = await _id(b)
    await _spend(app, b_id, "1.25")
    body = (await a.get("/api/organisation")).json()
    assert set(body) == {"id", "name", "role", "members", "departments", "invites", "budget"}
    assert body["budget"] == {
        "share_ceiling_usd": "20.00",
        "daily_cap_usd": None,
        "monthly_cap_usd": None,
        "spent_today": "1.25",
        "spent_this_month": "1.25",
    }
    by_email = {m["email"]: m for m in body["members"]}
    # Exactly these keys: never per-agent, per-thread or per-tool spend.
    for m in body["members"]:
        assert set(m) == ADMIN_MEMBER_KEYS
    assert by_email["b@example.com"]["share_usd"] == "20.00"
    assert by_email["b@example.com"]["share_is_default"] is True
    assert by_email["b@example.com"]["spent_today"] == "1.25"
    assert by_email["a@example.com"]["spent_today"] == "0.00"

    seen = (await b.get("/api/organisation")).json()
    assert "budget" not in seen
    for m in seen["members"]:
        assert set(m) == MEMBER_KEYS


async def test_budget_shows_the_organisations_totals(app, pair):
    a, _ = pair
    async with app.state.sessionmaker() as s:
        m = await s.scalar(select(OrgMember).where(OrgMember.user_id == await _id(a)))
        org = await s.get(Organisation, m.org_id)
        org.daily_cap_usd = Decimal(50)
        org.monthly_cap_usd = Decimal("900.5")
        await s.commit()
    budget = (await a.get("/api/organisation")).json()["budget"]
    assert budget["daily_cap_usd"] == "50.00"
    assert budget["monthly_cap_usd"] == "900.50"


async def test_setting_a_share_changes_the_refusal_at_once_and_clearing_restores_it(app, pair):
    a, b = pair
    b_id = await _id(b)
    await _spend(app, b_id, "6")
    assert await _refusal(app, b_id) is None
    r = await a.put(f"/api/organisation/members/{b_id}/share", json={"daily_cap_usd": "5"})
    assert r.status_code == 200, r.text
    row = r.json()
    assert set(row) == ADMIN_MEMBER_KEYS
    assert (row["share_usd"], row["share_is_default"], row["spent_today"]) == (
        "5.00",
        False,
        "6.00",
    )
    refusal = await _refusal(app, b_id)
    assert refusal is not None and refusal.code == "daily_limit"
    assert "$5.00" in refusal.sentence

    r = await a.put(f"/api/organisation/members/{b_id}/share", json={"daily_cap_usd": None})
    assert r.status_code == 200
    assert (r.json()["share_usd"], r.json()["share_is_default"]) == ("20.00", True)
    assert await _refusal(app, b_id) is None
    async with app.state.sessionmaker() as s:
        assert (await s.get(User, b_id)).daily_cap_usd is None


async def test_share_is_validated(pair):
    a, b = pair
    b_id = await _id(b)
    url = f"/api/organisation/members/{b_id}/share"
    for bad in ("-1", "1.234", "abc"):
        assert (await a.put(url, json={"daily_cap_usd": bad})).status_code == 422
    assert (await a.put(url, json={})).status_code == 422


async def test_only_an_admin_sets_a_share_and_only_in_their_organisation(app, pair):
    a, b = pair
    a_id = await _id(a)
    r = await b.put(f"/api/organisation/members/{a_id}/share", json={"daily_cap_usd": "1"})
    assert (r.status_code, r.json()["detail"]) == (403, "Only an organisation admin can do that.")
    outsider = await _person(app, "c@example.com")
    c_id = await _id(outsider)
    r = await a.put(f"/api/organisation/members/{c_id}/share", json={"daily_cap_usd": "1"})
    assert r.status_code == 404
    r = await a.put("/api/organisation/members/nobody/share", json={"daily_cap_usd": "1"})
    assert r.status_code == 404
    async with app.state.sessionmaker() as s:
        assert (await s.get(User, c_id)).daily_cap_usd is None
    await outsider.aclose()


async def test_twenty_invites_a_day_then_refused(app):
    a = await _person(app, "a@example.com")
    for i in range(20):
        r = await a.post(
            "/api/organisation/invites", json={"email": f"p{i}@example.com", "role": "member"}
        )
        assert r.status_code == 201, (i, r.text)
    r = await a.post(
        "/api/organisation/invites", json={"email": "p20@example.com", "role": "member"}
    )
    assert (r.status_code, r.json()["detail"]) == (429, INVITES_LIMIT)
    await a.aclose()


async def test_usage_card_shows_nothing_remaining_under_an_organisation_refusal(app, pair):
    a, b = pair
    a_id = await _id(a)
    await _spend(app, await _id(b), "3")
    async with app.state.sessionmaker() as s:
        m = await s.scalar(select(OrgMember).where(OrgMember.user_id == a_id))
        (await s.get(Organisation, m.org_id)).daily_cap_usd = Decimal(2)
        await s.commit()
    today = (await a.get("/api/usage/today")).json()
    assert today["limit_message"].startswith("Your organisation has used its daily budget.")
    assert today["remaining_usd"] == "0.000000"


def _ceiling(amount: str) -> str:
    return f"A share can't be more than ${amount}. Zerolag sets your organisation's totals."


async def _set_org_daily(app, user_id: str, cap: Decimal | None) -> None:
    async with app.state.sessionmaker() as s:
        m = await s.scalar(select(OrgMember).where(OrgMember.user_id == user_id))
        (await s.get(Organisation, m.org_id)).daily_cap_usd = cap
        await s.commit()


async def test_one_person_admin_cant_raise_their_own_share_above_the_default(app):
    a = await _person(app, "solo@example.com")
    a_id = await _id(a)
    url = f"/api/organisation/members/{a_id}/share"
    r = await a.put(url, json={"daily_cap_usd": "20.01"})
    assert (r.status_code, r.json()["detail"]) == (400, _ceiling("20.00"))
    async with app.state.sessionmaker() as s:
        assert (await s.get(User, a_id)).daily_cap_usd is None
    r = await a.put(url, json={"daily_cap_usd": "20"})
    assert r.status_code == 200 and r.json()["share_usd"] == "20.00"
    r = await a.put(url, json={"daily_cap_usd": "3"})
    assert r.status_code == 200 and r.json()["share_usd"] == "3.00"
    r = await a.put(url, json={"daily_cap_usd": None})
    assert r.status_code == 200 and r.json()["share_is_default"] is True
    budget = (await a.get("/api/organisation")).json()["budget"]
    assert budget["share_ceiling_usd"] == "20.00"
    await a.aclose()


async def test_with_an_organisation_total_the_ceiling_is_the_total(app, pair):
    a, b = pair
    a_id, b_id = await _id(a), await _id(b)
    await _set_org_daily(app, a_id, Decimal(50))
    url = f"/api/organisation/members/{b_id}/share"
    assert (await a.put(url, json={"daily_cap_usd": "50"})).json()["share_usd"] == "50.00"
    r = await a.put(url, json={"daily_cap_usd": "50.01"})
    assert (r.status_code, r.json()["detail"]) == (400, _ceiling("50.00"))
    assert (await a.get("/api/organisation")).json()["budget"]["share_ceiling_usd"] == "50.00"


async def test_clearing_to_a_default_above_the_total_is_refused(app, pair):
    a, b = pair
    a_id, b_id = await _id(a), await _id(b)
    await _set_org_daily(app, a_id, Decimal(10))
    url = f"/api/organisation/members/{b_id}/share"
    assert (await a.put(url, json={"daily_cap_usd": "4"})).status_code == 200
    r = await a.put(url, json={"daily_cap_usd": None})
    assert (r.status_code, r.json()["detail"]) == (400, _ceiling("10.00"))
    member = next(
        m for m in (await a.get("/api/organisation")).json()["members"] if m["user_id"] == b_id
    )
    assert (member["share_usd"], member["share_ceiling_usd"]) == ("4.00", "10.00")
