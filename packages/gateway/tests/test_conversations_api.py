"""Conversations with chat agents (ADR 0020, #250): each message is one run given the
history; transcripts encrypted, the owner's alone; one message at a time; deleting
removes the transcript."""

import asyncio
import threading

import pytest

from agent_engine import FakeModels

from .test_runs import as_role, operator_limits, published, stack, temporal

__all__ = ["temporal"]


class Chatty:
    """The chat agent's models: what each `answer` call saw, and a reply that says so."""

    def __init__(self, hold=None):
        self.earlier, self.hold = [], hold

    def run(self, call):
        if call.node_id == "classify":
            return FakeModels({"classify": {"topic": "other"}}).run(call)
        self.earlier.append(list(call.input.get("earlier", [])))
        if self.hold is not None:
            self.hold.wait(30)
        return FakeModels({"answer": {"reply": f"You said: {call.input['message']}"}}).run(call)


@pytest.fixture
def chat(gateway):
    from agent_gateway.conversations import Conversations
    from agent_worker.encryption import InMemoryKeyService
    from platform_db.conversations import ConversationStore

    def wire():
        gateway["app"].state.conversations = Conversations(
            ConversationStore(gateway["db"]), gateway["app"].state.runs, InMemoryKeyService()
        )

    return wire  # once `stack` has set the runs


async def conversation(gateway, who=None, **body):
    who = who or as_role(gateway, "member")
    made = await gateway["client"].post("/v1/agents/support-chat/conversations", headers=who,
                                        json=body)  # fmt: skip
    assert made.status_code == 201, made.text
    return made.json()


async def read(gateway, cid, who=None):
    return await gateway["client"].get(f"/v1/conversations/{cid}",
                                       headers=who or as_role(gateway, "member"))  # fmt: skip


async def say(gateway, cid, text, who=None):
    return await gateway["client"].post(f"/v1/conversations/{cid}/messages",
                                        headers=who or as_role(gateway, "member"),
                                        json={"message": text})  # fmt: skip


async def test_each_message_gets_the_history_and_the_transcript_is_encrypted(
    gateway, temporal, chat
):
    await published(gateway, "support-chat")
    models = Chatty()
    async with stack(gateway, temporal, models=models):
        chat()
        cid = (await conversation(gateway))["id"]
        first = await say(gateway, cid, "Hi, my order hasn't arrived.")
        assert first.status_code == 201, first.text
        assert first.json()["status"] == "succeeded" and first.json()["conversation"] == cid
        second = await say(gateway, cid, "It's order 4411.")
        assert second.status_code == 201, second.text
        assert models.earlier[0] == []  # the first message has no history
        assert [(m["role"], m["text"]) for m in models.earlier[1]] == [
            ("user", "Hi, my order hasn't arrived."),
            ("agent", "You said: Hi, my order hasn't arrived."),
        ]
        got = await gateway["client"].get(f"/v1/conversations/{cid}",
                                          headers=as_role(gateway, "member"))  # fmt: skip
        body = got.json()
        assert [(m["seq"], m["role"], m["state"]) for m in body["messages"]] == [
            (1, "user", "answered"), (2, "agent", "answered"),
            (3, "user", "answered"), (4, "agent", "answered"),
        ]  # fmt: skip
        assert body["messages"][3]["text"] == "You said: It's order 4411."
        assert body["messages"][2]["run_id"] == second.json()["id"]  # the run it started
        assert body["messages"] and body["answering"] is None and body["messages"][0]["at"]
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        sealed = [bytes(r["sealed"]) for r in await conn.fetch(
            "SELECT sealed FROM conversation_messages")]  # fmt: skip
    assert len(sealed) == 4 and all(s.startswith(b"ABF1") for s in sealed)
    assert not any(b"4411" in s or b"order" in s for s in sealed)  # never in the clear


