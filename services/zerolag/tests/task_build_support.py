"""A rendered task package and a scripted model for task-build tests: the agent works out
two sums with the calculator. `Script` answers through Zerolag's gateway (`upstream_mock`):
each reply depends on how many tool results the request carries."""

import asyncio
import copy
from uuid import uuid4

import httpx
from test_generate_runner import PRD

from zerolag.builder.prd import PrdView
from zerolag.generate.cases import parse_cases
from zerolag.generate.templates import render

TASK = {
    "shape": "research",
    "limits": {"timeMinutes": 30, "toolCalls": 40, "costUsd": 2.0},
    "concurrency": 3,
    "itemConcurrency": 4,
    "summary": False,
}
PROMPT = "You work out sums with the calculator and report the answer.\n"
ANSWER = "The answers are 42 and 2."


def task_package(cases_yaml: str) -> tuple[dict[str, str], list]:
    data = {
        **copy.deepcopy(PRD),
        "template": "task",
        "task": TASK,
        "tools": ["calculator"],
    }
    prd = PrdView.model_validate(data)
    files = render(prd, {"prompt.md": PROMPT, "tests/cases.yaml": cases_yaml}, build_id="b-t7")
    return files, parse_cases(cases_yaml, ["calculator"], template="task", task=prd.task)


def cases(extra: str = "") -> str:
    return (
        "- example: 0\n"
        '  task: {input: "Work out 6*7 and 1+1"}\n'
        "  limits: {time_minutes: 5, tool_calls: 10, cost_usd: 0.5}\n"
        "  expect: succeeded\n"
        "  kill_after_events: 2\n"
        "  checks: [{kind: contains, value: '42'}, {kind: used_tool, tool: calculator}]\n" + extra
    )


def _msg(content: list[dict], stop: str) -> dict:
    return {
        "id": f"msg_{uuid4().hex[:8]}",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def _calc(expr: str) -> dict:
    return {
        "type": "tool_use",
        "id": f"toolu_{uuid4().hex[:10]}",
        "name": "calculator",
        "input": {"expression": expr},
    }


class Script:
    """The agent's model: no tool result yet → calculate 6*7; one → 1+1 (that reply can be
    held back, so a kill lands while it is in flight); two → the answer."""

    def __init__(self, upstream_mock, delay_second_s: float = 0.0) -> None:
        self.delay_second_s = delay_second_s
        self.calls = 0
        upstream_mock.client._transport = httpx.MockTransport(self)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        text = request.content.decode()
        results = text.count('"tool_result"')
        if results == 0:
            reply = _msg([_calc("6*7")], "tool_use")
        elif results == 1:
            if self.delay_second_s:
                await asyncio.sleep(self.delay_second_s)
            reply = _msg([_calc("1+1")], "tool_use")
        else:
            reply = _msg([{"type": "text", "text": ANSWER}], "end_turn")
        return httpx.Response(200, json=reply)
