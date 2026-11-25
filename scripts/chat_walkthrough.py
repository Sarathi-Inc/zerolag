"""The chat walkthrough (docs/walkthrough.md §12): one chat agent, three ways in.

    uv run python scripts/chat_walkthrough.py

Alice (an owner) publishes examples/helpdesk-chat.yaml; Sam (a member) talks to it:
1. over REST, with the reply streamed as it's written, and a second message while the
   first is answered refused (`409 conversation_busy`);
2. a later message answered with the earlier ones in mind (the history);
3. what it learned about Sam's setup kept as a memory, and recalled in a new
   conversation, started over MCP and continued by passing `conversation` back;
4. over A2A, a `contextId` continuing the same conversation;
5. the conversation deleted, with its transcript.

The agent runs on Claude Haiku 5.5 (a few cents in all). Expects the local stack up
and set up once (the walkthrough's first steps). It starts by forgetting what this agent
remembers about Sam, so each run starts the same way.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8480")
KEYCLOAK = os.environ.get("KEYCLOAK_URL", "http://127.0.0.1:8180/realms/agent-builder")
AGENT = "helpdesk-chat"
SPEC = Path(__file__).resolve().parents[1] / "examples" / f"{AGENT}.yaml"
SETUP = (
    "My laptop is a ThinkPad X1 Carbon running Ubuntu 24.04, and it won't connect to the "
    "office VPN."
)
FOLLOW_UP = "Which command shows the VPN's logs on it?"
RECALL = "Hi again. Do you know which operating system I'm on?"


def step(text: str) -> None:
    print(f"\n▸ {text}")


def sign_in(user: str, client_id: str = "agent-builder") -> str:
    response = httpx.post(
        f"{KEYCLOAK}/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": client_id,
            "username": user,
            "password": f"{user}-local-only",
            "scope": "openid",
        },
    )
    response.raise_for_status()
    return response.json()["access_token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class Stream(threading.Thread):
    """`GET /v1/conversations/{id}/stream`: prints each piece as it comes, and keeps
    the replies as stored."""

    def __init__(self, token: str, conversation: str) -> None:
        super().__init__(daemon=True)
        self.url = f"{GATEWAY}/v1/conversations/{conversation}/stream"
        self.headers = bearer(token)
        self.ready = threading.Event()
        self.replies: list[dict[str, Any]] = []
        self.pieces: list[str] = []
        self.first_piece: float | None = None
        self.started = time.monotonic()

    def run(self) -> None:
        quiet_ok = httpx.Timeout(10, read=None)  # the stream may wait long for a reply
        with httpx.stream("GET", self.url, headers=self.headers, timeout=quiet_ok) as response:
            response.raise_for_status()
            name = None
            for line in response.iter_lines():
                if line.startswith("event: "):
                    name = line[len("event: ") :]
                elif line.startswith("data: ") and name:
                    self.heard(name, json.loads(line[len("data: ") :]))
                    if name == "reply":
                        return

    def heard(self, name: str, data: dict[str, Any]) -> None:
        if name == "ready":
            self.ready.set()
        elif name == "delta":
            if self.first_piece is None:
                self.first_piece = time.monotonic() - self.started
                print("  streamed: ", end="")
            self.pieces.append(data["text"])
            print(data["text"], end="", flush=True)
        elif name == "restart":
            self.pieces.clear()
            print("\n  (the model started again)\n  streamed: ", end="")
        elif name == "reply":
            print()
            self.replies.append(data)


def say(client: httpx.Client, token: str, conversation: str, text: str) -> dict[str, Any]:
    """One message over REST, its reply followed on the stream. Returns the stored reply."""
    stream = Stream(token, conversation)
    stream.start()
    if not stream.ready.wait(30):
        raise SystemExit("  the stream didn't open")
    sent = client.post(f"/v1/conversations/{conversation}/messages", headers=bearer(token),
                       params={"wait": 0}, json={"message": text})  # fmt: skip
    sent.raise_for_status()
    print(f"  {sent.status_code}: run …{sent.json()['id'][-12:]}")
    stream.join(180)
    if not stream.replies:
        raise SystemExit("  no reply within 3 minutes")
    reply = stream.replies[0]
    if reply.get("role") != "agent":
        raise SystemExit(f"  the message went unanswered: {reply}")
    joined = "".join(stream.pieces)
    same = "matches" if joined == reply["text"] else "differs from"
    first = stream.first_piece or 0
    print(f"  first piece after {first:.1f}s, {len(stream.pieces)} pieces;", end=" ")
    print(f"stored reply {same} them")
    return reply


async def over_mcp(token: str, message: str, conversation: str | None = None) -> dict[str, Any]:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    http = httpx2.AsyncClient(headers=bearer(token), timeout=180)
    async with Client(streamable_http_client(f"{GATEWAY}/mcp", http_client=http),
                      mode="2026-07-28") as client:  # fmt: skip
        args = {"message": message, **({"conversation": conversation} if conversation else {})}
        answer = (await client.call_tool(AGENT, args)).structured_content
        while answer.get("status") == "running":  # still going after the call's wait
            result = await client.call_tool("runs.result", {"run": answer["run"]})
            answer = result.structured_content | {"conversation": answer.get("conversation")}
        return answer


def over_a2a(token: str, text: str, context_id: str) -> dict[str, Any]:
    message = {"messageId": uuid.uuid4().hex, "role": "ROLE_USER", "parts": [{"text": text}],
               "contextId": context_id}  # fmt: skip
    answered = httpx.post(
        f"{GATEWAY}/a2a/agents/{AGENT}",
        headers={**bearer(token), "A2A-Version": "1.0"},
        json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}},
        timeout=180,
    )
    answered.raise_for_status()
    task = answered.json()["result"]["task"]
    for _ in range(60):
        if task["status"]["state"] != "TASK_STATE_WORKING":
            break
        time.sleep(3)
        got = httpx.post(
            f"{GATEWAY}/a2a/agents/{AGENT}",
            headers={**bearer(token), "A2A-Version": "1.0"},
            json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}},
        )
        task = got.json()["result"]
    return task


def main() -> int:
    client = httpx.Client(base_url=GATEWAY, timeout=60)

    step("Sign in as sam (a member) and alice (an owner)")
    sam, alice = sign_in("sam"), sign_in("alice")
    me = client.get("/v1/whoami", headers=bearer(sam))
    if me.status_code == 401:
        print(f"  {me.json()['error']['message']}: run the walkthrough's setup first")
        return 1
    me.raise_for_status()

    step(f"Alice publishes examples/{AGENT}.yaml")
    published = client.post("/v1/agents", headers=bearer(alice),
                            json={"spec": yaml.safe_load(SPEC.read_text())})  # fmt: skip
    if published.status_code == 409:
        print("  already published")
    else:
        published.raise_for_status()
        print(f"  published {published.json()['version']}")
    forgot = client.delete("/v1/memories", headers=bearer(sam), params={"agent": AGENT})
    forgot.raise_for_status()
    print(f"  (forgot what {AGENT} remembered about sam, to start fresh)")

    step("Sam starts a conversation and describes the problem; the reply streams")
    made = client.post(f"/v1/agents/{AGENT}/conversations", headers=bearer(sam))
    made.raise_for_status()
    cid = made.json()["id"]
    print(f"  conversation {cid[:16]}…, on version {made.json()['agent_version']}")
    busy: dict[str, Any] = {}

    def too_soon() -> None:  # a second message while the first is answered
        time.sleep(1.5)
        busy["answer"] = client.post(f"/v1/conversations/{cid}/messages",
                                     headers=bearer(sam), params={"wait": 0},
                                     json={"message": "Hello?"})  # fmt: skip

    early = threading.Thread(target=too_soon)
    early.start()
    say(client, sam, cid, SETUP)
    early.join()
    refused = busy["answer"]
    print(f"  a second message meanwhile: {refused.status_code} {refused.json()['error']['code']}")
    if refused.status_code != 409:
        return 1

    step("A follow-up that only makes sense with the history")
    reply = say(client, sam, cid, FOLLOW_UP)
    print(f"  mentions Ubuntu or its tools: {_ubuntu(reply['text'])}")
    convo = client.get(f"/v1/conversations/{cid}", headers=bearer(sam)).json()
    print(f"  the conversation: {[m['role'] for m in convo['messages']]}")
    theirs = client.get(f"/v1/conversations/{cid}", headers=bearer(alice))
    print(f"  alice, an owner, reading it: {theirs.status_code} (only its owner reads it)")

    step("What it learned about Sam's setup is a memory (the Memory page shows it)")
    memories = client.get("/v1/memories", headers=bearer(sam), params={"agent": AGENT})
    kept = memories.json()["memories"]
    for memory in kept:
        print(f"  {memory['category']}: {memory['content']} ({memory['status']})")
    if not kept:
        print("  nothing remembered")
        return 1

    step("Over MCP, a new conversation: the memory, not the history, knows Sam's setup")
    first = asyncio.run(over_mcp(sign_in("sam", "mcp-clients"), RECALL))
    print(f"  {first['status']}: {first['output']['reply']}")
    print(f"  knows it's Ubuntu: {_ubuntu(first['output']['reply'])}")
    again = asyncio.run(over_mcp(sign_in("sam", "mcp-clients"), "Thanks!",
                                 first["conversation"]))  # fmt: skip
    print(f"  passing `conversation` back continues it: "
          f"{again['conversation'] == first['conversation']}")  # fmt: skip

    step("Over A2A, the same contextId is the same conversation")
    a2a = sign_in("sam", "a2a-clients")
    context = f"walkthrough-{uuid.uuid4().hex[:8]}"
    one = over_a2a(a2a, "My mouse stopped working.", context)
    two = over_a2a(a2a, "What did I say had stopped working?", context)
    said = two["artifacts"][0]["parts"][0]
    text = said.get("text") or json.dumps(said.get("data"))
    print(f"  {one['status']['state']}, then {two['status']['state']}: {text[:160]}")
    listed = client.get("/v1/conversations", headers=bearer(sam)).json()["conversations"]
    [a2a_one] = [c for c in listed if c["context_id"] == context]
    print(f"  one conversation for it: {a2a_one['channel']}, {a2a_one['messages']} messages")

    step("Sam deletes the first conversation, with its transcript")
    client.delete(f"/v1/conversations/{cid}", headers=bearer(sam)).raise_for_status()
    gone = client.get(f"/v1/conversations/{cid}", headers=bearer(sam))
    print(f"  reading it again: {gone.status_code}")
    return 0 if gone.status_code == 404 else 1


def _ubuntu(text: str) -> bool:
    return any(word in text.lower() for word in ("ubuntu", "journalctl", "networkmanager", "apt"))


if __name__ == "__main__":
    sys.exit(main())
