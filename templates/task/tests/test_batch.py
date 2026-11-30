"""The batch shape, end to end in-process (as test_research): one child workflow per item
on the items queue, a fake model answering each item by its input."""

import asyncio
import importlib
import importlib.util
import json
import re
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_r = _load("templates_task_test_research_for_batch", HERE / "test_research.py")
agent, DBS, CAP = _r.agent, _r.DBS, _r.CAP
tool_use, wants = _r.tool_use, _r.wants
SKELETON = HERE.parent / "skeleton"
BATCH = {"task": {"shape": "batch", "item_concurrency": 2}}


def _item_of(body):
    text = body["messages"][0]["content"][0]["text"]
    found = re.search(r"## The item\n\n(.*)$", text, re.DOTALL)
    return found.group(1) if found else None


def finish(result):
    return wants(tool_use("finish", {"result": result}))


async def start(a, items, *, instruction="Find the refund window.", limits=None, item_time_s=None):
    limits = a.settings.task.limits.lowered(limits)
    snapshot = a.settings.plan_snapshot(limits)
    if item_time_s is not None:
        snapshot["limits"]["item_time_s"] = item_time_s
    task, _ = await a.store.create(
        input=None,
        items=items,
        instruction=instruction,
        limits={},
        webhook_url=None,
        idempotency_key=None,
        plan_snapshot=snapshot,
    )
    await a.durable.start(task.id, "batch_task")
    return task.id


