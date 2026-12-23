"""Signed webhooks inside Zerolag: a port of `templates/task/tests/test_webhooks.py`. Standard
Webhooks signing and verifying, the destination checks, and delivery with retries
(`workflows.deliver_webhook`) of research tasks run in-process on Zerolag's DBOS
(`make_native_task_agent`).

The template's `test_secret_required_for_webhook_tasks` (the task API's 400) and
`test_malformed_webhook_secret_fails_at_startup` (the container's settings) belong to the task
API and the deploy (Tasks 7 and 9). Added: Review Focus 5 (a private address or a redirect is
refused exactly as the template does), an API restart during a delivery, a secret that is
missing, malformed or unreadable, and ending idempotency (a stop between a task's terminal
status and its `status:end` event).
"""

import asyncio
import base64
import itertools
import json
import logging
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from dbos import DBOS

from agents.task.conftest import make_project, new_task, store_for
from agents.task.native_agent import make_native_task_agent
from agents.task.test_research import _gapless, finish, search
from zerolag.agents.task import durable, messages, webhooks, workflows
from zerolag.agents.task.store import TaskStore
from zerolag.assistant import runtime as jobs

# The vector is from the Standard Webhooks repository, libraries/python/tests/test_webhooks.py
# (`test_sign_function`).
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
MSG_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
TIMESTAMP = 1614265330
PAYLOAD = b'{"test": 2432232314}'
EXPECTED = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
HOOK = "https://hooks.example.com/hook"
PUBLIC = "93.184.216.34"
DELIVER = "agents.task.deliver_webhook"


def receiver(statuses, seen):
    """A client factory whose server answers `statuses` in turn (the last one repeats)."""
    answers = iter(statuses)
    last = [statuses[-1]]

    def handler(request):
        seen.append(request)
        return httpx.Response(
            next(answers, last[0]),
            headers={"location": "https://other.example.com/elsewhere"}
            if last[0] in (301, 302)
            else {},
        )

    return lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)


