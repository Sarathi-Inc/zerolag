"""Level 10 plan 5, Task 1: an organisation's daily and monthly totals, checked after each
person's own limits."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_limits import _event

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.orgs import service
from zerolag.orgs.models import Organisation, OrgMember
from zerolag.outside import tokens as personal_tokens
from zerolag.proxy import tokens
from zerolag.proxy.limits import (
    limit_code,
    limit_refusal,
    org_spent_between,
    org_spent_this_month,
    org_spent_today,
    spend_refusal,
    with_contact,
)

ORG_DAILY = (
    "Your organisation has used its daily budget. It renews at {when}. "
    "An admin of your organisation can ask Zerolag to raise it."
)
ORG_MONTHLY = (
    "Your organisation has used its monthly budget. It renews at {when}. "
    "An admin of your organisation can ask Zerolag to raise it."
)


@pytest_asyncio.fixture
async def db(_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(_engine, expire_on_commit=False)() as s:
        yield s


async def _person(db: AsyncSession, email: str, **caps) -> tuple[User, str]:
    """A person with their own one-person organisation and one model token."""
    user = User(email=email, password_hash="x", **caps)
    db.add(user)
    await db.flush()
    await service.create_personal_org(db, user)
    _, token = await tokens.issue_token(db, user.id, "assistant", "t")
    await db.flush()
    return user, token.id


async def _org_of(db: AsyncSession, user: User) -> Organisation:
    m = await service.membership(db, user.id)
    return await db.get(Organisation, m.org_id)


async def _join(db: AsyncSession, admin: User, person: User) -> None:
    inv = await service.invite(db, admin, person.email, "member")
    await service.accept(db, person, inv.id)
    await db.flush()


async def _two(db: AsyncSession, **org_caps) -> tuple[User, str, User, str, Organisation]:
    a, a_tok = await _person(db, "a@example.com")
    b, b_tok = await _person(db, "b@example.com")
    await _join(db, a, b)
    org = await _org_of(db, a)
    for k, v in org_caps.items():
        setattr(org, k, v)
    await db.flush()
    return a, a_tok, b, b_tok, org


def _prefix(sentence: str) -> str:
    return sentence.split("{when}")[0]


def _suffix(sentence: str) -> str:
    return sentence.split("{when}")[1]


async def test_no_org_total_means_only_shares(db, settings: Settings):
    a, a_tok, b, _b, org = await _two(db)
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    assert org.daily_cap_usd is None and org.monthly_cap_usd is None
    db.add(_event(a.id, a_tok, now, "500"))  # far past any sensible total
    await db.flush()
    assert await limit_refusal(db, b, settings, now) is None
    refusal = await limit_refusal(db, a, settings, now)
    assert refusal is not None and refusal.code == "daily_limit"


async def test_org_total_refuses_every_member(db, settings: Settings):
    a, a_tok, b, _b, _org = await _two(db, daily_cap_usd=Decimal(5))
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    a.daily_cap_usd = Decimal(50)
    db.add(_event(a.id, a_tok, now, "5"))
    await db.flush()
    # B has spent nothing and has a $20 share; the organisation's $5 is used up.
    refusal = await limit_refusal(db, b, settings, now)
    assert refusal is not None and refusal.code == "org_daily_limit"
    assert refusal.sentence.startswith(_prefix(ORG_DAILY))
    assert refusal.sentence.endswith(_suffix(ORG_DAILY))
    assert limit_code(refusal.sentence) == "org_daily_limit"
    assert refusal.resets_at is not None and refusal.resets_at > now
    a_refusal = await limit_refusal(db, a, settings, now)
    assert a_refusal is not None and a_refusal.code == "org_daily_limit"


async def test_person_share_checked_before_org(db, settings: Settings):
    a, a_tok, _b, _bt, _org = await _two(db, daily_cap_usd=Decimal(5))
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    a.daily_cap_usd = Decimal(3)
    db.add(_event(a.id, a_tok, now, "6"))
    await db.flush()
    refusal = await limit_refusal(db, a, settings, now)
    assert refusal is not None and refusal.code == "daily_limit"
    assert refusal.sentence.startswith("You've reached your daily spending limit of $3.00.")


async def test_org_monthly_total(db, settings: Settings):
    a, a_tok, b, b_tok, org = await _two(db, monthly_cap_usd=Decimal(10))
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    a.daily_cap_usd = Decimal(100)
    b.daily_cap_usd = Decimal(100)
    db.add_all([_event(a.id, a_tok, now, "6"), _event(b.id, b_tok, now, "4")])
    await db.flush()
    assert await org_spent_this_month(db, org.id, now) == Decimal(10)
    refusal = await limit_refusal(db, b, settings, now)
    assert refusal is not None and refusal.code == "org_monthly_limit"
    assert refusal.sentence.startswith(_prefix(ORG_MONTHLY))
    assert refusal.sentence.endswith(_suffix(ORG_MONTHLY))
    assert limit_code(refusal.sentence) == "org_monthly_limit"
    # The daily total is checked first.
    org.daily_cap_usd = Decimal(1)
    await db.flush()
    refusal = await limit_refusal(db, b, settings, now)
    assert refusal is not None and refusal.code == "org_daily_limit"


async def test_org_spend_counts_current_members_only(kdb, db, settings: Settings):
    a, a_tok, b, b_tok, org = await _two(db)
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    db.add_all(
        [
            _event(a.id, a_tok, now, "2"),
            _event(b.id, b_tok, now, "3"),
        ]
    )
    await db.flush()
    wide = (now - timedelta(days=1), now + timedelta(days=1))
    assert await org_spent_between(db, org.id, *wide) == Decimal(5)
    await service.remove_member(db, a, b.id)
    await db.flush()
    # The leaver's spend drops out of the old organisation...
    assert await org_spent_between(db, org.id, *wide) == Decimal(2)
    # ...and isn't added to the new one.
    new_org = await _org_of(db, b)
    assert new_org.id != org.id
    assert await org_spent_between(db, new_org.id, *wide) == Decimal(0)


async def test_org_day_uses_org_timezone(db, settings: Settings):
    now = datetime(2027, 1, 10, 1, 0, tzinfo=UTC)  # 06:30 on 10 Jan in Kolkata
    a, a_tok, b, _b, org = await _two(db, daily_cap_usd=Decimal(5))
    a.daily_cap_usd = Decimal(50)
    b.timezone = "Europe/London"
    db.add(_event(a.id, a_tok, datetime(2027, 1, 9, 23, 0, tzinfo=UTC), "5"))  # 04:30 IST
    await db.flush()
    # In UTC that spend was yesterday.
    assert await org_spent_today(db, org.id, now) == Decimal(0)
    assert await limit_refusal(db, b, settings, now) is None
    org.timezone = "Asia/Kolkata"
    await db.flush()
    assert await org_spent_today(db, org.id, now) == Decimal(5)
    refusal = await limit_refusal(db, b, settings, now)
    assert refusal is not None and refusal.code == "org_daily_limit"
    # The organisation's day ends at midnight in Kolkata (18:30 UTC); the time is told in
    # the person's own zone.
    assert refusal.resets_at == datetime(2027, 1, 10, 18, 30, tzinfo=UTC)
    assert "18:30 GMT on 10 Jan" in refusal.sentence


async def test_org_sentence_never_shows_amount(db, settings: Settings):
    a, a_tok, b, _b, org = await _two(db, daily_cap_usd=Decimal(5), monthly_cap_usd=Decimal(5))
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    a.daily_cap_usd = Decimal(50)
    db.add(_event(a.id, a_tok, now, "5"))
    await db.flush()
    daily = await limit_refusal(db, b, settings, now)
    assert daily is not None and "$" not in daily.sentence
    org.daily_cap_usd = None
    await db.flush()
    monthly = await limit_refusal(db, b, settings, now)
    assert monthly is not None and monthly.code == "org_monthly_limit"
    assert "$" not in monthly.sentence
    # The Studio form adds the platform contact, as for the person's own limits.
    contact = settings.model_copy(update={"admin_contact_email": "ops@example.com"})
    shown = with_contact(daily.sentence, daily.code, contact)
    assert shown == f"{daily.sentence} To raise it, contact ops@example.com."


async def test_token_cap_still_inside_share(db, settings: Settings):
    a, _a_tok, _b, _bt, _org = await _two(db, daily_cap_usd=Decimal(100))
    now = datetime.now(UTC)  # after joining: spend before it doesn't count
    pt, _ = await personal_tokens.create(
        db,
        a.id,
        name="Claude Code",
        permissions=["delegate"],
        all_agents=True,
        project_ids=[],
        daily_cap_usd=Decimal("10.00"),
        confirm_risky=True,
        expires_at=now + timedelta(days=30),
    )
    a.daily_cap_usd = Decimal(10)
    _, mt = await tokens.issue_token(
        db, a.id, "assistant_outside", "t", agent_id="agt_1", personal_token_id=pt.id
    )
    db.add(_event(a.id, mt.id, now, "2.5"))
    await db.flush()
    assert await spend_refusal(db, mt, a, settings, now) is None
    # The token's own cap still refuses inside the person's share and the organisation total.
    pt.daily_cap_usd = Decimal("2.00")
    await db.flush()
    refusal = await spend_refusal(db, mt, a, settings, now)
    assert refusal is not None and refusal.code == "token_limit"
    assert refusal.sentence.startswith("This token has reached its daily spending cap of $2.00.")
    # Over the person's share, the person's limit is named first.
    a.daily_cap_usd = Decimal(2)
    await db.flush()
    refusal = await spend_refusal(db, mt, a, settings, now)
    assert refusal is not None and refusal.code == "daily_limit"


async def test_members_of(db):
    """Sanity: the organisation row and its members as the helpers see them."""
    a, _a, b, _b, org = await _two(db)
    ids = set(await db.scalars(select(OrgMember.user_id).where(OrgMember.org_id == org.id)))
    assert ids == {a.id, b.id}


async def test_personal_org_takes_the_persons_timezone(db):
    user = User(email="tz@example.com", password_hash="x", timezone="Asia/Kolkata")
    db.add(user)
    await db.flush()
    org = await service.create_personal_org(db, user)
    assert org.timezone == "Asia/Kolkata"


async def test_second_member_clears_copied_totals(kdb, db, settings: Settings):
    a, a_tok = await _person(db, "a@example.com", daily_cap_usd=Decimal(50))
    org = await _org_of(db, a)
    org.daily_cap_usd = Decimal(12)  # as migration 0082 copied A's caps
    org.monthly_cap_usd = Decimal(100)
    await db.flush()
    b, _b = await _person(db, "b@example.com")
    now = datetime.now(UTC)
    db.add(_event(a.id, a_tok, now, "12"))
    await db.flush()
    await _join(db, a, b)
    await db.refresh(org)
    assert org.daily_cap_usd is None and org.monthly_cap_usd is None
    assert await limit_refusal(db, b, settings, datetime.now(UTC)) is None


async def test_third_member_keeps_totals(kdb, db, settings: Settings):
    a, _a_tok, _b, _bt, org = await _two(db, daily_cap_usd=Decimal(12))
    c, _c = await _person(db, "c@example.com")
    await _join(db, a, c)
    await db.refresh(org)
    assert org.daily_cap_usd == Decimal(12)


_ASK = " An admin of your organisation can ask Zerolag to raise it."
_ORG_SENTENCES = (
    "Your organisation has used its daily budget. It renews at 00:00 UTC on 23 Dec." + _ASK,
    "Your organisation has used its monthly budget. It renews at 00:00 UTC on 1 Jan." + _ASK,
)
_PERSON = "You've reached your daily spending limit of $20.00. It renews at 00:00 UTC on 23 Dec."


def test_rewrites_leave_org_sentences_alone():
    from zerolag.proxy.limits import (
        COEDITOR_LIMIT_MESSAGE,
        OWN_LIMIT_MESSAGE,
        OWNER_LIMIT_MESSAGE,
        for_coeditor,
        for_collaborator,
        for_own_session,
        json_for_collaborator,
        json_for_own_session,
    )

    for fn, replaced in (
        (for_collaborator, OWNER_LIMIT_MESSAGE),
        (for_coeditor, COEDITOR_LIMIT_MESSAGE),
        (for_own_session, OWN_LIMIT_MESSAGE),
    ):
        for sentence in _ORG_SENTENCES:
            assert fn(sentence) == sentence
            assert fn(f"The model call failed (429): {sentence}") == (
                f"The model call failed (429): {sentence}"
            )
        assert fn(_PERSON) == replaced
    for jfn, replaced in (
        (json_for_collaborator, OWNER_LIMIT_MESSAGE),
        (json_for_own_session, OWN_LIMIT_MESSAGE),
    ):
        value = {"error": list(_ORG_SENTENCES), "other": _PERSON}
        assert jfn(value) == {"error": list(_ORG_SENTENCES), "other": replaced}