async def items_done(a, task_id, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        items, _ = await a.store.items_page(task_id, None, 1000)
        if all(i.status in ("succeeded", "failed", "skipped") for i in items):
            return items
        await asyncio.sleep(0.05)
    raise AssertionError("the items didn't finish")


ITEMS = [f"shop-{i}" for i in range(5)]


@DBS
async def test_batch_all_succeed(tmp_path, db):
    async with agent(tmp_path, [], spec_changes=BATCH, db=db) as a:
        a.model.respond = lambda body: {**finish(f"30 days at {_item_of(body)}"), "delay": 0.3}
        task_id = await start(a, ITEMS)
        task = await a.finished(task_id)
        assert task.status == "succeeded", task.error
        assert task.result == {"items": 5, "succeeded": 5, "failed": [], "skipped": 0}
        items = await items_done(a, task_id)
        assert [i.result for i in items] == [f"30 days at shop-{i}" for i in range(5)]
        assert a.model.max_in_flight == 2  # item_concurrency, and items did run at once
        assert task.tokens_in == 5 * 11  # items' usage adds to the task's
        assert all(i.usage["tokens_in"] == 11 for i in items)
        first = a.model.requests[0]["body"]
        assert {t["name"] for t in first["tools"]} == {"web_search", "read_page", "finish"}
        assert "Find the refund window." in first["messages"][0]["content"][0]["text"]
        done = [e for e in await a.events(task_id) if e.type == "item_done"]
        assert sorted(e.data["index"] for e in done) == list(range(5))


async def test_batch_some_fail_is_succeeded(tmp_path):
    def respond(body):
        item = _item_of(body)
        if item in ("shop-1", "shop-3"):
            return (400, f"Bad request for {item}.")
        return finish("ok")

    async with agent(tmp_path, [], spec_changes=BATCH) as a:
        a.model.respond = respond
        task = await a.finished(await start(a, ITEMS))
        assert task.status == "succeeded"
        assert task.result["succeeded"] == 3
        assert task.result["failed"] == [
            {"index": 1, "error": "The model call failed (400): Bad request for shop-1."},
            {"index": 3, "error": "The model call failed (400): Bad request for shop-3."},
        ]


async def test_batch_all_fail_is_failed(tmp_path):
    async with agent(tmp_path, [], spec_changes=BATCH) as a:
        a.model.respond = lambda body: {"content": [], "stop_reason": "max_tokens"}
        task = await a.finished(await start(a, ITEMS[:3]))
        assert task.status == "failed"
        assert task.error == a.messages.ALL_ITEMS_FAILED
        assert len(task.result["failed"]) == 3
        assert len(a.model.requests) == 6  # each empty reply tried once more


async def test_cancel_mid_batch_skips_rest(tmp_path):
    async with agent(
        tmp_path, [], spec_changes={"task": {"shape": "batch", "item_concurrency": 1}}
    ) as a:
        a.model.respond = lambda body: {
            **wants(tool_use("web_search", {"query": _item_of(body)})),
            "delay": 0.5,
        }
        task_id = await start(a, ITEMS)
        while not a.model.requests:
            await asyncio.sleep(0.02)
        await a.store.set_status(task_id, "cancelled", error=a.messages.CANCELLED)
        items = await items_done(a, task_id)
        assert [i.status for i in items] == ["skipped"] * 5
        assert len(a.model.requests) == 1  # the running item stopped after its step
        assert a.gateway.requests == []
        assert (await a.store.get(task_id)).status == "cancelled"


async def test_limit_mid_batch_skips_rest(tmp_path):
    def respond(body):  # a search and the result, in one turn
        query = tool_use("web_search", {"query": _item_of(body)})
        return wants(query, tool_use("finish", {"result": "found"}))

    changes = {"task": {"shape": "batch", "item_concurrency": 1}}
    async with agent(tmp_path, [], spec_changes=changes) as a:
        a.model.respond = respond
        task = await a.finished(await start(a, ITEMS, limits={"tool_calls": 2}))
        assert task.status == "stopped"
        assert task.error == a.messages.STOPPED_CALLS.format(n=2)
        assert task.tool_calls == 2  # items' calls add to the task's
        assert len(a.gateway.requests) == 2
        # the item that reached the limit still finished in that turn (finish runs past it)
        assert task.result == {"items": 5, "succeeded": 2, "failed": [], "skipped": 3}
        assert "limit" in [e.type for e in await a.events(task.id)]


async def test_item_time_limit(tmp_path):
    def respond(body):
        if _item_of(body) == "shop-0":
            return {**wants(tool_use("web_search", {"query": "slow"})), "delay": 1.2}
        return finish("quick")

    async with agent(tmp_path, [], spec_changes=BATCH) as a:
        a.model.respond = respond
        task = await a.finished(await start(a, ITEMS[:2], item_time_s=1))
        assert task.status == "succeeded"
        items = await items_done(a, task.id)
        assert items[0].status == "failed"
        assert items[0].error == a.messages.ITEM_TIME.format(minutes=0)
        assert a.gateway.requests == []  # its tool call came after its time was up
        assert items[1].status == "succeeded"
    assert a.messages.ITEM_TIME.format(minutes=300 // 60) == "This item took longer than 5 minutes."


async def test_summary_step_when_planned(tmp_path):
    def respond(body):
        if "tools" not in body:
            return "Every shop allows 30 days."
        return finish(f"30 days at {_item_of(body)}")

    changes = {"task": {"shape": "batch", "item_concurrency": 2, "summary": True}}
    async with agent(tmp_path, [], spec_changes=changes) as a:
        a.model.respond = respond
        task = await a.finished(await start(a, ITEMS[:3]))
        assert task.status == "succeeded"
        assert task.result["summary"] == "Every shop allows 30 days."
        last = a.model.requests[-1]["body"]
        assert "tools" not in last
        assert "30 days at shop-2" in last["messages"][0]["content"][0]["text"]
        assert len(a.model.requests) == 4


async def test_no_summary_when_not_planned(tmp_path):
    async with agent(tmp_path, [], spec_changes=BATCH) as a:
        a.model.respond = lambda body: finish("ok")
        task = await a.finished(await start(a, ITEMS[:2]))
        assert "summary" not in task.result and len(a.model.requests) == 2


async def test_daily_cap_stops_the_batch(tmp_path):
    changes = {"task": {"shape": "batch", "item_concurrency": 1}}
    async with agent(tmp_path, [], spec_changes=changes) as a:
        a.model.respond = lambda body: (429, CAP, {"x-should-retry": "false"})
        task = await a.finished(await start(a, ITEMS[:3]))
        assert task.status == "stopped" and task.error == CAP
        assert [i.status for i in await items_done(a, task.id)] == ["skipped"] * 3
        assert len(a.model.requests) == 1


def _batch_input():
    spec = importlib.util.spec_from_file_location(
        "task_batch_input", SKELETON / "app" / "batch_input.py", submodule_search_locations=[]
    )
    pkg = importlib.util.spec_from_file_location(
        "task_app_for_input",
        SKELETON / "app" / "__init__.py",
        submodule_search_locations=[str(SKELETON / "app")],
    )
    assert spec and pkg and pkg.loader
    import sys

    module = importlib.util.module_from_spec(pkg)
    sys.modules["task_app_for_input"] = module
    pkg.loader.exec_module(module)
    return (
        importlib.import_module("task_app_for_input.batch_input"),
        importlib.import_module("task_app_for_input.messages"),
    )


def test_input_caps():
    bi, msgs = _batch_input()
    # an item of exactly 16 KB as JSON is fine; one byte more is refused
    exact = "x" * (16 * 1024 - 2)  # the quotes make it 16 KB
    assert len(json.dumps(exact)) == 16 * 1024
    bi.check_items([exact])
    with pytest.raises(bi.InvalidInput) as e:
        bi.check_items(["a", exact + "x"])
    assert str(e.value) == "Item 1 is larger than 16 KB as JSON."
    assert str(e.value) == msgs.ITEM_TOO_LARGE.format(index=1)
    with pytest.raises(bi.InvalidInput) as e:
        bi.check_items(["a"] * 1001)
    assert str(e.value) == "A batch needs between 1 and 1,000 items." == msgs.ITEM_COUNT
    with pytest.raises(bi.InvalidInput):
        bi.check_items([])
    bi.check_items(["a"] * 1000)
    with pytest.raises(bi.InvalidInput) as e:
        bi.check_items([{"text": "y" * 15_000}] * 200)  # each fits, together over 2 MB
    assert str(e.value) == "The whole input is larger than 2 MB as JSON." == msgs.INPUT_TOO_LARGE
    bi.check_items([{"text": "y" * 15_000}] * 130)  # about 1.9 MB
