"""An orchestrating agent calling two of a tenant's agents over A2A (ADR 0016, #209).

    A2A_KEY=abk_... uv run python examples/a2a/orchestrator.py "My order arrived damaged."

What another platform's agent would do with yours, using only A2A and the official SDK:
1. classify the customer's message with one agent (customer-feedback-sentiment);
2. if it's negative, hand it to another (customer-reply-webhook), which drafts a reply
   and waits for a support lead to approve it, in the approvals inbox, before sending.

The API key is an admin's to make, limited to those two agents:
    POST /v1/api-keys {"name": "orchestrator", "roles": ["member"],
                       "agents": ["customer-feedback-sentiment", "customer-reply-webhook"]}
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid

import httpx
from a2a.client.client import ClientConfig
from a2a.client.client_factory import ClientFactory
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest, TaskState
from google.protobuf import json_format

GATEWAY = os.environ.get("AGENT_BUILDER_URL", "http://127.0.0.1:8480")


async def ask(http: httpx.AsyncClient, agent: str, text: str) -> tuple[str, dict | None, str]:
    """Send one message; return the task's state, its result, and what it said."""
    client = await ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create_from_url(
        f"{GATEWAY}/a2a/agents/{agent}"
    )
    request = SendMessageRequest(
        message=Message(message_id=uuid.uuid4().hex, role=Role.ROLE_USER, parts=[Part(text=text)])
    )
    task = [answer async for answer in client.send_message(request)][-1].task
    # Still going after the call's wait: follow it until it ends, or waits on a person.
    for _ in range(60):
        said = task.status.message.parts[0].text if task.status.message.parts else ""
        if task.status.state != TaskState.TASK_STATE_WORKING or "approve" in said:
            break
        await asyncio.sleep(5)
        task = await client.get_task(GetTaskRequest(id=task.id))
    result = json_format.MessageToDict(task.artifacts[0].parts[0].data) if task.artifacts else None
    said = task.status.message.parts[0].text if task.status.message.parts else ""
    return TaskState.Name(task.status.state), result, said


async def main(text: str) -> None:
    key = os.environ["A2A_KEY"]
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=120) as http:
        state, result, _ = await ask(http, "customer-feedback-sentiment", text)
        print(f"1. customer-feedback-sentiment: {state} -> {result}")
        if not result or result.get("label") != "negative":
            print("   Not negative: nothing more to do.")
            return
        state, result, said = await ask(http, "customer-reply-webhook", text)
        print(f"2. customer-reply-webhook: {state} -> {result or said}")


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "My order arrived damaged and nobody replies."))
