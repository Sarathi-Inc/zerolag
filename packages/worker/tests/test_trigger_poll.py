"""A Gmail trigger's poll (ADR 0018 §5, #242), against a mailbox that answers the
connector's own actions as the vetted piece does."""

import pytest

from agent_engine import NodeError, StepResult
from agent_spec import CanonicalError
from agent_worker.trigger_poll import Poller, PollRequest


class Mailbox:
    """profile.get, history.list and messages.get, from a list of history records."""

    def __init__(self, latest="4100"):
        self.latest, self.records, self.messages, self.calls = latest, [], {}, []
        self.lost = False

    def receive(self, history_id, ident, labels, subject="Refund please",
                sender="Customer <customer@example.net>", text="I was charged twice."):  # fmt: skip
        self.records.append({"id": history_id, "messagesAdded": [
            {"message": {"id": ident, "threadId": f"t{ident}", "labelIds": labels}}]})  # fmt: skip
        self.messages[ident] = {"id": ident, "subject": subject, "text": text,
                                "date": "2026-11-25T09:00:00.000Z",
                                "from": {"text": sender, "value": [{"address": "x"}]}}  # fmt: skip
        self.latest = history_id

    def run(self, call):
        self.calls.append((call.action, dict(call.input), call.connection_id, call.execution_id))
        if call.action == "profile.get":
            return StepResult({"emailAddress": "support@example.com", "historyId": self.latest})
        if call.action == "history.list":
            if self.lost:
                raise NodeError(CanonicalError.INVALID_INPUT, "The start history ID is too old")
            start = int(call.input["start_history_id"])
            after = [r for r in self.records if int(r["id"]) > start]
            return StepResult({"history": after[: call.input.get("max_results", 100)],
                               "historyId": self.latest})  # fmt: skip
        if call.action == "messages.get":
            return StepResult(self.messages[call.input["message_id"]])
        raise AssertionError(call.action)


class Sandboxes:
    def __init__(self):
        self.released = []

    async def release(self, tenant_id, execution_id):
        self.released.append((tenant_id, execution_id))


def request(position=None, **kw):
    return PollRequest(
        tenant_id="t1", poll_id="trgpoll:inbox.support:20261125T090000Z", owner_id="olga",
        connector="mail", connector_id="gmail", connector_version="1.0.0",
        connection_id="conn-1", package="registry.example/agents/t1/inbox@sha256:" + "a" * 64,
        position=position, **{"labels": ["INBOX", "UNREAD"], **kw},
    )  # fmt: skip


async def test_turned_on_it_starts_from_now():
    mail, boxes = Mailbox(latest="4100"), Sandboxes()
    result = await Poller(mail, boxes).poll(request())
    assert (result.position, result.messages, result.started) == ("4100", [], True)
    assert [c[0] for c in mail.calls] == ["profile.get"]  # no backfill: nothing listed
    assert mail.calls[0][2] == "conn-1"  # the agent's bound connection
    assert boxes.released == [("t1", "trgpoll:inbox.support:20261125T090000Z")]


async def test_new_messages_with_its_labels_sender_and_subject():
    mail = Mailbox(latest="4100")
    mail.receive("4105", "m1", ["INBOX", "UNREAD"])
    mail.receive("4106", "m2", ["INBOX"])  # read already: not UNREAD
    mail.receive("4107", "m3", ["INBOX", "UNREAD"], subject="Newsletter")
    mail.receive("4108", "m4", ["INBOX", "UNREAD", "Label_7"], sender="Bot <bot@example.org>")
    result = await Poller(mail).poll(request("4100", subject_contains="REFUND"))
    assert [m["id"] for m in result.messages] == ["m1", "m4"]  # m2 isn't unread; m3's subject
    m1 = result.messages[0]
    assert m1 == {"id": "m1", "thread_id": "m1", "from": "Customer <customer@example.net>",
                  "subject": "Refund please", "date": "2026-11-25T09:00:00.000Z",
                  "snippet": "I was charged twice.", "labels": ["INBOX", "UNREAD"]}  # fmt: skip
    assert result.position == "4108" and not result.gap
    fetched = [c[1]["message_id"] for c in mail.calls if c[0] == "messages.get"]
    assert fetched == ["m1", "m3", "m4"]  # only those with its labels are fetched
    only_bot = await Poller(mail).poll(request("4100", from_contains="bot@"))
    assert [m["id"] for m in only_bot.messages] == ["m4"]


async def test_a_burst_is_taken_by_the_next_polls_never_skipped():
    mail = Mailbox(latest="100")
    for n in range(1, 8):
        mail.receive(str(100 + n), f"m{n}", ["INBOX", "UNREAD"])
    seen, position, batches = [], "100", []
    for _ in range(4):
        result = await Poller(mail).poll(request(position, max_messages=3))
        seen += [m["id"] for m in result.messages]
        batches.append(len(result.messages))
        position = result.position
    assert batches == [3, 3, 1, 0]  # at most its cap each time
    assert seen == [f"m{n}" for n in range(1, 8)] and position == "107"


async def test_a_position_gmail_no_longer_keeps_starts_again_from_now():
    mail = Mailbox(latest="9000")
    mail.lost = True
    result = await Poller(mail).poll(request("12"))
    assert (result.position, result.gap, result.messages) == ("9000", True, [])


async def test_other_refusals_fail_the_poll():
    class Refusing(Mailbox):
        def run(self, call):
            raise NodeError(CanonicalError.NOT_AUTHENTICATED, "invalid authentication credentials")

    boxes = Sandboxes()
    with pytest.raises(NodeError) as raised:
        await Poller(Refusing(), boxes).poll(request("4100"))
    assert raised.value.code is CanonicalError.NOT_AUTHENTICATED
    assert boxes.released  # its sandbox goes whatever happened


async def test_a_run_gets_a_snippet_never_the_body():
    mail = Mailbox(latest="1")
    mail.receive("2", "m1", ["INBOX", "UNREAD"], text="word " * 500)
    [message] = (await Poller(mail).poll(request("1"))).messages
    assert len(message["snippet"]) <= 200 and set(message) == {
        "id", "thread_id", "from", "subject", "date", "snippet", "labels"}  # fmt: skip
