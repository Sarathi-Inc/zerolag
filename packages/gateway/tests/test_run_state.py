"""Runs read from the database (#239): what a run read says comes from the state its
workflow saves, so no worker needs to be running to answer it, and it says the same as
the workflow itself would."""

from .test_runs import (
    TRIAGE,
    as_role,
    published,
    reminder_executors,
    stack,
    start,
    temporal,
)

__all__ = ["temporal"]  # the shared server, a fixture


async def read(gateway, run_id, *roles):
    answer = await gateway["client"].get(
        f"/v1/runs/{run_id}", headers=as_role(gateway, *(roles or ("member",)))
    )
    return answer.status_code, answer.json()


async def saved(gateway, run_id):
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        return await conn.fetchrow(
            "SELECT state, state_seq, status FROM runs WHERE execution_id = $1", run_id
        )


async def test_a_finished_run_reads_the_same_with_no_worker_running(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        run = (await start(gateway, "support-triage", TRIAGE)).json()
        assert run["status"] == "succeeded"
        code, live = await read(gateway, run["id"])
        result = await gateway["client"].get(
            f"/v1/runs/{run['id']}/result", headers=as_role(gateway, "member")
        )
    # The worker is gone. The run still reads, from what its workflow saved.
    code, after = await read(gateway, run["id"])
    assert code == 200 and after == live
    assert after["usage"]["connector_calls"] == 1
    again = await gateway["client"].get(
        f"/v1/runs/{run['id']}/result", headers=as_role(gateway, "member")
    )
    assert again.status_code == 200 and again.json() == result.json()
    assert again.json()["output"]  # the output, from the saved state
    row = await saved(gateway, run["id"])
    assert row["status"] == "succeeded" and row["state_seq"] > 1  # the workflow's, after 1
    assert b"I was charged twice" not in row["state"]  # its input isn't kept there at all


async def test_an_approval_is_read_listed_and_decided_from_the_saved_state(gateway, temporal):
    await published(gateway, "invoice-reminders")
    finance = as_role(gateway, "operator", "finance_manager", sub="fin")
    async with stack(gateway, temporal, **reminder_executors()):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        assert run["status"] == "waiting"
        row = await saved(gateway, run["id"])
        assert row["status"] == "waiting"  # the runs list knows, without anyone reading it
        [item] = (await gateway["client"].get("/v1/approvals", headers=finance)).json()["approvals"]
        assert item["run_id"] == run["id"] and "token" not in item
        done = await gateway["client"].post(
            f"/v1/runs/{run['id']}/approvals/{item['instance']}",
            headers=finance,
            json={"decision": "approved", "payload_hash": item["payload_hash"]},
        )
        assert done.status_code == 200 and done.json()["status"] == "succeeded"
    code, after = await read(gateway, run["id"])
    assert code == 200 and after["status"] == "succeeded" and after["pending"] == []


async def test_a_run_from_before_saved_state_is_still_read_from_its_workflow(gateway, temporal):
    await published(gateway, "invoice-reminders")
    async with stack(gateway, temporal, **reminder_executors()):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        async with gateway["db"].tenant(gateway["acme"]) as conn:
            await conn.execute(  # as a run admitted before #239 looks
                "UPDATE runs SET state = NULL, state_seq = 0 WHERE execution_id = $1", run["id"]
            )
        code, old = await read(gateway, run["id"])
        assert code == 200 and old["status"] == "waiting" and old["pending"]
        await gateway["client"].post(
            f"/v1/runs/{run['id']}/cancel", headers=as_role(gateway, "member")
        )


async def test_a_cancelled_run_reads_cancelled_with_no_worker_running(gateway, temporal):
    await published(gateway, "invoice-reminders")
    async with stack(gateway, temporal, **reminder_executors()):
        run = (await start(gateway, "invoice-reminders", {"customer_id": "c_1"})).json()
        assert run["status"] == "waiting"
        cancelled = await gateway["client"].post(
            f"/v1/runs/{run['id']}/cancel", headers=as_role(gateway, "member")
        )
        assert cancelled.status_code == 200
        await temporal.client.get_workflow_handle(run["id"]).result()  # it has ended
    code, after = await read(gateway, run["id"])
    assert code == 200 and after["status"] == "cancelled" and after["reason"] == "cancelled"
