"""Level 8 plan 2, Task 7: notices in Zerolag and by email, and a switch to pause
self-improvement."""

import logging
import smtplib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_level8_watch import _agent, _released, _runs, _watches
from test_runtime_deploy import login

from zerolag.accounts.models import User
from zerolag.autonomy import mail, notices, store, watch
from zerolag.autonomy.models import Notice
from zerolag.builder.models import Project
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem

SECRET = "hunter2-very-secret"


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def _smtp(app) -> None:
    app.state.settings = app.state.settings.model_copy(
        update={
            "smtp_host": "smtp.example.com",
            "smtp_from": "zerolag@example.com",
            "smtp_user": "zerolag",
            "smtp_password": SecretStr(SECRET),
        }
    )


class FakeMail:
    def __init__(self, fail: Exception | None = None) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.calls = 0
        self.fail = fail

    async def __call__(self, settings, to: str, subject: str, body: str) -> None:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        self.sent.append((to, subject, body))


def _now() -> datetime:
    return datetime.now(UTC)


async def _notices(app, owner) -> list[Notice]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(Notice).where(Notice.owner_id == owner).order_by(Notice.created_at)
            )
        )


async def _add(app, owner, pid, kind="rolled_back", email=True, title="T", body="B") -> str:
    async with app.state.sessionmaker() as s:
        n = await notices.add(s, owner, pid, kind, title, body, email, settings=app.state.settings)
        await s.commit()
        return n.id


async def _rolled_back(app) -> tuple[str, str]:
    """A rules release rolled back by itself (built, not deployed), with a caller's
    thumbs-down whose words must never reach an email."""
    pid, owner, _b1, _b2 = await _agent(app)
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=6)
    async with app.state.sessionmaker() as s:
        s.add(
            FeedbackItem(
                project_id=pid,
                owner_id=owner,
                source="caller",
                agent_feedback_id="f1",
                run_id=f"v2_{(released + timedelta(minutes=1)).timestamp():.0f}_0",
                rating="down",
                content_ciphertext=fb_store.seal_content(
                    {"correction": "PRIVATE-CORRECTION", "input": "PRIVATE-INPUT"},
                    app.state.settings,
                ),
            )
        )
        await s.commit()
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert w.outcome == "rolled_back"
    return pid, owner


async def test_rollback_notice_is_emailed_when_smtp_is_set(app, monkeypatch):
    _smtp(app)
    fake = FakeMail()
    monkeypatch.setattr(mail, "send", fake)
    pid, owner = await _rolled_back(app)
    (n,) = await _notices(app, owner)
    assert (n.kind, n.email_status) == ("rolled_back", "pending")

    await notices.drain(app, _now())

    async with app.state.sessionmaker() as s:
        email = (await s.get(User, owner)).email
        name = (await s.get(Project, pid)).title
    ((to, subject, body),) = fake.sent
    assert to == email
    assert name in subject and "v1" in subject
    assert name in body and "v1" in body and "v2" in body
    assert f"/agents/{pid}" in body
    assert "PRIVATE" not in body and "PRIVATE" not in subject
    (n,) = await _notices(app, owner)
    assert n.email_status == "sent"
    await notices.drain(app, _now())  # sent once
    assert fake.calls == 1


async def test_without_smtp_notices_stay_in_app(app, monkeypatch):
    fake = FakeMail()
    monkeypatch.setattr(mail, "send", fake)
    _pid, owner = await _rolled_back(app)
    (n,) = await _notices(app, owner)
    assert (n.kind, n.email_status) == ("rolled_back", "none")
    await notices.drain(app, _now())
    assert fake.calls == 0


async def test_failed_email_is_retried_three_times_then_failed(app, monkeypatch, caplog):
    _smtp(app)
    fake = FakeMail(smtplib.SMTPAuthenticationError(535, f"bad password {SECRET}".encode()))
    monkeypatch.setattr(mail, "send", fake)
    c, owner = await login(app)
    await c.aclose()
    await _add(app, owner, None, body="Body")
    t0 = _now()
    caplog.set_level(logging.DEBUG)

    await notices.drain(app, t0)  # 1st try fails
    (n,) = await _notices(app, owner)
    assert (n.email_status, n.email_attempts) == ("pending", 1)
    assert n.next_email_at is not None

    await notices.drain(app, t0 + timedelta(minutes=1))  # not due yet
    assert fake.calls == 1
    await notices.drain(app, t0 + timedelta(minutes=6))  # 2nd try
    assert fake.calls == 2
    await notices.drain(app, t0 + timedelta(minutes=20))  # not due yet
    assert fake.calls == 2
    await notices.drain(app, t0 + timedelta(minutes=40))  # 3rd try
    assert fake.calls == 3
    (n,) = await _notices(app, owner)
    assert (n.email_status, n.email_attempts) == ("failed", 3)
    await notices.drain(app, t0 + timedelta(days=1))
    assert fake.calls == 3  # never again
    assert SECRET not in caplog.text
    assert "Body" not in caplog.text
    assert "SMTPAuthenticationError" in caplog.text


