"""The builder's API: sessions, through the gateway (ADR 0013 §3, §6, #162).

Real Postgres, a Temporal test server and a worker; the builder's model is a fake.
"""

import asyncio
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import pytest_asyncio
import yaml

from agent_engine import FakeModels
from agent_engine.executors import StepResult

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
REQUIREMENTS = {
    "goal": "Classify support messages and file urgent ones as tickets.",
    "inputs": ["message"],
    "outputs": ["category"],
    "steps": ["classify", "file a ticket"],
    "side_effects": [{"action": "create_ticket", "needs_approval": False}],
    "must_not": ["file a ticket for a non-urgent message"],
    "questions": [],
}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def as_role(gateway, *roles, sub="alice-subject", organization="acme"):
    token = gateway["issuer"].token(
        realm_access={"roles": list(roles)}, sub=sub, organization=[organization]
    )
    return bearer(token)


@pytest_asyncio.fixture(scope="module")
async def temporal():
    from temporalio.testing import WorkflowEnvironment

    from agent_worker.client import register_search_attributes

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await register_search_attributes(env.client)
        yield env


class Drafting:
    """Stands in for the roles of #163: the intake, then a draft."""

    def __init__(self, draft):
        from agent_worker.builder.session import IntakePipeline

        self.intake, self.draft = IntakePipeline(), draft

    async def turn(self, state, message, models):
        await self.intake.turn(state, message, models)
        state.draft = self.draft


@asynccontextmanager
async def builder(gateway, temporal, *, pipeline=None, sync_budget=30.0, slow=0.0):
    from agent_gateway.builder import BuilderSessions
    from agent_worker import build_worker
    from platform_db.ledger import Ledger

    def answer(call):
        time.sleep(slow)
        return StepResult(
            dict(REQUIREMENTS), cost_credits=0.01, usage={"input_tokens": 500, "output_tokens": 200}
        )

    ledger = Ledger(gateway["db"])
    await ledger.grant(gateway["acme"], 50, reason="builder tests")
    queue = f"q-{uuid.uuid4().hex[:8]}"
    gateway["app"].state.builder = BuilderSessions(
        gateway["db"],
        temporal.client,
        gateway["app"].state.registry,
        task_queue=queue,
        sync_budget=sync_budget,
    )
    async with build_worker(
        temporal.client,
        task_queue=queue,
        models=FakeModels({"intake": answer}),
        ledger=ledger,
        builder_db=gateway["db"],
        builder_pipeline=pipeline,
        max_cached_workflows=0,
    ):
        yield gateway["client"]


async def say(client, headers, session, text="Classify support messages; file urgent ones."):
    return await client.post(
        f"/v1/builder/sessions/{session}/messages", headers=headers, json={"text": text}
    )


async def test_a_publisher_builds_in_a_session_only_they_and_owners_can_see(gateway, temporal):
    async with builder(gateway, temporal) as client:
        alice = as_role(gateway, "publisher")
        assert (
            await client.post("/v1/builder/sessions", headers=as_role(gateway, "member"))
        ).status_code == 403
        made = await client.post("/v1/builder/sessions", headers=alice)
        assert made.status_code == 201, made.text
        session = made.json()["id"]
        turn = await say(client, alice, session)
        assert turn.status_code == 200, turn.text
        body = turn.json()
        assert body["requirements"]["goal"] == REQUIREMENTS["goal"]
        assert (body["turns"], body["status"]) == (1, "open")
        assert float(body["cost_credits"]) == pytest.approx(0.01)  # metered
        assert body["title"].startswith("Classify support messages")

        listed = (await client.get("/v1/builder/sessions", headers=alice)).json()["sessions"]
        assert [s["id"] for s in listed] == [session]
        bob = as_role(gateway, "publisher", sub="bob")
        assert (await client.get(f"/v1/builder/sessions/{session}", headers=bob)).status_code == 404
        assert (await client.get("/v1/builder/sessions", headers=bob)).json()["sessions"] == []
        globex = as_role(gateway, "owner", sub="gina", organization="globex")
        assert (
            await client.get(f"/v1/builder/sessions/{session}", headers=globex)
        ).status_code == 404
        owner = as_role(gateway, "owner", sub="olive")
        seen = await client.get(f"/v1/builder/sessions/{session}", headers=owner)
        assert seen.status_code == 200 and seen.json()["turns"] == 1
        await client.post(f"/v1/builder/sessions/{session}/close", headers=alice)


