"""Signed webhooks (spec §6.9): Standard Webhooks signing and verifying, the destination
checks, and delivery with retries, through the real app (as test_tasks_api)."""

import asyncio
import base64
import importlib
import importlib.util
import itertools
import json
import time
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_api = _load("templates_task_test_api_for_webhooks", HERE / "test_tasks_api.py")
served, finish, PUBLIC = _api.served, _api.finish, _api.PUBLIC

# The vector is from the Standard Webhooks repository, libraries/python/tests/test_webhooks.py
# (`test_sign_function`).
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
MSG_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
TIMESTAMP = 1614265330
PAYLOAD = b'{"test": 2432232314}'
EXPECTED = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
HOOK = "https://hooks.example.com/hook"


def W(s):
    return importlib.import_module(f"{s.a.pkg}.webhooks")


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


def instrument(s, factory, resolver=None):
    d = s.app.state.durable
    sleeps = []

    async def sleeper(seconds):
        sleeps.append(seconds)

    d.sleeper, d.webhook_client, d.webhook_resolver = (
        sleeper,
        factory,
        resolver or (lambda h: [PUBLIC]),
    )
    return sleeps


async def deliveries(s, task_id, count, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = await s.store.deliveries(task_id)
        if len(rows) >= count:
            await asyncio.sleep(0.2)  # a late extra one would show
            return await s.store.deliveries(task_id)
        await asyncio.sleep(0.05)
    raise AssertionError(f"only {len(await s.store.deliveries(task_id))} deliveries")


async def test_sign_matches_standard_webhooks_vector(tmp_path):
    async with served(tmp_path) as s:
        assert W(s).sign(SECRET, MSG_ID, TIMESTAMP, PAYLOAD) == EXPECTED


async def test_verify_rejects_old_timestamp(tmp_path):
    async with served(tmp_path) as s:
        w = W(s)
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


async def test_verify_accepts_rotated_secret_list(tmp_path):
    async with served(tmp_path) as s:
        w = W(s)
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


async def test_https_only_and_public_only(tmp_path):
    async with served(tmp_path) as s:
        w = W(s)
        for url in (
            "http://hooks.example.com/x",
            "https://127.0.0.1/x",
            "https://10.0.0.5/x",
            "https://hooks.example.com:8443/x",
        ):
            with pytest.raises(w.BadWebhookUrl) as e:
                await w.check_destination(url, lambda host: [PUBLIC])
            assert str(e.value) == s.messages.BAD_WEBHOOK_URL
        with pytest.raises(w.BadWebhookUrl) as e:
            await w.check_destination(HOOK, lambda host: ["10.0.0.5"])
        assert str(e.value) == s.messages.BAD_WEBHOOK_URL
        assert await w.check_destination(HOOK, lambda host: [PUBLIC]) == HOOK


async def test_secret_required_for_webhook_tasks(tmp_path):
    async with served(tmp_path, [finish()], webhook_secret="") as s:
        r = await s.client.post("/v1/tasks", json={"input": "q", "webhook_url": HOOK})
        assert (r.status_code, r.json()) == (400, {"detail": s.messages.NO_WEBHOOK_SECRET})
        assert s.messages.NO_WEBHOOK_SECRET == "This agent has no webhook secret set."
        await s.create({"input": "q"})  # without a webhook it is fine


async def test_delivery_retries_then_succeeds(tmp_path):
    async with served(tmp_path, [finish("# Done")]) as s:
        seen = []
        sleeps = instrument(s, receiver([500, 500, 200], seen))
        task = await s.create({"input": "q", "webhook_url": HOOK})
        rows = await deliveries(s, task["id"], 3)
        assert [r.status_code for r in rows] == [500, 500, 200]
        assert [r.attempt for r in rows] == [1, 2, 3]
        assert {r.webhook_id for r in rows} == {f"{task['id']}:succeeded"}
        assert sleeps == [30, 120]
        assert len(seen) == 3
        request = seen[-1]
        assert request.method == "POST" and request.url.host == PUBLIC  # pinned to the answer
        assert request.headers["host"] == "hooks.example.com"
        assert request.extensions["sni_hostname"] == "hooks.example.com"  # verified as the name
        assert request.url.path == "/hook"
        assert request.headers["webhook-id"] == f"{task['id']}:succeeded"
        assert W(s).verify(SECRET, request.headers, request.content)
        body = json.loads(request.content)
        assert body["type"] == "task.succeeded"
        assert body["task"]["id"] == task["id"] and body["task"]["status"] == "succeeded"
        assert set(body["task"]) == {"id", "status", "usage", "error"}
        assert body["result_url"] == f"/v1/tasks/{task['id']}"  # no PUBLIC_URL set


async def test_gives_up_after_seven_attempts(tmp_path):
    async with served(tmp_path, [finish()]) as s:
        sleeps = instrument(s, receiver([503], []))
        task = await s.create({"input": "q", "webhook_url": HOOK})
        rows = await deliveries(s, task["id"], 7)
        assert len(rows) == 7 and sleeps == [30, 120, 600, 3600, 21600, 86400]
        assert rows[-1].next_at is None and rows[0].next_at is not None


async def test_redirect_not_followed(tmp_path):
    async with served(tmp_path, [finish()]) as s:
        seen = []
        instrument(s, receiver([302], seen))
        task = await s.create({"input": "q", "webhook_url": HOOK})
        rows = await deliveries(s, task["id"], 7)
        assert {r.status_code for r in rows} == {302}
        assert {r.url.path for r in seen} == {"/hook"} and len(seen) == 7


async def test_rebinding_checked_each_attempt(tmp_path):
    async with served(tmp_path, [finish()]) as s:
        seen = []
        # creation, attempt 1: public; attempt 2: private; later: public again
        answers = itertools.chain([PUBLIC, PUBLIC, "10.0.0.5"], itertools.repeat(PUBLIC))
        instrument(s, receiver([500, 200], seen), resolver=lambda host: [next(answers)])
        task = await s.create({"input": "q", "webhook_url": HOOK})
        rows = await deliveries(s, task["id"], 3)
        assert [r.status_code for r in rows] == [500, None, 200]
        assert len(seen) == 2  # attempt 2 sent nothing


async def test_one_delivery_per_ending_even_when_cancelled_twice(tmp_path):
    async with served(tmp_path, [{**finish(), "delay": 3}]) as s:
        seen = []
        instrument(s, receiver([200], seen))
        task = await s.create({"input": "q", "webhook_url": HOOK})
        for _ in range(2):
            r = await s.client.post(f"/v1/tasks/{task['id']}/cancel")
            assert r.json()["status"] == "cancelled"
        rows = await deliveries(s, task["id"], 1)
        assert [(r.webhook_id, r.status_code) for r in rows] == [(f"{task['id']}:cancelled", 200)]
        assert json.loads(seen[0].content)["type"] == "task.cancelled"


async def test_no_delivery_without_webhook_url(tmp_path):
    async with served(tmp_path, [finish()]) as s:
        seen = []
        instrument(s, receiver([200], seen))
        task = await s.create({"input": "q"})
        await s.done(task["id"])
        await asyncio.sleep(0.3)
        assert seen == [] and await s.store.deliveries(task["id"]) == []


async def test_malformed_webhook_secret_fails_at_startup(tmp_path):
    async with served(tmp_path) as s:
        settings = s.a.app.state.settings
        cls = type(settings)
        for bad in ("whsec_", "plain secret", "whsec_not base64!", "whsec_#$%^"):
            with pytest.raises(ValueError, match="WEBHOOK_SECRET must be whsec_"):
                cls(
                    agent_api_key="k",
                    model_api_key="k",
                    root=settings.root,
                    spec=settings.spec,
                    webhook_secret=bad,
                )