async def test_only_its_owner_sees_or_uses_a_conversation(gateway, temporal, chat):
    await published(gateway, "support-chat")
    async with stack(gateway, temporal, models=Chatty()):
        chat()
        cid = (await conversation(gateway))["id"]
        assert (await say(gateway, cid, "Hello")).status_code == 201
        bob = as_role(gateway, "member", sub="bob")
        admin = as_role(gateway, "owner", "admin", sub="ada")
        for who in (bob, admin):  # an owner of the tenant isn't the conversation's
            for answer in (
                await gateway["client"].get(f"/v1/conversations/{cid}", headers=who),
                await say(gateway, cid, "what did they say?", who=who),
                await gateway["client"].delete(f"/v1/conversations/{cid}", headers=who),
            ):
                assert answer.status_code == 404, answer.text
            listed = await gateway["client"].get("/v1/conversations", headers=who)
            assert listed.json()["conversations"] == []
        summary = await gateway["client"].get("/v1/conversations/summary", headers=admin)
        assert summary.json() == {"conversations": 1, "messages": 2, "characters": 20}
        refused = await gateway["client"].get("/v1/conversations/summary", headers=bob)
        assert refused.status_code == 403
        globex = as_role(gateway, "member", organization="globex")
        assert (await gateway["client"].get(f"/v1/conversations/{cid}",
                                            headers=globex)).status_code == 404  # fmt: skip


async def test_one_message_at_a_time_and_a_late_reply_is_recorded(gateway, temporal, chat):
    await published(gateway, "support-chat")
    hold = threading.Event()
    async with stack(gateway, temporal, models=Chatty(hold), sync_budget=0.5):
        chat()
        cid = (await conversation(gateway))["id"]
        first = await say(gateway, cid, "Are you there?")
        assert first.status_code == 202, first.text  # still answering
        busy = await say(gateway, cid, "Hello??")
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "conversation_busy"
        assert busy.json()["error"]["run"] == first.json()["id"]
        hold.set()
        for _ in range(100):
            got = (await read(gateway, cid)).json()
            if got["answering"] is None:
                break
            await asyncio.sleep(0.1)
        assert [m["text"] for m in got["messages"]] == [
            "Are you there?",
            "You said: Are you there?",
        ]
        assert (await say(gateway, cid, "Thanks")).status_code == 201  # free again


async def test_deleting_a_conversation_removes_its_transcript(gateway, temporal, chat):
    await published(gateway, "support-chat")
    async with stack(gateway, temporal, models=Chatty()):
        chat()
        cid = (await conversation(gateway))["id"]
        await say(gateway, cid, "Please forget this.")
        gone = await gateway["client"].delete(f"/v1/conversations/{cid}",
                                              headers=as_role(gateway, "member"))  # fmt: skip
        assert gone.status_code == 204
        assert (await read(gateway, cid)).status_code == 404
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        assert await conn.fetchval("SELECT count(*) FROM conversation_messages") == 0


async def test_only_chat_agents_hold_conversations_and_retention_is_the_tenants(
    gateway, temporal, chat
):
    await published(gateway, "support-triage")
    await published(gateway, "support-chat")
    async with operator_limits(gateway) as operator:  # an operator's setting
        await operator.set_conversation_retention(gateway["acme"], 3)
        with pytest.raises(ValueError):
            await operator.set_conversation_retention(gateway["acme"], 0)
    async with stack(gateway, temporal, models=Chatty()):
        chat()
        member = as_role(gateway, "member")
        refused = await gateway["client"].post("/v1/agents/support-triage/conversations",
                                               headers=member, json={})  # fmt: skip
        assert refused.status_code == 422 and "isn't a chat agent" in refused.text
        made = await conversation(gateway)
    from datetime import datetime

    created = datetime.fromisoformat(made["created_at"])
    expires = datetime.fromisoformat(made["expires_at"])
    assert 2.9 < (expires - created).total_seconds() / 86400 < 3.1  # the tenant's 3 days


