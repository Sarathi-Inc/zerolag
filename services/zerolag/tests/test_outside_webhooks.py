"""Outside access, Task 8: signed webhooks to an outside task's caller, sent by the minute
tick `outside.webhooks`, pinned to the checked address, never following a redirect."""

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_outside_tasks import _outside

from zerolag.assistant import runtime as jobs
from zerolag.config import Settings
from zerolag.employees.models import Employee
from zerolag.outside import keys
from zerolag.outside import tasks as ot
from zerolag.outside import webhooks as wh
from zerolag.outside.models import EmployeeTask, WebhookDelivery

# The vector is the task template's (templates/task/tests/test_webhooks.py), from the
# Standard Webhooks repository.
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
MSG_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
TIMESTAMP = 1614265330
PAYLOAD = b'{"test": 2432232314}'
EXPECTED = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="

HOOK = "https://hooks.example.com/zerolag"
PUBLIC = "93.184.216.34"
T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def public(host):
    return [PUBLIC]


class Receiver:
    """A fake destination: answers `statuses` in turn (the last one repeats)."""

    def __init__(self, *statuses: int, delay: float = 0.0) -> None:
        self.statuses = list(statuses)
        self.delay = delay
        self.seen: list[httpx.Request] = []

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        headers = (
            {"location": "https://other.example.com/elsewhere"} if status in (301, 302) else {}
        )
        return httpx.Response(status, headers=headers)

    def factory(self):
        return lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(self.handler), trust_env=False
        )


async def _ended_task(app, *, status: str = "succeeded"):
    """An outside employee with a webhook task that has just ended (its delivery queued)."""
    employee, key = await _outside(app)
    async with app.state.sessionmaker() as db:
        task = EmployeeTask(
            employee_id=employee.id,
            owner_id=employee.owner_id,
            key_id=key.id,
            status="running",
            input_json=jobs.seal({"input": "x", "data": None}, app.state.settings),
            webhook_url=HOOK,
        )
        db.add(task)
        await db.flush()
        task.result_json = jobs.seal(
            {"result": {"text": "Done.", "data": None}, "error": None}, app.state.settings
        )
        await ot._set_status(db, task, status, None)
        await db.commit()
    return employee, task


async def _ended_task_for(app, employee):
    async with app.state.sessionmaker() as db:
        key_id = await db.scalar(select(EmployeeTask.key_id).limit(1))
        task = EmployeeTask(
            employee_id=employee.id,
            owner_id=employee.owner_id,
            key_id=key_id,
            status="running",
            input_json=jobs.seal({"input": "y", "data": None}, app.state.settings),
            webhook_url=HOOK,
        )
        db.add(task)
        await db.flush()
        await ot._set_status(db, task, "succeeded", None)
        await db.commit()
    return employee, task


async def _rows(app, task_id: str) -> list[WebhookDelivery]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(WebhookDelivery)
                    .where(WebhookDelivery.task_id == task_id)
                    .order_by(WebhookDelivery.event.desc())
                )
            ).all()
        )


async def _secret(app, employee_id: str) -> str:
    async with app.state.sessionmaker() as db:
        sealed = await db.scalar(select(Employee.webhook_secret).where(Employee.id == employee_id))
    return jobs.unseal(sealed, app.state.settings)


async def _due(app, task_id: str, when: datetime) -> None:
    """Make the task's deliveries due at `when` (rows are created at the real time)."""
    async with app.state.sessionmaker() as db:
        for row in (
            await db.scalars(select(WebhookDelivery).where(WebhookDelivery.task_id == task_id))
        ).all():
            row.next_attempt_at = when
        await db.commit()


# --- signing and addresses ---------------------------------------------------------------------


def test_signature_matches_the_task_template():
    assert wh.sign(SECRET, MSG_ID, TIMESTAMP, PAYLOAD) == EXPECTED


def test_new_webhook_secrets_sign():
    secret = keys.new_webhook_secret()
    assert secret.startswith("whsec_")
    assert wh.sign(secret, MSG_ID, TIMESTAMP, PAYLOAD).startswith("v1,")
    raw = secret.removeprefix("whsec_")
    assert base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)


def test_private_and_http_urls_are_refused():
    for bad in (
        "http://hooks.example.com/x",
        "https://127.0.0.1/x",
        "https://10.0.0.5/x",
        "https://169.254.169.254/latest",
        "https://[::1]/x",
        "https://hooks.example.com:8443/x",
        "https://user:pw@hooks.example.com/x",
        "https://printer.local/x",
        "https://hooks.example.com/" + "x" * 2000,
    ):
        with pytest.raises(wh.BadWebhookUrl):
            wh.check_url(bad)
    assert wh.check_url(HOOK) == HOOK