async def test_drain_survives_an_unexpected_error(app, monkeypatch):
    _smtp(app)
    monkeypatch.setattr(mail, "send", FakeMail(RuntimeError("boom")))
    c, owner = await login(app)
    await c.aclose()
    await _add(app, owner, None)
    await notices.drain(app, _now())  # nothing escapes
    (n,) = await _notices(app, owner)
    assert n.email_attempts == 1


async def test_mail_send_uses_starttls_and_login(monkeypatch):
    from zerolag.config import Settings

    seen: list = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            seen.append(("connect", host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ehlo(self):
            seen.append("ehlo")

        def has_extn(self, name):
            return name == "starttls"

        def starttls(self, context=None):
            seen.append("starttls")

        def login(self, user, password):
            seen.append(("login", user, password))

        def send_message(self, msg):
            seen.append(("send", msg["To"], msg["From"], msg["Subject"], msg.get_content()))

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    settings = Settings(
        _env_file=None,
        smtp_host="smtp.example.com",
        smtp_from="z@example.com",
        smtp_user="u",
        smtp_password=SecretStr("p"),
    )
    await mail.send(settings, "a@example.com", "Hello", "Plain body")
    assert seen[0] == ("connect", "smtp.example.com", 587, 20)
    assert "starttls" in seen and ("login", "u", "p") in seen
    assert seen[-1] == ("send", "a@example.com", "z@example.com", "Hello", "Plain body\n")


async def test_mail_refuses_to_log_in_without_starttls(monkeypatch):
    """A server that doesn't offer STARTTLS (or had it stripped) never gets the password."""
    from zerolag.config import Settings

    seen: list = []

    class PlainSMTP:
        def __init__(self, host, port, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ehlo(self):
            seen.append("ehlo")

        def has_extn(self, name):
            return False

        def starttls(self, context=None):
            seen.append("starttls")

        def login(self, user, password):
            seen.append(("login", user, password))

        def send_message(self, msg):
            seen.append("send")

    monkeypatch.setattr(smtplib, "SMTP", PlainSMTP)
    settings = Settings(
        _env_file=None,
        smtp_host="smtp.example.com",
        smtp_from="z@example.com",
        smtp_user="u",
        smtp_password=SecretStr("p"),
    )
    with pytest.raises(smtplib.SMTPNotSupportedError):
        await mail.send(settings, "a@example.com", "Hello", "Plain body")
    assert not any(isinstance(x, tuple) and x[0] == "login" for x in seen)
    assert "send" not in seen
    # a plain relay with no user still sends
    seen.clear()
    await mail.send(settings.model_copy(update={"smtp_user": None}), "a@example.com", "H", "B")
    assert seen[-1] == "send"


async def test_a_newline_in_an_agent_name_never_stops_the_email(app, monkeypatch):
    from email.message import EmailMessage

    _smtp(app)
    sent: list[EmailMessage] = []
    monkeypatch.setattr(mail, "_send", lambda settings, msg: sent.append(msg))
    c, owner = await login(app)
    await c.aclose()
    await _add(app, owner, None, title="Refund\r\n  bot\nrolled  back to v1")
    await notices.drain(app, _now())
    (n,) = await _notices(app, owner)
    assert n.title == "Refund bot rolled back to v1"
    assert n.email_status == "sent"
    assert sent[0]["Subject"] == "Refund bot rolled back to v1"


def test_paused_notice_names_the_learning_tab():
    body = store.PAUSED_BODY.format(name="X", days=14)
    assert "Learning tab" in body and "Autonomy settings" not in body


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_notices_api_lists_and_marks_read(app):
    a, owner_a = await login(app)
    b, owner_b = await login(app)
    first = await _add(app, owner_a, None, kind="watch_report", email=False, title="First")
    second = await _add(app, owner_a, None, title="Second")
    other = await _add(app, owner_b, None, title="Not yours")

    listed = (await a.get("/api/notices")).json()["notices"]
    assert [n["id"] for n in listed] == [second, first]
    assert listed[0]["title"] == "Second" and listed[0]["readAt"] is None
    assert {"id", "kind", "title", "body", "projectId", "createdAt", "readAt"} <= set(listed[0])

    r = await a.post(f"/api/notices/{first}/read", json={})
    assert r.status_code == 200, r.text
    unread = (await a.get("/api/notices?unread=true")).json()["notices"]
    assert [n["id"] for n in unread] == [second]

    assert (await b.post(f"/api/notices/{first}/read", json={})).status_code == 404
    assert (await a.post(f"/api/notices/{other}/read", json={})).status_code == 404

    r = await a.post("/api/notices/read-all", json={})
    assert r.status_code == 200
    assert (await a.get("/api/notices?unread=true")).json()["notices"] == []
    assert len((await b.get("/api/notices?unread=true")).json()["notices"]) == 1
    await a.aclose()
    await b.aclose()


async def test_kill_switch_blocks_improvements_but_not_watching(app):
    clients: list = []
    pid, owner, _b1, _b2 = await _agent(app, clients=clients)
    (c,) = clients
    async with app.state.sessionmaker() as s:
        await store.ensure_row(s, pid, owner)
        await s.commit()
        assert await store.improvements_allowed(s, pid) is True
        await s.commit()

    body = (await c.get("/api/self-improvement")).json()
    assert body == {"paused": False, "emailReady": False}
    r = await c.put("/api/self-improvement", json={"paused": True})
    assert r.status_code == 200 and r.json()["paused"] is True
    async with app.state.sessionmaker() as s:
        assert await store.improvements_allowed(s, pid) is False
        await s.commit()

    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert w.stage == "watching"  # the watch still runs

    await c.put("/api/self-improvement", json={"paused": False})
    async with app.state.sessionmaker() as s:
        assert await store.improvements_allowed(s, pid) is True
        row = await store.ensure_row(s, pid, owner)
        row.mode = "off"
        await s.commit()
        assert await store.improvements_allowed(s, pid) is False
        row = await store.ensure_row(s, pid, owner)
        row.mode, row.paused_after_rollbacks = "earned", True
        await s.commit()
        assert await store.improvements_allowed(s, pid) is False
        await s.commit()
    _smtp(app)
    assert (await c.get("/api/self-improvement")).json()["emailReady"] is True
    await c.aclose()


async def test_resume_clears_paused_after_rollbacks(app):
    clients: list = []
    pid, owner, _b1, _b2 = await _agent(app, clients=clients)
    (c,) = clients
    async with app.state.sessionmaker() as s:
        row = await store.ensure_row(s, pid, owner)
        row.paused_after_rollbacks = True
        await s.commit()
    assert (await c.get(f"/api/projects/{pid}/autonomy")).json()["pausedAfterRollbacks"] is True
    r = await c.put(f"/api/projects/{pid}/autonomy", json={"resume": True})
    assert r.status_code == 200, r.text
    assert r.json()["pausedAfterRollbacks"] is False
    async with app.state.sessionmaker() as s:
        assert await store.improvements_allowed(s, pid) is True
        await s.commit()
    await c.aclose()


async def test_autonomy_shows_the_open_watch(app):
    clients: list = []
    pid, owner, _b1, _b2 = await _agent(app, clients=clients)
    (c,) = clients
    assert (await c.get(f"/api/projects/{pid}/autonomy")).json()["watch"] is None
    released = _now() - timedelta(hours=2)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 7)
    await watch.advance(app, pid, _now())
    w = (await c.get(f"/api/projects/{pid}/autonomy")).json()["watch"]
    assert w["version"] == 2 and w["previous"] == 1
    assert (w["kind"], w["stage"], w["runs"], w["runsNeeded"]) == ("rules", "watching", 7, 30)
    assert w["shadow"] == {"done": 0, "of": 3} and w["canary"] == {"done": 0, "of": 5}
    assert w["startedAt"].endswith("Z")
    await c.aclose()


async def test_home_needs_you_shows_a_rollback(app):
    c, owner = await login(app)
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="Mailer", prompt="x")
        s.add(p)
        await s.commit()
        pid = p.id
    nid = await _add(app, owner, pid, title="Mailer rolled back to v1", body="Went back.")
    report = await _add(app, owner, pid, kind="watch_report", email=False, title="v2 looks fine")
    body = (await c.get("/api/home")).json()
    (need,) = [n for n in body["needs"] if n["kind"] == "notice"]
    assert need["notice_id"] == nid
    assert (need["notice_kind"], need["agent_id"], need["agent_name"]) == (
        "rolled_back",
        pid,
        "Mailer",
    )
    assert need["title"] == "Mailer rolled back to v1" and need["body"] == "Went back."
    feed = [f for f in body["feed"] if f["kind"] == "notice"]
    assert [(f["notice_id"], f["title"], f["agent_name"]) for f in feed] == [
        (report, "v2 looks fine", "Mailer")
    ]
    await c.post(f"/api/notices/{nid}/read", json={})
    body = (await c.get("/api/home")).json()
    assert [n for n in body["needs"] if n["kind"] == "notice"] == []
    await c.aclose()
