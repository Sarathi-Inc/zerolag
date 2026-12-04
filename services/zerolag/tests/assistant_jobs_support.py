"""Shared by the job runtime tests and their kill/restart worker: a scripted model and a
`test` job kind with fake tools. Every tool run is appended to a log file, so a test (or a
second process) can count how often each tool really ran."""

import asyncio
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from zerolag.assistant import runtime as jobs

KIND = "test"
ECHO = "zl_test_echo"  # a tool gateway tool the tests register
NO_INPUT = {"type": "object", "properties": {}, "additionalProperties": True}


def use(name: str, data: dict | None = None, i: int = 0) -> dict:
    return {"type": "tool_use", "id": f"tu_{name}_{i}", "name": name, "input": data or {}}


class ScriptedModel:
    """`script(turn, messages)` gives each reply's content blocks; turn counts from 0 and is
    the number of assistant messages already in `messages` (so a restarted process picks
    up the script where the transcript is). `cost` is charged per turn."""

    def __init__(self, script: Callable[[int, list], list[dict]], cost: str = "0") -> None:
        self.script = script
        self.cost = Decimal(cost)
        self.seen: list[list] = []

    def caller(self, app: Any, plaintext: str) -> jobs.ModelCall:
        assert plaintext.startswith("zlm_")

        async def call(model, system, messages, tools, max_tokens):
            self.seen.append(json.loads(json.dumps(messages)))
            turn = sum(1 for m in messages if m["role"] == "assistant")
            return jobs.ModelReply(self.script(turn, messages), self.cost)

        return call


class FakeTools:
    def __init__(self, log: Path) -> None:
        self.log = log
        self.waiting: dict[str, int] = {}  # ref -> polls left before it is over
        self.slow_s = 0.0
        self.released: set[str] = set()  # refs not in `waiting` that are over

    def ran(self) -> list[str]:
        return self.log.read_text().split() if self.log.exists() else []

    def _mark(self, name: str) -> None:
        with self.log.open("a") as f:
            f.write(name + "\n")

    def spec(self) -> jobs.JobSpec:
        async def note(ctx, data):
            self._mark("note")
            return jobs.ToolOutcome({"ok": True, "noted": data.get("text", "")})

        async def slow(ctx, data):
            self._mark("slow")
            await asyncio.sleep(self.slow_s)
            return jobs.ToolOutcome({"ok": True})

        async def hang(ctx, data):  # blocks until killed (the restart test)
            self._mark("hang")
            await asyncio.sleep(3600)
            return jobs.ToolOutcome({"ok": True})

        async def wait_for(ctx, data):
            self._mark("wait_for")
            ref = str(data.get("ref", "w"))
            self.waiting.setdefault(ref, int(data.get("polls", 2)))
            return jobs.ToolOutcome({"ok": True, "status": "waiting"}, wait=jobs.Wait("test", ref))

        async def browser_task(ctx, data):  # stands in for the gateway's (a stop test)
            self._mark("browser_task")
            run_id = str(data["run_id"])
            return jobs.ToolOutcome(
                {"ok": True, "result": {"run_id": run_id}}, wait=jobs.Wait("test", run_id)
            )

        async def ask(ctx, data):  # an approval_required answer (a stop test)
            self._mark("ask")
            approval_id = str(data["approval_id"])
            return jobs.ToolOutcome(
                {"ok": False, "status": "approval_required", "approval_id": approval_id},
                wait=jobs.Wait("test", approval_id),
            )

        async def costly(ctx, data):
            self._mark("costly")
            return jobs.ToolOutcome({"ok": True}, cost_usd=Decimal(str(data.get("usd", "0.3"))))

        async def probe(ctx, data):  # a gateway tool the job's token doesn't allow
            return jobs.ToolOutcome(await ctx.call_tool("calculator", {"expression": "1+1"}))

        async def final_answer(ctx, data):
            return jobs.ToolOutcome({"ok": True}, final=str(data.get("text", "")))

        def local(name, run, repeatable=False):
            return jobs.JobTool(name, f"The {name} tool.", NO_INPUT, run, repeatable)

        return jobs.JobSpec(
            system_prompt="You are a test.",
            tools=[
                local("note", note),
                local("slow", slow),
                local("hang", hang),
                local("wait_for", wait_for),
                local("browser_task", browser_task),
                local("ask", ask),
                local("costly", costly),
                local("probe", probe),
                local("final_answer", final_answer),
                jobs.JobTool(ECHO, "Echo through the gateway.", NO_INPUT),
            ],
        )

    async def build(self, ctx) -> jobs.JobSpec:
        return self.spec()

    async def poll(self, ctx, ref: str) -> dict | None:
        left = self.waiting.get(ref)
        if left is None:  # a ref the test ends itself (by adding it to `released`)
            return {"ok": True, "waited": ref} if ref in self.released else None
        if left > 0:
            self.waiting[ref] = left - 1
            return None
        return {"ok": True, "waited": ref}

    def register(self) -> None:
        jobs.register_kind(KIND, self.build)
        jobs.register_waiter("test", self.poll)
