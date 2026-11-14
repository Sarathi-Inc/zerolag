"""`agent-worker`: run the example agents on a Temporal server.

    agent-worker demo [--address 127.0.0.1:7233] [--namespace dev] [--ui http://127.0.0.1:8080]

Starts a worker with scripted fake executors, runs each example spec through a
realistic scenario (including an approval and a signal), and prints a link to
each run in the Temporal web UI. Needs the local stack (deploy/compose).
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from pathlib import Path
from typing import Any

from temporalio.client import Client

from agent_engine import FakeConnectors, FakeModels, RecordingEmitter
from agent_spec import load_spec

from .client import TemporalEngine
from .worker import build_worker

EXAMPLES = Path(__file__).resolve().parents[4] / "examples"


def _fakes() -> dict[str, Any]:
    return {
        "models": FakeModels(
            {
                "classify": {"category": "billing", "urgent": True},
                "summarise": {"brief": "Acme is a growing account with no overdue invoices."},
                "draft": lambda c: {
                    "subject": f"Reminder: invoice {c.input['invoice']['invoice_id']}",
                    "body": "A friendly reminder that this invoice is now due.",
                },
            }
        ),
        "connectors": FakeConnectors(
            {
                "file_ticket": {"ticket_id": "T-1001"},
                "get_account": {"name": "Acme", "owner": "u_42"},
                "list_invoices": {"invoices": []},
                "list_overdue": {
                    "invoices": [
                        {"invoice_id": "inv_1", "amount_due": 120.0, "currency": "USD"},
                        {"invoice_id": "inv_2", "amount_due": 75.5, "currency": "USD"},
                    ]
                },
                "send": {"sent": True},
            }
        ),
        "emitter": RecordingEmitter(),
    }


async def _demo(address: str, namespace: str, ui: str) -> int:
    client = await Client.connect(address, namespace=namespace)
    queue = f"agents-demo-{uuid.uuid4().hex[:6]}"
    tag = uuid.uuid4().hex[:6]
    results: list[tuple[str, Any]] = []

    def engine(name: str) -> TemporalEngine:
        counter = iter(range(1, 100))
        return TemporalEngine(
            client,
            load_spec(EXAMPLES / f"{name}.yaml"),
            task_queue=queue,
            new_id=lambda: f"demo-{name}-{tag}-{next(counter)}",
        )

    async with build_worker(client, task_queue=queue, **_fakes()):
        triage = await engine("support-triage").start(
            {"message": "I was charged twice this month", "customer_email": "ana@example.com"}
        )
        results.append(("support-triage", triage))

        brief = await engine("account-brief").start({"account_id": "acct_7"})
        results.append(("account-brief", brief))

        reminders = engine("invoice-reminders")
        waiting = await reminders.start({"customer_id": "cust_3"})
        pending = waiting.pending[0]
        approved = await reminders.approve(
            waiting.execution_id,
            pending["instance"],
            token=pending["token"],
            decision="approved",
            approver="demo-finance-manager",
            role="finance_manager",
            payload_hash=pending["payload_hash"],
        )
        results.append(("invoice-reminders (approved)", approved))

        orders = engine("order-status-follow-up")
        waiting = await orders.start({"order_id": "ord_9", "priority": "express"})
        shipped = await orders.signal(
            waiting.execution_id,
            waiting.pending[0]["instance"],
            token=waiting.pending[0]["token"],
            signal="order_shipped",
            payload={"carrier": "DHL"},
        )
        results.append(("order-status-follow-up (signalled)", shipped))

    print(f"Ran {len(results)} agents on {address}, namespace '{namespace}':\n")
    ok = True
    for name, run in results:
        ok &= run.status.value == "succeeded"
        print(f"  {run.status.value:<10} {name}")
        print(f"             output: {run.output}")
        print(f"             {ui}/namespaces/{namespace}/workflows/{run.execution_id}\n")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent-worker", description="Agent Builder Temporal worker"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo", help="run the example agents on a Temporal server")
    demo.add_argument("--address", default="127.0.0.1:7233")
    demo.add_argument("--namespace", default="dev")
    demo.add_argument("--ui", default="http://127.0.0.1:8080")
    args = parser.parse_args(argv)
    return asyncio.run(_demo(args.address, args.namespace, args.ui))


if __name__ == "__main__":
    raise SystemExit(main())