async def test_a_draft_is_published_through_the_usual_publishing(gateway, temporal):
    draft = yaml.safe_load((EXAMPLES / "support-triage.yaml").read_text())
    async with builder(gateway, temporal, pipeline=Drafting(draft)) as client:
        alice = as_role(gateway, "publisher")
        session = (await client.post("/v1/builder/sessions", headers=alice)).json()["id"]
        turn = (await say(client, alice, session)).json()
        assert turn["draft"]["id"] == "support-triage" and turn["grants_digest"]
        unconfirmed = await client.post(f"/v1/builder/sessions/{session}/publish", headers=alice)
        assert unconfirmed.status_code == 422  # a confirmation is required
        stale = await client.post(
            f"/v1/builder/sessions/{session}/publish", headers=alice, json={"confirm": "sha256:0"}
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["grants_digest"] == turn["grants_digest"]
        published = await client.post(
            f"/v1/builder/sessions/{session}/publish",
            headers=alice,
            json={"confirm": turn["grants_digest"]},
        )
        assert published.status_code == 201, published.text
        assert (published.json()["agent_id"], published.json()["version"]) == (
            "support-triage",
            "1.0.0",
        )
        agents = (await client.get("/v1/agents", headers=as_role(gateway, "member"))).json()[
            "agents"
        ]
        assert [a["agent_id"] for a in agents] == ["support-triage"]
        done = (await client.get(f"/v1/builder/sessions/{session}", headers=alice)).json()
        assert (done["status"], done["published"]) == ("published", "support-triage@1.0.0")
        assert (await say(client, alice, session)).status_code == 409  # it's finished


async def test_an_unsafe_draft_or_none_is_refused(gateway, temporal):
    unsafe = yaml.safe_load((EXAMPLES / "invalid" / "embedded-secret.yaml").read_text())
    async with builder(gateway, temporal, pipeline=Drafting(unsafe)) as client:
        alice = as_role(gateway, "publisher")
        session = (await client.post("/v1/builder/sessions", headers=alice)).json()["id"]
        early = await client.post(
            f"/v1/builder/sessions/{session}/publish", headers=alice, json={"confirm": "x"}
        )
        assert early.status_code == 422 and "no draft" in early.json()["error"]["message"]
        digest = (await say(client, alice, session)).json()["grants_digest"]
        refused = await client.post(
            f"/v1/builder/sessions/{session}/publish", headers=alice, json={"confirm": digest}
        )
        assert refused.status_code == 422
        assert any(i["code"] == "embedded_secret" for i in refused.json()["error"]["issues"])
        assert (await client.get(f"/v1/builder/sessions/{session}", headers=alice)).json()[
            "status"
        ] == "open"
        await client.post(f"/v1/builder/sessions/{session}/close", headers=alice)


async def test_a_slow_turn_answers_202_and_finishes(gateway, temporal):
    async with builder(gateway, temporal, sync_budget=0.3, slow=1.5) as client:
        alice = as_role(gateway, "publisher")
        session = (await client.post("/v1/builder/sessions", headers=alice)).json()["id"]
        pending = await say(client, alice, session)
        assert pending.status_code == 202 and pending.headers["Location"].endswith(session)
        during = (await client.get(f"/v1/builder/sessions/{session}", headers=alice)).json()
        assert during["pending"] == "Classify support messages; file urgent ones."  # in progress
        for _ in range(60):
            seen = (await client.get(f"/v1/builder/sessions/{session}", headers=alice)).json()
            if seen["turns"] == 1 and seen["requirements"]:
                break
            await asyncio.sleep(0.1)
        assert seen["requirements"]["goal"] == REQUIREMENTS["goal"]
        assert seen["pending"] is None  # done
        await client.post(f"/v1/builder/sessions/{session}/close", headers=alice)


async def test_a_session_that_ended_while_idle_is_closed_not_an_error(gateway, temporal):
    from agent_worker.builder.workflow import BuilderSessionWorkflow

    async with builder(gateway, temporal) as client:
        alice = as_role(gateway, "publisher")
        session = (await client.post("/v1/builder/sessions", headers=alice)).json()["id"]
        handle = temporal.client.get_workflow_handle(session)
        await handle.execute_update(BuilderSessionWorkflow.close)  # as seven idle days would
        await handle.result()
        late = await say(client, alice, session)
        assert late.status_code == 409 and "week" in late.json()["error"]["message"]
        seen = (await client.get(f"/v1/builder/sessions/{session}", headers=alice)).json()
        assert seen["status"] == "closed"  # the index caught up, and the state still reads
        closed = await client.post(f"/v1/builder/sessions/{session}/close", headers=alice)
        assert closed.json()["status"] == "closed"


async def test_the_view_explains_each_grant_for_the_permission_review(gateway, temporal):
    draft = yaml.safe_load((EXAMPLES / "support-triage.yaml").read_text())
    async with builder(gateway, temporal, pipeline=Drafting(draft)) as client:
        alice = as_role(gateway, "publisher")
        session = (await client.post("/v1/builder/sessions", headers=alice)).json()["id"]
        view = (await say(client, alice, session)).json()
        [ticket] = view["grants"]["actions"]
        assert ticket["action"] == "helpdesk.tickets.create"
        assert ticket["writes"] is True and ticket["description"]  # the catalog's own words
        assert ticket["approved_by"] == []
        assert view["grants"]["side_effects"] is True
        assert view["grants"]["knowledge"] == "none"
        assert view["grants"]["emits"] == [] and view["grants"]["approval_steps"] == []
        await client.post(f"/v1/builder/sessions/{session}/close", headers=alice)