@pytest.fixture
def instrument(monkeypatch):
    """Point deliveries at a fake receiver and DNS, and record the retries' waits."""

    def go(factory, resolver=None):
        sleeps = []

        async def sleeper(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr(durable, "sleeper", sleeper)
        monkeypatch.setattr(workflows, "webhook_client", factory)
        monkeypatch.setattr(workflows, "webhook_resolver", resolver or (lambda h: [PUBLIC]))
        return sleeps

    return go


async def deliveries(store: TaskStore, task_id, count, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = await store.deliveries(task_id)
        if len(rows) >= count:
            await asyncio.sleep(0.2)  # a late extra one would show
            return await store.deliveries(task_id)
        await asyncio.sleep(0.05)
    raise AssertionError(f"only {len(await store.deliveries(task_id))} deliveries")


async def _workflow_status(wid):
    status = await DBOS.get_workflow_status_async(wid)
    return status.status if status else None


async def _until_status(wid, wanted, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await _workflow_status(wid) == wanted:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{wid} is {await _workflow_status(wid)}, not {wanted}")


# ---- signing and destinations


def test_registered_as_the_webhook_workflow():
    assert durable.WEBHOOK_WORKFLOW == DELIVER
    assert durable.workflow_name(workflows.deliver_webhook) == DELIVER
    assert DELIVER in jobs._WORKFLOWS
    assert "agents.task.webhook_attempt" in jobs._EXTRA_STEPS


def test_constants_are_the_templates():
    assert webhooks.BACKOFF_S == (30, 120, 600, 3600, 21600, 86400)
    assert webhooks.BACKOFF_S == durable.WEBHOOK_BACKOFF_S
    assert webhooks.ATTEMPTS == 7
    assert webhooks.TIMEOUT_S == 10.0 and webhooks.PREFIX == "whsec_"


def test_sign_matches_standard_webhooks_vector():
    assert webhooks.sign(SECRET, MSG_ID, TIMESTAMP, PAYLOAD) == EXPECTED


def test_verify_rejects_old_timestamp():
    w = webhooks
    headers = {
        "webhook-id": MSG_ID,
        "webhook-timestamp": str(TIMESTAMP),
        "webhook-signature": EXPECTED,
    }
    assert w.verify(SECRET, headers, PAYLOAD, now=TIMESTAMP + 299)
    assert not w.verify(SECRET, headers, PAYLOAD, now=TIMESTAMP + 301)
    assert not w.verify(SECRET, headers, PAYLOAD, now=TIMESTAMP - 301)
    assert not w.verify(SECRET, headers, PAYLOAD + b" ", now=TIMESTAMP)
    assert not w.verify(SECRET, {}, PAYLOAD, now=TIMESTAMP)


def test_verify_accepts_rotated_secret_list():
    w = webhooks
    old = "whsec_" + base64.b64encode(b"an older secret").decode()
    headers = {
        "Webhook-Id": MSG_ID,
        "Webhook-Timestamp": str(TIMESTAMP),
        "Webhook-Signature": f"{w.sign(old, MSG_ID, TIMESTAMP, PAYLOAD)} {EXPECTED}",
    }
    assert w.verify([SECRET], headers, PAYLOAD, now=TIMESTAMP)
    assert w.verify([old], headers, PAYLOAD, now=TIMESTAMP)
    assert w.verify([old, SECRET], headers, PAYLOAD, now=TIMESTAMP)
    assert not w.verify(
        ["whsec_" + base64.b64encode(b"x").decode()], headers, PAYLOAD, now=TIMESTAMP
    )


async def test_https_only_and_public_only():
    w = webhooks
    for url in (
        "http://hooks.example.com/x",
        "https://127.0.0.1/x",
        "https://10.0.0.5/x",
        "https://hooks.example.com:8443/x",
    ):
        with pytest.raises(w.BadWebhookUrl) as e:
            await w.check_destination(url, lambda host: [PUBLIC])
        assert str(e.value) == messages.BAD_WEBHOOK_URL
    with pytest.raises(w.BadWebhookUrl) as e:
        await w.check_destination(HOOK, lambda host: ["10.0.0.5"])
    assert str(e.value) == messages.BAD_WEBHOOK_URL
    assert await w.check_destination(HOOK, lambda host: [PUBLIC]) == HOOK


async def test_post_refuses_private_and_follows_no_redirect():
    """Review Focus 5, at the `post` level: a private answer (or literal), plain http or
    another port send nothing; a redirect is returned as it is, never followed."""
    seen = []
    factory = receiver([302], seen)
    for url, resolver in (
        (HOOK, lambda h: ["10.0.0.5"]),
        (HOOK, lambda h: [PUBLIC, "169.254.169.254"]),  # one private answer is enough
        ("https://10.0.0.5/hook", lambda h: [PUBLIC]),
        ("https://[::1]/hook", lambda h: [PUBLIC]),
        ("http://hooks.example.com/hook", lambda h: [PUBLIC]),
        ("https://hooks.example.com:8443/hook", lambda h: [PUBLIC]),
        ("https://localhost/hook", lambda h: [PUBLIC]),
    ):
        sent = await webhooks.post(url, b"{}", {}, resolver=resolver, client_factory=factory)
        assert sent == webhooks.Sent(None, False), url
    assert seen == []
    sent = await webhooks.post(HOOK, b"{}", {}, resolver=lambda h: [PUBLIC], client_factory=factory)
    assert sent == webhooks.Sent(302, True)
    assert [str(r.url) for r in seen] == [f"https://{PUBLIC}/hook"]  # pinned, not followed


# ---- delivery


@pytest.mark.parametrize("env", ["check", "deployed"])
async def test_delivery_retries_then_succeeds(running, instrument, env):
    async with make_native_task_agent(
        running, [finish("# Done")], env=env, webhook_secret=SECRET
    ) as a:
        seen = []
        sleeps = instrument(receiver([500, 500, 200], seen))
        task_id = await a.start(webhook_url=HOOK)
        rows = await deliveries(a.store, task_id, 3)
        assert [r.status_code for r in rows] == [500, 500, 200]
        assert [r.attempt for r in rows] == [1, 2, 3]
        assert {r.webhook_id for r in rows} == {f"{task_id}:succeeded"}
        assert {r.event for r in rows} == {"succeeded"}
        assert rows[-1].next_at is None and rows[0].next_at is not None
        assert sleeps == [30, 120]
        assert len(seen) == 3
        request = seen[-1]
        assert request.method == "POST" and request.url.host == PUBLIC  # pinned to the answer
        assert request.headers["host"] == "hooks.example.com"
        assert request.extensions["sni_hostname"] == "hooks.example.com"  # verified as the name
        assert request.url.path == "/hook"
        assert request.headers["webhook-id"] == f"{task_id}:succeeded"
        assert request.headers["user-agent"] == "Zerolag-Webhooks/1.0"
        assert webhooks.verify(SECRET, request.headers, request.content)
        body = json.loads(request.content)
        assert body["type"] == "task.succeeded"
        assert body["task"]["id"] == task_id and body["task"]["status"] == "succeeded"
        assert set(body["task"]) == {"id", "status", "usage", "error"}
        path = f"/v1/tasks/{task_id}"
        if env == "check":
            assert body["result_url"] == path  # no public URL
        else:
            ctx = await durable.task_ctx(running, task_id)
            assert ctx.public_url and body["result_url"] == ctx.public_url + path
        await _until_status(f"{task_id}:webhook:succeeded", "SUCCESS")


async def test_gives_up_after_seven_attempts(running, instrument):
    async with make_native_task_agent(running, [finish()], webhook_secret=SECRET) as a:
        sleeps = instrument(receiver([503], []))
        task_id = await a.start(webhook_url=HOOK)
        rows = await deliveries(a.store, task_id, 7)
        assert len(rows) == 7 and sleeps == [30, 120, 600, 3600, 21600, 86400]
        assert rows[-1].next_at is None and rows[0].next_at is not None
        await _until_status(f"{task_id}:webhook:succeeded", "SUCCESS")


async def test_redirect_not_followed(running, instrument):
    async with make_native_task_agent(running, [finish()], webhook_secret=SECRET) as a:
        seen = []
        instrument(receiver([302], seen))
        task_id = await a.start(webhook_url=HOOK)
        rows = await deliveries(a.store, task_id, 7)
        assert {r.status_code for r in rows} == {302}
        assert {r.url.path for r in seen} == {"/hook"} and len(seen) == 7


async def test_private_address_and_redirect_refused(running, instrument):
    """Review Focus 5: a destination that resolves to a private address is refused at every
    attempt (nothing is sent, each attempt is recorded with no status, and it keeps trying
    for its 7 attempts as the template does); a redirect is recorded and never followed."""
    async with make_native_task_agent(running, [finish(), finish()], webhook_secret=SECRET) as a:
        seen = []
        instrument(receiver([302], seen), resolver=lambda host: ["10.0.0.5"])
        private = await a.start(webhook_url=HOOK)
        rows = await deliveries(a.store, private, 7)
        assert [r.status_code for r in rows] == [None] * 7
        assert seen == []
        instrument(receiver([302], seen))
        redirected = await a.start(webhook_url=HOOK)
        rows = await deliveries(a.store, redirected, 7)
        assert {r.status_code for r in rows} == {302}
        assert {(r.url.host, r.url.path) for r in seen} == {(PUBLIC, "/hook")}


async def test_rebinding_checked_each_attempt(running, instrument):
    async with make_native_task_agent(running, [finish()], webhook_secret=SECRET) as a:
        seen = []
        # attempt 1: public; attempt 2: private; later: public again (the template's first
        # answer was the task API's check at creation, which isn't part of this port yet)
        answers = itertools.chain([PUBLIC, "10.0.0.5"], itertools.repeat(PUBLIC))
        instrument(receiver([500, 200], seen), resolver=lambda host: [next(answers)])
        task_id = await a.start(webhook_url=HOOK)
        rows = await deliveries(a.store, task_id, 3)
        assert [r.status_code for r in rows] == [500, None, 200]
        assert len(seen) == 2  # attempt 2 sent nothing


async def test_one_delivery_per_ending_even_when_cancelled_twice(running, instrument):
    slow = {**search("a"), "delay": 3}
    async with make_native_task_agent(running, [slow, "never asked"], webhook_secret=SECRET) as a:
        seen = []
        instrument(receiver([200], seen))
        task_id = await a.start(webhook_url=HOOK)
        for _ in range(2):  # what the task API's cancel does (Task 7)
            task = await a.store.get(task_id)
            await durable.end_outside(running, task, "cancelled", messages.CANCELLED)
            await durable.cancel(running, task_id)
            assert (await a.store.get(task_id)).status == "cancelled"
        rows = await deliveries(a.store, task_id, 1)
        assert [(r.webhook_id, r.status_code) for r in rows] == [(f"{task_id}:cancelled", 200)]
        assert json.loads(seen[0].content)["type"] == "task.cancelled"
        assert json.loads(seen[0].content)["task"]["error"] == messages.CANCELLED


async def test_no_delivery_without_webhook_url(running, instrument):
    async with make_native_task_agent(running, [finish()], webhook_secret=SECRET) as a:
        seen = []
        instrument(receiver([200], seen))
        task = await a.finished(await a.start())
        await asyncio.sleep(0.3)
        assert seen == [] and await a.store.deliveries(task.id) == []
        assert await _workflow_status(f"{task.id}:webhook:succeeded") is None


async def test_no_secret_sends_nothing(running, instrument):
    """Without a webhook secret (the task API refuses such a task: Task 7) nothing can be
    signed, so nothing is sent or recorded: the delivery ends `gone`."""
    async with make_native_task_agent(running, [finish()]) as a:
        seen = []
        instrument(receiver([200], seen))
        task_id = await a.start(webhook_url=HOOK)
        await _until_status(f"{task_id}:webhook:succeeded", "SUCCESS")
        handle = await DBOS.retrieve_workflow_async(f"{task_id}:webhook:succeeded")
        assert await handle.get_result() == "gone"
        assert seen == [] and await a.store.deliveries(task_id) == []


async def test_malformed_secret_records_one_attempt(running, instrument):
    """A secret that isn't base64 can't sign: one attempt is recorded (no status) and the
    delivery ends `gone`, as in the template."""
    async with make_native_task_agent(running, [finish()], webhook_secret="whsec_#$%^") as a:
        seen = []
        instrument(receiver([200], seen))
        task_id = await a.start(webhook_url=HOOK)
        await _until_status(f"{task_id}:webhook:succeeded", "SUCCESS")
        rows = await a.store.deliveries(task_id)
        assert [(r.attempt, r.status_code, r.next_at) for r in rows] == [(1, None, None)]
        assert seen == []


async def test_unreadable_secret_ends_gone_and_never_leaks(running, instrument, caplog):
    """A sealed secret that won't open (the secret key changed after the task ended):
    nothing is sent, the delivery ends `gone`, and neither the seal nor anything secret
    reaches the logs."""
    from sqlalchemy import update

    from zerolag.runtime.models import AgentRuntime

    async with make_native_task_agent(
        running, [finish()], env="deployed", webhook_secret=SECRET
    ) as a:
        task = await new_task(a.store, "q", webhook_url=HOOK)
        await a.store.set_status(task.id, "succeeded")
        async with running.state.sessionmaker.begin() as db:
            await db.execute(
                update(AgentRuntime)
                .where(AgentRuntime.project_id == a.scope.project_id)
                .values(webhook_secret_sealed="not a seal")
            )
        seen = []
        instrument(receiver([200], seen))
        caplog.set_level(logging.DEBUG)
        ctx = await workflows.store_context(running, task.id)  # the seal isn't read
        await durable.start_webhook(running, ctx, task.id, "succeeded")
        wid = f"{task.id}:webhook:succeeded"
        await _until_status(wid, "SUCCESS")
        assert await (await DBOS.retrieve_workflow_async(wid)).get_result() == "gone"
        assert seen == []
        assert "not a seal" not in caplog.text and SECRET not in caplog.text


async def test_secret_never_in_the_journal_events_or_logs(running, instrument, caplog):
    async with make_native_task_agent(
        running, [finish()], env="deployed", webhook_secret=SECRET
    ) as a:
        seen = []
        instrument(receiver([200], seen))
        caplog.set_level(logging.DEBUG)
        task_id = await a.start(webhook_url=HOOK)
        await deliveries(a.store, task_id, 1)
        wid = f"{task_id}:webhook:succeeded"
        await _until_status(wid, "SUCCESS")
        raw = SECRET.removeprefix("whsec_")
        steps = await DBOS.list_workflow_steps_async(wid)
        status = await DBOS.get_workflow_status_async(wid)
        journal = json.dumps([steps, status.input, status.output], default=str)
        assert raw not in journal
        events = json.dumps([e.data for e in await a.store.events_after(task_id, 0)])
        rows = json.dumps([vars(r) for r in await a.store.deliveries(task_id)], default=str)
        for text in (events, rows, caplog.text):
            assert raw not in text


async def test_restart_during_delivery_no_double_send(running, instrument, monkeypatch):
    """Review Focus 1: an API restart while a delivery waits between attempts. The attempt
    already recorded is not sent again: the workflow resumes after it (same workflow, same
    webhook-id) and only the next attempt goes out."""
    async with make_native_task_agent(running, [finish()], webhook_secret=SECRET) as a:
        seen = []
        instrument(receiver([500, 200], seen))
        waiting = asyncio.Event()
        release = asyncio.Event()

        async def sleeper(seconds):  # the wait after attempt 1 lasts until the restart
            waiting.set()
            await release.wait()

        monkeypatch.setattr(durable, "sleeper", sleeper)
        task_id = await a.start(webhook_url=HOOK)
        await asyncio.wait_for(waiting.wait(), 20)
        assert [r.status_code for r in await a.store.deliveries(task_id)] == [500]
        assert len(seen) == 1
        await jobs.shutdown()  # the API stops mid-wait
        release.set()

        async def instant(seconds):
            return None

        monkeypatch.setattr(durable, "sleeper", instant)
        await jobs.launch(running)
        await durable.recover(running)
        rows = await deliveries(a.store, task_id, 2)
        wid = f"{task_id}:webhook:succeeded"
        await _until_status(wid, "SUCCESS")
        assert [(r.attempt, r.status_code) for r in rows] == [(1, 500), (2, 200)]
        assert len(seen) == 2  # attempt 1 was not sent a second time
        assert {r.headers["webhook-id"] for r in seen} == {f"{task_id}:succeeded"}
        assert all(webhooks.verify(SECRET, r.headers, r.content) for r in seen)


# ---- ending idempotency: a stop between the terminal status and `status:end`


async def test_a_stop_between_status_and_end_event_is_finished_on_rerun(
    running, instrument, monkeypatch
):
    """The API stops after `_end` set the final status but before its `status:end` event:
    DBOS runs the step again, which finds the task ended, writes the missing event (same
    data) and starts the webhook, once."""
    async with make_native_task_agent(running, [finish("# Done")], webhook_secret=SECRET) as a:
        seen = []
        instrument(receiver([200], seen))
        cut = asyncio.Event()
        real = TaskStore.append_event

        async def append_event(self, task_id, type, data, *, key=None):
            if key == "status:end" and not cut.is_set():
                cut.set()
                await asyncio.Event().wait()  # cut off here by the shutdown
            return await real(self, task_id, type, data, key=key)

        monkeypatch.setattr(TaskStore, "append_event", append_event)
        task_id = await a.start(webhook_url=HOOK)
        await asyncio.wait_for(cut.wait(), 20)
        assert (await a.store.get(task_id)).status == "succeeded"
        assert await a.store.event_seq(task_id, "status:end") is None
        await jobs.shutdown()
        await jobs.launch(running)  # DBOS resumes the workflow; no `recover` pass
        task = await a.finished(task_id)
        assert task.status == "succeeded" and task.result == "# Done"
        events = await a.events(task_id)
        _gapless(events)
        ends = [e for e in events if e.key == "status:end"]
        assert [e.data for e in ends] == [{"status": "succeeded"}]
        assert events[-1].key == "status:end"
        rows = await deliveries(a.store, task_id, 1)
        assert [(r.webhook_id, r.status_code) for r in rows] == [(f"{task_id}:succeeded", 200)]
        assert len(seen) == 1


async def test_recover_writes_a_missing_end_event_and_starts_the_webhook(
    running, instrument, monkeypatch
):
    """A task left terminal without `status:end` and with no workflow to run again (the stop
    came between the two writes of an ending outside a workflow): `recover` writes the event
    from the row and starts its webhook, once; an ending outside the retry window gets its
    event but no webhook."""
    # (monkeypatch.undo() below also undoes `instrument`'s hooks: they aren't needed after)
    app = running
    seen = []
    instrument(receiver([200], seen))
    project_id, _ = await make_project(app)
    store = store_for(app, project_id, env="check", session="chk_end")
    durable.register_check(
        app, store.scope, durable.CheckSecrets(model_token="t", webhook_secret=SECRET)
    )
    try:
        lost = await new_task(store, None, webhook_url=HOOK)
        await store.set_status(lost.id, "failed", error=messages.UNEXPECTED)
        old = await new_task(store, None, webhook_url=HOOK)
        await store.set_status(old.id, "stopped", error="Stopped.")
        later = datetime.now(UTC) + timedelta(hours=40)
        report = await durable.recover(app)
        assert report.ends_written == 2
        assert report.webhooks_started == 2
        for t, data in (
            (lost, {"status": "failed", "error": messages.UNEXPECTED}),
            (old, {"status": "stopped", "error": "Stopped."}),
        ):
            events = await store.events_after(t.id, 0)
            assert [(e.key, e.data) for e in events] == [("status:end", data)]
        await deliveries(store, lost.id, 1)
        await deliveries(store, old.id, 1)
        assert len(seen) == 2
        again = await durable.recover(app)
        assert (again.ends_written, again.webhooks_started) == (0, 0)

        # outside the retry window: the event is written, nothing is sent
        stale = await new_task(store, None, webhook_url=HOOK)
        await store.set_status(stale.id, "succeeded")
        monkeypatch.setattr(durable, "_now", lambda: later)
        report = await durable.recover(app)
        monkeypatch.undo()
        assert (report.ends_written, report.webhooks_started) == (1, 0)
        events = await store.events_after(stale.id, 0)
        assert [(e.key, e.data) for e in events] == [("status:end", {"status": "succeeded"})]
        await asyncio.sleep(0.3)
        assert await _workflow_status(f"{stale.id}:webhook:succeeded") is None
    finally:
        durable.forget_check(app, store.scope)


async def test_a_transient_failure_to_prepare_is_retried(running, instrument, monkeypatch, caplog):
    """The delivery's context can't be resolved at attempt 2 (the database briefly away):
    nothing is sent, the attempt is tried again on the schedule, and the webhook is delivered
    later; nothing secret reaches the logs. The build isn't read at all."""
    async with make_native_task_agent(
        running, [finish()], env="deployed", webhook_secret=SECRET
    ) as a:
        seen = []
        sleeps = instrument(receiver([500, 200], seen))
        caplog.set_level(logging.DEBUG)
        real = durable.delivery_ctx
        calls = []

        async def flaky(app, task_id):
            calls.append(task_id)
            if len(calls) == 2:
                raise RuntimeError(f"connection refused ({SECRET})")
            return await real(app, task_id)

        async def no_build(*args, **kwargs):
            raise AssertionError("a delivery must not read the build")

        task = await new_task(a.store, "q", webhook_url=HOOK)
        await a.store.set_status(task.id, "succeeded")
        monkeypatch.setattr(durable, "delivery_ctx", flaky)
        from zerolag.agents import config as agent_config

        monkeypatch.setattr(agent_config, "for_build", no_build)
        ctx = await workflows.store_context(running, task.id)
        await durable.start_webhook(running, ctx, task.id, "succeeded")
        wid = f"{task.id}:webhook:succeeded"
        await _until_status(wid, "SUCCESS")
        assert await (await DBOS.retrieve_workflow_async(wid)).get_result() == "done"
        rows = await a.store.deliveries(task.id)
        # attempt 2 was never recorded: it sent nothing; attempt 3 got the 200
        assert [(r.attempt, r.status_code) for r in rows] == [(1, 500), (3, 200)]
        assert len(seen) == 2
        assert len(calls) == 3 and sleeps == [30, 120]
        assert SECRET not in caplog.text and SECRET.removeprefix("whsec_") not in caplog.text
        assert "couldn't be prepared" in caplog.text


async def test_recover_writes_the_end_while_the_workflow_waits(running, instrument, monkeypatch):
    """A task cut between its terminal status and `status:end` while its workflow is parked
    in a long wait: `recover` doesn't wait for it to wake (that can take a day); it writes
    the end event from the row and starts the webhook, once."""
    app = running
    seen = []
    instrument(receiver([200], seen))
    project_id, _ = await make_project(app)
    store = store_for(app, project_id, env="check", session="chk_wait")
    durable.register_check(
        app, store.scope, durable.CheckSecrets(model_token="t", webhook_secret=SECRET)
    )
    try:
        task = await new_task(store, {"steps": 1, "delay": 60}, webhook_url=HOOK)
        ctx = await durable.task_ctx(app, task.id)
        wid = await durable.start(app, ctx, task.id, "agents.task.noop_task")
        await _until_status(wid, "PENDING")
        deadline = time.monotonic() + 20
        while not [e for e in await store.events_after(task.id, 0) if e.type == "note"]:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)  # its step is in its long wait
        await store.set_status(task.id, "failed", error=messages.UNEXPECTED)  # then the cut
        report = await durable.recover(app)
        assert (report.ends_written, report.webhooks_started) == (1, 1)
        assert await _workflow_status(wid) == "PENDING"  # still waiting
        ends = [e for e in await store.events_after(task.id, 0) if e.key == "status:end"]
        assert [e.data for e in ends] == [{"status": "failed", "error": messages.UNEXPECTED}]
        rows = await deliveries(store, task.id, 1)
        assert [(r.webhook_id, r.status_code) for r in rows] == [(f"{task.id}:failed", 200)]
        again = await durable.recover(app)
        assert (again.ends_written, again.webhooks_started) == (0, 0)
    finally:
        durable.forget_check(app, store.scope)