# --- delivery ------------------------------------------------------------------------------------


async def test_an_ended_task_is_delivered_once_signed(app):
    employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    server = Receiver(200)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert len(server.seen) == 1
    request = server.seen[0]
    [row] = await _rows(app, task.id)
    assert row.delivered_at is not None and row.attempts == 1 and row.gave_up_at is None
    # pinned to the checked address, the host name as Host and SNI
    assert request.url.host == PUBLIC and request.url.path == "/zerolag"
    assert request.headers["host"] == "hooks.example.com"
    assert request.extensions["sni_hostname"] == "hooks.example.com"
    assert request.headers["content-type"] == "application/json"
    # signed as Standard Webhooks, the delivery's id as the message id
    assert request.headers["webhook-id"] == row.id
    stamp = int(request.headers["webhook-timestamp"])
    secret = await _secret(app, employee.id)
    assert request.headers["webhook-signature"] == wh.sign(secret, row.id, stamp, request.content)
    body = json.loads(request.content)
    assert body["type"] == "task.ended"
    async with app.state.sessionmaker() as db:
        fresh = await db.get(EmployeeTask, task.id)
    assert body["task"] == await ot.view(app, fresh)
    assert body["task"]["status"] == "succeeded"
    assert body["task"]["result"] == {"text": "Done.", "data": None}
    base = app.state.settings.public_base_url.rstrip("/")
    assert body["result_url"] == f"{base}/employees/{employee.slug}/v1/tasks/{task.id}"
    # sent once: later ticks send nothing
    await wh.deliver_due(
        app, T0 + timedelta(days=2), resolver=public, client_factory=server.factory()
    )
    assert len(server.seen) == 1


async def test_failures_back_off_and_give_up_after_seven(app):
    _employee, task = await _ended_task(app, status="failed")
    await _due(app, task.id, T0)
    server = Receiver(500)
    now = T0
    for attempt, wait in enumerate(wh.BACKOFF_S, start=1):
        await wh.deliver_due(app, now, resolver=public, client_factory=server.factory())
        [row] = await _rows(app, task.id)
        assert row.attempts == attempt and row.delivered_at is None and row.gave_up_at is None
        assert row.next_attempt_at == now + timedelta(seconds=wait)
        # not due yet: nothing is sent
        await wh.deliver_due(
            app, now + timedelta(seconds=wait - 1), resolver=public, client_factory=server.factory()
        )
        assert len(server.seen) == attempt
        now += timedelta(seconds=wait)
    await wh.deliver_due(app, now, resolver=public, client_factory=server.factory())
    [row] = await _rows(app, task.id)
    assert row.attempts == wh.ATTEMPTS == 7 and row.gave_up_at is not None
    assert row.delivered_at is None
    await wh.deliver_due(
        app, now + timedelta(days=9), resolver=public, client_factory=server.factory()
    )
    assert len(server.seen) == 7


async def test_a_redirect_is_not_followed(app):
    _employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    server = Receiver(302)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert len(server.seen) == 1 and server.seen[0].url.host == PUBLIC
    [row] = await _rows(app, task.id)
    assert row.delivered_at is None and row.attempts == 1
    assert row.next_attempt_at == T0 + timedelta(seconds=wh.BACKOFF_S[0])


async def test_a_host_resolving_to_a_private_address_is_never_contacted(app):
    _employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    server = Receiver(200)
    for private in ("10.0.0.5", "127.0.0.1", "169.254.169.254"):
        await wh.deliver_due(
            app,
            T0 + timedelta(days=1),
            resolver=lambda h, ip=private: [PUBLIC, ip],
            client_factory=server.factory(),
        )
        await _due(app, task.id, T0)
    assert server.seen == []
    [row] = await _rows(app, task.id)
    assert row.delivered_at is None and row.attempts == 3


