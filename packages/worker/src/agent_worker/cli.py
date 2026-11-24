"""`agent-worker`: run the example agents on a Temporal server.

    agent-worker demo [--address 127.0.0.1:7233] [--namespace dev] [--ui http://127.0.0.1:8080]
                      [--s3-endpoint http://127.0.0.1:8333 | --no-offload]
                      [--openbao-addr http://127.0.0.1:8200 | --no-encrypt]
    agent-worker codec-server --token TOKEN [--port 8081] [--ui-origin URL ...]

Starts a worker with scripted fake executors, runs each example spec through a
realistic scenario (including an approval and a signal), and prints a link to
each run in the Temporal web UI. Needs the local stack (deploy/compose).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

from temporalio.client import Client

from agent_engine import FakeConnectors, FakeModels, RecordingEmitter
from agent_spec import load_spec

from .client import TemporalEngine
from .payloads import (
    OffloadingCodec,
    S3ObjectStore,
    data_converter,
    is_reference,
    iter_payloads,
)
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


def _store(s3_endpoint: str | None) -> S3ObjectStore | None:
    if not s3_endpoint:
        return None
    return S3ObjectStore(
        os.environ.get("PAYLOAD_BUCKET", "agent-payloads"),
        endpoint_url=s3_endpoint,
        access_key=os.environ.get("S3_ACCESS_KEY", "local-access-key"),
        secret_key=os.environ.get("S3_SECRET_KEY", "local-secret-key-only"),
    )


def openbao_token(explicit: str | None = None) -> Any:
    """The OpenBao token to present (a string, or a source the clients call per request,
    agent_openbao): the flag; then the environment's (a Kubernetes login with
    OPENBAO_K8S_ROLE, a file, or OPENBAO_TOKEN, ADR 0017 §5); then the compose stack's
    OPENBAO_DEV_TOKEN, then the local stack's default."""
    from agent_openbao import token_source

    return (
        explicit
        or token_source()
        or os.environ.get("OPENBAO_DEV_TOKEN")
        or "dev-root-token-local-only"
    )


def _keys(openbao_addr: str | None, token: str | None = None) -> Any:
    if not openbao_addr:
        return None
    from .encryption import OpenBaoTransit

    return OpenBaoTransit(
        openbao_addr, openbao_token(token), key=os.environ.get("CODEC_KEY", "payload-codec")
    )


async def connect_client(
    address: str,
    namespace: str = "default",
    *,
    s3_endpoint: str | None = None,
    openbao_addr: str | None = None,
    openbao_token_flag: str | None = None,
    threshold: int | None = None,
) -> Client:
    """A Temporal client with the platform's data converter: large payloads offloaded
    to the object store, and every payload encrypted with the OpenBao key. Everything
    that reads or starts runs (the worker, the gateway) must use the same one."""
    store, keys = _store(s3_endpoint), _keys(openbao_addr, openbao_token_flag)
    kwargs = {} if threshold is None else {"threshold": threshold}
    converter = data_converter(store, keys=keys, **kwargs)
    from temporalio.contrib.opentelemetry import TracingInterceptor

    # One trace from the gateway's request through the workflow and its activities (#38).
    # Workers built from this client trace their workflows and activities too.
    return await Client.connect(
        address,
        namespace=namespace,
        data_converter=converter,
        interceptors=[TracingInterceptor()],
    )