async def test_an_a2a_context_is_a_conversation_and_only_its_callers(gateway, temporal, chat):
    """ADR 0020 §5: the same contextId continues it; another caller's is another one."""
    from .test_a2a_tasks import message, send, token

    await published(gateway, "support-chat")
    models = Chatty()
    async with stack(gateway, temporal, models=models):
        chat()
        gw = served(gateway)
        first = await send(gw, "support-chat", message(text="Hi", context_id="ctx-1"))
        task = first["result"]["task"]
        assert task["status"]["state"] == "TASK_STATE_COMPLETED", first
        assert task["contextId"] == "ctx-1"
        assert task["artifacts"][0]["parts"][0]["data"]["reply"] == "You said: Hi"
        await send(gw, "support-chat", message(text="Still there?", context_id="ctx-1"))
        assert [m["text"] for m in models.earlier[1]] == ["Hi", "You said: Hi"]  # continued
        bob = token(gw, sub="bob")
        await send(gw, "support-chat", message(text="Hello", context_id="ctx-1"), bob)
        assert models.earlier[2] == []  # bob's ctx-1 is bob's own conversation
        minted = (await send(gw, "support-chat", message(text="New topic")))["result"]["task"]
        assert minted["contextId"] and minted["contextId"] != "ctx-1"
        await send(gw, "support-chat", message(text="More", context_id=minted["contextId"]))
        assert [m["text"] for m in models.earlier[4]] == ["New topic", "You said: New topic"]
        listed = await gateway["client"].get("/v1/conversations",
                                             headers=as_role(gateway, "member"))  # fmt: skip
        mine = {c["context_id"]: c for c in listed.json()["conversations"]}
        assert set(mine) == {"ctx-1", minted["contextId"]}
        assert {c["channel"] for c in mine.values()} == {"a2a"}


def served(gateway):
    from .conftest import serve_a2a

    return serve_a2a(gateway, conversations=gateway["app"].state.conversations)


async def test_over_mcp_the_conversation_comes_back_and_continues(gateway, temporal, chat):
    """ADR 0020 §5: the tool takes {message, conversation?} and its answer names it."""
    from .conftest import mcp_client, serve_mcp
    from .test_mcp_calls import token

    await published(gateway, "support-chat")
    models = Chatty()
    async with stack(gateway, temporal, models=models), serve_mcp(gateway) as gw:
        chat()
        gw["adapter"].conversations = gateway["app"].state.conversations
        async with mcp_client(gw["app"], token(gw)) as client:
            [tool] = [t for t in (await client.list_tools()).tools if t.name == "support-chat"]
            assert "conversation" in tool.input_schema["properties"]
            assert "conversation" in tool.output_schema["properties"]
            assert "pass it back" in tool.description
            first = (await client.call_tool("support-chat", {"message": "Hi"})).structured_content
            assert first["status"] == "succeeded" and first["output"]["reply"] == "You said: Hi"
            cid = first["conversation"]
            again = await client.call_tool("support-chat",
                                           {"message": "And?", "conversation": cid})  # fmt: skip
            assert again.structured_content["conversation"] == cid
        assert [m["text"] for m in models.earlier[1]] == ["Hi", "You said: Hi"]
        async with mcp_client(gw["app"], token(gw, sub="bob")) as bob:
            await bob.list_tools()
            theirs = await bob.call_tool("support-chat", {"message": "x", "conversation": cid})
        assert theirs.is_error and "no conversation" in theirs.content[0].text


def test_the_window_is_the_newest_messages_within_both_limits():
    from agent_gateway.conversations import window

    said = [{"role": "user" if i % 2 == 0 else "agent", "text": f"m{i}" * (i + 1), "at": ""}
            for i in range(6)]  # fmt: skip
    assert [m["text"] for m in window(said, 2, 10**6)] == ["m4" * 5, "m5" * 6]  # oldest first
    assert window(said, 100, 10**6) == said
    assert [m["text"] for m in window(said, 100, 12)] == ["m5" * 6]  # 12 characters: one
    assert window(said, 0, 10**6) == [] and window(said, 100, 0) == []


async def test_a_run_gets_only_its_specs_window(gateway, temporal, chat):
    import copy

    from .test_runs import example

    spec = copy.deepcopy(example("support-chat"))
    spec["chat"]["history"] = {"max_messages": 2, "max_characters": 24000}
    await published(gateway, "support-chat", spec=spec)
    models = Chatty()
    async with stack(gateway, temporal, models=models):
        chat()
        cid = (await conversation(gateway))["id"]
        for text in ("one", "two", "three"):
            assert (await say(gateway, cid, text)).status_code == 201
    assert [m["text"] for m in models.earlier[2]] == ["two", "You said: two"]  # the newest two