async def test_waiting_is_sent_once_even_after_two_approvals(app):
    employee, key = await _outside(app)
    async with app.state.sessionmaker() as db:
        task = EmployeeTask(
            employee_id=employee.id,
            owner_id=employee.owner_id,
            key_id=key.id,
            status="running",
            input_json=jobs.seal({"input": "x", "data": None}, app.state.settings),
            webhook_url=HOOK,
        )
        db.add(task)
        await db.flush()
        for status in ("waiting", "running", "waiting"):
            await ot._set_status(db, task, status, None)
        await db.commit()
    await _due(app, task.id, T0)
    server = Receiver(200)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    async with app.state.sessionmaker() as db:
        row = await db.get(EmployeeTask, task.id)
        await ot._set_status(db, row, "running", None)
        await ot._set_status(db, row, "waiting", None)
        await db.commit()
    await _due(app, task.id, T0)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert [json.loads(r.content)["type"] for r in server.seen] == ["task.waiting"]
    body = json.loads(server.seen[0].content)
    assert body["task"]["status"] == "waiting" and body["task"]["waiting_for"] == "approval"


async def test_two_ticks_at_once_send_a_delivery_once(app):
    _employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    server = Receiver(200, delay=0.2)
    await asyncio.gather(
        *(
            wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
            for _ in range(3)
        )
    )
    assert len(server.seen) == 1
    [row] = await _rows(app, task.id)
    assert row.delivered_at is not None and row.attempts == 1


async def test_no_secret_or_access_off_gives_up_without_sending(app):
    employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    async with app.state.sessionmaker() as db:
        (await db.get(Employee, employee.id)).webhook_secret = None
        await db.commit()
    server = Receiver(200)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    [row] = await _rows(app, task.id)
    assert row.gave_up_at is not None and row.delivered_at is None

    async with app.state.sessionmaker() as db:
        (await db.get(Employee, employee.id)).outside_enabled = False
        db.add(WebhookDelivery(task_id=task.id, event="waiting", next_attempt_at=T0))
        await db.commit()
    # access off (the secret restored): still given up, never sent
    async with app.state.sessionmaker() as db:
        (await db.get(Employee, employee.id)).webhook_secret = jobs.seal(
            keys.new_webhook_secret(), app.state.settings
        )
        await db.commit()
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert server.seen == []
    assert all(r.gave_up_at is not None for r in await _rows(app, task.id))


async def test_a_revoked_keys_delivery_gives_up_without_sending(app):
    employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    async with app.state.sessionmaker() as db:
        await keys.revoke_key(
            db, employee.owner_id, employee.project_id, task.key_id, app.state.settings
        )
        await db.commit()
    server = Receiver(200)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert server.seen == []
    [row] = await _rows(app, task.id)
    assert row.gave_up_at is not None and row.delivered_at is None and row.attempts == 0


async def test_a_secret_that_wont_unseal_gives_up_without_sending(app):
    employee, task = await _ended_task(app)
    await _due(app, task.id, T0)
    async with app.state.sessionmaker() as db:
        (await db.get(Employee, employee.id)).webhook_secret = "not a sealed value"
        await db.commit()
    server = Receiver(200)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert server.seen == []
    [row] = await _rows(app, task.id)
    assert row.gave_up_at is not None and row.delivered_at is None and row.attempts == 0
    # a secret that unseals but isn't base64 gives up too
    _employee2, task2 = await _ended_task_for(app, employee)
    async with app.state.sessionmaker() as db:
        (await db.get(Employee, employee.id)).webhook_secret = jobs.seal(
            "whsec_not base64!", app.state.settings
        )
        await db.commit()
    await _due(app, task2.id, T0)
    await wh.deliver_due(app, T0, resolver=public, client_factory=server.factory())
    assert server.seen == []
    [row] = await _rows(app, task2.id)
    assert row.gave_up_at is not None and row.attempts == 0


async def test_a_send_that_raises_counts_and_gives_up_after_seven(app, monkeypatch):
    _employee, task = await _ended_task(app)
    await _due(app, task.id, T0)

    async def broken(app_, task_):
        raise RuntimeError("view failed")

    monkeypatch.setattr(ot, "view", broken)
    server = Receiver(200)
    now = T0
    for attempt, wait in enumerate(wh.BACKOFF_S, start=1):
        await wh.deliver_due(app, now, resolver=public, client_factory=server.factory())
        [row] = await _rows(app, task.id)
        assert row.attempts == attempt and row.gave_up_at is None
        assert row.next_attempt_at == now + timedelta(seconds=wait)
        now += timedelta(seconds=wait)
    await wh.deliver_due(app, now, resolver=public, client_factory=server.factory())
    [row] = await _rows(app, task.id)
    assert row.attempts == 7 and row.gave_up_at is not None and row.delivered_at is None
    assert server.seen == []


def test_the_tick_is_registered():
    assert jobs._TICKS[wh.TICK] == ("* * * * *", wh.deliver_due)