async def _demo(
    address: str,
    namespace: str,
    ui: str,
    s3_endpoint: str | None,
    openbao_addr: str | None,
    openbao_token_flag: str | None = None,
) -> int:
    # 4 KiB so the demo's drafts and records are big enough to be offloaded.
    client = await connect_client(
        address,
        namespace,
        s3_endpoint=s3_endpoint,
        openbao_addr=openbao_addr,
        openbao_token_flag=openbao_token_flag,
        threshold=4096,
    )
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

    where = f"objects in {s3_endpoint}" if s3_endpoint else "inline (offloading off)"
    print(f"Ran {len(results)} agents on {address}, namespace '{namespace}'.")
    print(f"Large payloads: {where}")
    print(f"Payloads encrypted: {'yes, keys from ' + openbao_addr if openbao_addr else 'no'}\n")
    ok = True
    for name, run in results:
        ok &= run.status.value == "succeeded"
        history = await client.get_workflow_handle(run.execution_id).fetch_history()
        refs = sum(is_reference(p) for e in history.events for p in iter_payloads(e))
        print(f"  {run.status.value:<10} {name}")
        print(f"             output: {run.output}")
        print(f"             payloads offloaded from history: {refs}")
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
    demo.add_argument("--s3-endpoint", default="http://127.0.0.1:8333")
    demo.add_argument("--no-offload", action="store_true", help="keep large payloads in history")
    demo.add_argument("--openbao-addr", default="http://127.0.0.1:8200")
    demo.add_argument("--openbao-token", help="default: $OPENBAO_TOKEN or $OPENBAO_DEV_TOKEN")
    demo.add_argument("--no-encrypt", action="store_true", help="store payloads unencrypted")

    sub.add_parser(
        "serve", help="run a worker, configured from the environment (see agent_worker.serve)"
    )
    dt = sub.add_parser("delete-tenant", help="delete a tenant from every store (and wait)")
    dt.add_argument("tenant")
    fu = sub.add_parser("forget-user", help="delete a user's data in a tenant (and wait)")
    fu.add_argument("tenant")
    fu.add_argument("principal")
    sub.add_parser(
        "reapply-deletions",
        help="after a restore: delete again every tenant deleted since the backup",
    )
    codec = sub.add_parser("codec-server", help="decode payloads for the Temporal web UI")
    codec.add_argument("--token", default=os.environ.get("CODEC_TOKEN"), help="bearer token")
    codec.add_argument("--allow-anonymous", action="store_true", help="localhost only, no token")
    codec.add_argument("--port", type=int, default=8081)
    codec.add_argument(
        "--ui-origin",
        action="append",
        dest="ui_origins",
        help="allowed UI origin; repeat for several (default: both local spellings)",
    )
    codec.add_argument("--openbao-addr", default="http://127.0.0.1:8200")
    codec.add_argument("--openbao-token", help="default: $OPENBAO_TOKEN or $OPENBAO_DEV_TOKEN")
    codec.add_argument("--s3-endpoint", default="http://127.0.0.1:8333")
    codec.add_argument("--no-offload", action="store_true")

    args = parser.parse_args(argv)
    if args.command in ("delete-tenant", "forget-user", "reapply-deletions"):
        return asyncio.run(_deletions(args))
    if args.command == "serve":
        import logging

        from .serve import serve

        logging.basicConfig(level=logging.INFO, format="%(message)s")
        return asyncio.run(serve())
    if args.command == "codec-server":
        return _codec_server(args)
    endpoint = None if args.no_offload else args.s3_endpoint
    bao = None if args.no_encrypt else args.openbao_addr
    return asyncio.run(
        _demo(args.address, args.namespace, args.ui, endpoint, bao, args.openbao_token)
    )


async def _deletions(args: argparse.Namespace) -> int:
    """Start (or join) a deletion on the platform-maintenance queue, served by
    `agent-worker serve`. The same environment as serve's (TEMPORAL_ADDRESS, ...)."""
    from .deletion import delete_tenant, forget_principal, reapply_deletions

    client = await connect_client(
        os.environ.get("TEMPORAL_ADDRESS", "127.0.0.1:7233"),
        os.environ.get("TEMPORAL_NAMESPACE", "dev"),
        s3_endpoint=os.environ.get("S3_ENDPOINT"),
        openbao_addr=os.environ.get("OPENBAO_ADDR"),
    )
    if args.command == "reapply-deletions":
        from platform_db import Database

        db = await Database.connect(os.environ["AGENT_BUILDER_DATABASE_URL"])  # the owner
        try:
            started = await reapply_deletions(db, _store(os.environ.get("S3_ENDPOINT")), client)
        finally:
            await db.close()
        print(f"deleting again: {started}" if started else "nothing to delete again")
        for tenant in started:
            print(tenant, await (await delete_tenant(client, tenant)).result())
        return 0
    if args.command == "delete-tenant":
        handle = await delete_tenant(client, args.tenant)
    else:
        handle = await forget_principal(client, args.tenant, args.principal)
    print(json.dumps(await handle.result(), sort_keys=True))
    return 0


def _codec_server(args: argparse.Namespace) -> int:
    import logging

    from .codec_server import LOCAL_UI_ORIGINS, CodecServer
    from .encryption import CompositeCodec, EncryptionCodec

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    codecs: list[Any] = [EncryptionCodec(_keys(args.openbao_addr, args.openbao_token))]
    store = None if args.no_offload else _store(args.s3_endpoint)
    if store is not None:
        # The UI doesn't say which run a payload is from, so the codec server can't
        # check the tenant; it's for operators, behind its token, and audited.
        codecs.append(OffloadingCodec(store, threshold=4096, any_tenant=True))
    server = CodecServer(
        CompositeCodec(codecs),
        token=args.token,
        ui_origins=args.ui_origins or LOCAL_UI_ORIGINS,
        port=args.port,
        allow_anonymous=args.allow_anonymous,
    )
    origins = ", ".join(server.ui_origins)
    print(f"codec server on {server.address} for {origins}; audit log on stdout")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