class Streaming:
    """The reply node's model, writing its reply a piece at a time on the call's channel,
    through the worker's own notifier: what ProxyModels does with the proxy's stream."""

    def __init__(self, db, loop):
        from agent_worker.chat_stream import StreamNotifier

        self.notifier, self.streams = StreamNotifier(db, loop), []

    def run(self, call):
        if call.node_id == "classify":
            return FakeModels({"classify": {"topic": "other"}}).run(call)
        self.streams.append(call.stream)
        reply = "Your order is on its way."
        for piece in ("Your ", "order is ", "on its ", "way."):
            self.notifier.send(call.stream, {"run": call.execution_id, "text": piece})
        self.notifier.send(call.stream, {"run": call.execution_id, "end": True})
        return FakeModels({"answer": {"reply": reply}}).run(call)


def events_of(text):
    import json

    out = []
    for block in text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line
                     and not line.startswith(":"))  # fmt: skip
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


async def test_a_reply_streams_as_its_written_then_comes_as_kept(gateway, temporal, chat,
                                                                  monkeypatch):  # fmt: skip
    import agent_gateway.conversations as conv
    from agent_engine import stream_channel

    monkeypatch.setattr(conv, "STREAM_SECONDS", 4.0)
    await published(gateway, "support-chat")
    models = Streaming(gateway["db"], asyncio.get_running_loop())
    async with stack(gateway, temporal, models=models):
        chat()
        cid = (await conversation(gateway))["id"]
        member = as_role(gateway, "member")

        async def watch():
            return await gateway["client"].get(f"/v1/conversations/{cid}/stream?_=1",
                                               headers=member, timeout=30)  # fmt: skip

        watching = asyncio.create_task(watch())
        await asyncio.sleep(0.5)  # listening before the message goes
        sent = await gateway["client"].post(
            f"/v1/conversations/{cid}/messages?wait=0", headers=member,
            json={"message": "Where is it?"})  # fmt: skip
        assert sent.status_code == 202, sent.text  # wait=0: at once, and follow the stream
        answer = await watching
        assert answer.status_code == 200
        assert answer.headers["content-type"].startswith("text/event-stream")
        events = events_of(answer.text)
        assert events[0] == ("ready", {"conversation": cid, "answering": None})
        assert [d["text"] for e, d in events if e == "delta"] == [
            "Your ", "order is ", "on its ", "way."]  # fmt: skip
        [(_, reply)] = [x for x in events if x[0] == "reply"]
        assert reply["text"] == "Your order is on its way." and reply["role"] == "agent"
        assert models.streams == [stream_channel(gateway["acme"], cid)]
        bob = as_role(gateway, "member", sub="bob")
        theirs = await gateway["client"].get(f"/v1/conversations/{cid}/stream", headers=bob)
        assert theirs.status_code == 404  # someone else's: no stream, nothing heard


async def test_an_a2a_stream_carries_the_reply_as_its_written(gateway, temporal, chat,
                                                              monkeypatch):  # fmt: skip
    """ADR 0020 §6: SendStreamingMessage to a chat agent appends the reply's text to its
    `reply` artifact as it comes, then the result as usual."""
    from agent_gateway import a2a_tasks

    from .test_a2a_follow import sse
    from .test_a2a_tasks import message

    monkeypatch.setattr(a2a_tasks, "STREAM_POLL_SECONDS", 0.2)
    await published(gateway, "support-chat")
    models = Streaming(gateway["db"], asyncio.get_running_loop())
    async with stack(gateway, temporal, models=models):
        chat()
        gw = served(gateway)
        asked = message(text="Where is my order?", context_id="c-9")
        events = await sse(gw, "support-chat", "SendStreamingMessage", {"message": asked})
    results = [e["result"] for e in events]
    assert results[0]["task"]["contextId"] == "c-9"
    chunks = [r["artifactUpdate"] for r in results if "artifactUpdate" in r
              and r["artifactUpdate"]["artifact"]["name"] == "reply"]  # fmt: skip
    assert [c["artifact"]["parts"][0]["text"] for c in chunks] == [
        "Your ", "order is ", "on its ", "way."]  # fmt: skip
    assert all(c["append"] for c in chunks)
    final = [r for r in results if "statusUpdate" in r][-1]["statusUpdate"]
    assert final["status"]["state"] == "TASK_STATE_COMPLETED"
