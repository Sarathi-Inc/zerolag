"""`agent-worker serve`: the deployable worker (ADR 0012 §8, #143).

Everything comes from the environment:

    TEMPORAL_ADDRESS, TEMPORAL_NAMESPACE    default 127.0.0.1:7233, dev
    AGENT_TASK_QUEUE                        default agents-standard
    WORKER_QUEUES                           which work this process does, comma-separated:
                                            runs (AGENT_TASK_QUEUE: runs and builder
                                            sessions), connections, ingestion, maintenance.
                                            Default: all. A cluster runs them apart, each
                                            scaled on its own backlog (ADR 0017 §4, #230)
    S3_ENDPOINT, OPENBAO_ADDR, OPENBAO_TOKEN    the payload store and keys (the gateway's too)
    AGENT_BUILDER_DATABASE_URL              the platform database: the ledger, provider
                                            limits, operation journal, runs index, memory
                                            and knowledge
    MODEL_PROXY_URL, MODEL_PROXY_TOKEN      every model call goes through the proxy
    EMBEDDINGS_URL                          an OpenAI-compatible /v1 for knowledge search
                                            (unset: no knowledge search)
    CONNECTOR_CATALOG                       catalog directories, comma-separated
    PIECES_LOCK                             default connectors/pieces.lock
    SANDBOX_LAUNCHER_URL, LAUNCHER_TOKEN    pieces run in each run's own sandbox, from its
                                            signed package (production)
    PIECE_RUNTIME_URL, PIECE_RUNTIME_TOKEN  without a launcher: one shared piece runtime,
                                            for development only. PIECE_RUNTIME_URL=none:
                                            no pieces here (they fail as connector errors)
    MAX_CONCURRENT_ACTIVITIES               default 16
    GRACEFUL_SECONDS                        how long a stopping worker lets its steps in
                                            flight finish (default 100; the chart gives a
                                            pod 120 to stop)
    WEBHOOK_ALLOW_HTTP, WEBHOOK_ALLOWED_NETWORKS   where webhooks may go (as the gateway's)
    AUTHORIZATION_SECONDS                   how long a recheck renews a run's authorisation
                                            for (default 3600; the gateway sets the first)

Connection secrets are read from OpenBao's KV engine (`connections`), only by workers.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
from datetime import timedelta
from typing import Any

from agent_engine.executors import StepResult

log = logging.getLogger("agent_worker.serve")


class LogEmitter:
    """Emit nodes, until webhooks deliver them (#142): accepted and logged. The payload
    isn't logged: it may hold customer data."""

    def run(self, call: Any) -> StepResult:  # emit activities are synchronous
        log.info(
            json.dumps(
                {
                    "event": "emit",
                    "tenant_id": call.tenant_id,
                    "execution_id": call.execution_id,
                    "node_id": call.node_id,
                    "destination": call.destination,
                    "payload_bytes": len(json.dumps(call.payload, default=str)),
                }
            )
        )
        return StepResult({"delivered": True})


REQUIRED = ("AGENT_BUILDER_DATABASE_URL", "OPENBAO_ADDR", "MODEL_PROXY_URL", "MODEL_PROXY_TOKEN")
WORK = ("runs", "connections", "ingestion", "maintenance")


def selected_work(value: str | None) -> list[str]:
    """WORKER_QUEUES: which of WORK this process does (all, when unset)."""
    if not value or not value.strip():
        return list(WORK)
    chosen = [w.strip() for w in value.split(",") if w.strip()]
    unknown = sorted(set(chosen) - set(WORK))
    if unknown or not chosen:
        raise ValueError(f"WORKER_QUEUES: unknown {unknown}; choose from {list(WORK)}")
    return [w for w in WORK if w in chosen]


def missing_settings(env: dict[str, str] | None = None) -> list[str]:
    """Every setting `serve` needs and doesn't have: all reported at once, before
    anything is connected."""
    env = dict(os.environ if env is None else env)
    missing = [name for name in REQUIRED if not env.get(name)]
    if env.get("SANDBOX_LAUNCHER_URL"):
        missing += [] if env.get("LAUNCHER_TOKEN") else ["LAUNCHER_TOKEN"]
    elif env.get("PIECE_RUNTIME_URL") == "none":
        pass  # said explicitly: no piece runtime (a cluster before its launcher, #232)
    elif not env.get("PIECE_RUNTIME_TOKEN"):
        missing.append("PIECE_RUNTIME_TOKEN (or SANDBOX_LAUNCHER_URL and LAUNCHER_TOKEN)")
    return missing


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        raise SystemExit(f"agent-worker serve: set {name}")
    return value


async def serve() -> int:
    missing = missing_settings()
    if missing:
        raise SystemExit("agent-worker serve: set " + ", ".join(missing))
    from agent_telemetry import setup

    setup("agent-worker")  # spans to OTEL_EXPORTER_OTLP_ENDPOINT, when it's set (#38)
    from agent_connections import ConnectionService
    from agent_connections.secrets import OpenBaoKV
    from agent_spec.catalog import load_catalog
    from platform_db import Database
    from platform_db.index import IndexStore
    from platform_db.ledger import Ledger
    from platform_db.limits import ProviderLimits
    from platform_db.memory import MemoryStore
    from platform_db.retrieval import KnowledgeRetriever
    from platform_db.runs import RunIndex

    from .a2a_push import PushDeliveries
    from .authorization import Reauthorizer
    from .cli import _keys, connect_client, openbao_token
    from .client import DEFAULT_TASK_QUEUE
    from .connectors import CatalogConnectors, PieceRuntimeClient
    from .journal import PostgresOperationJournal
    from .models import ProxyModels
    from .platform_actions import PlatformActions
    from .sandboxes import SandboxLauncher
    from .webhooks import DestinationPolicy, WebhookDeliveries
    from .worker import build_worker

    openbao = _env("OPENBAO_ADDR")
    client = await connect_client(
        os.environ.get("TEMPORAL_ADDRESS", "127.0.0.1:7233"),
        os.environ.get("TEMPORAL_NAMESPACE", "dev"),
        s3_endpoint=os.environ.get("S3_ENDPOINT"),
        openbao_addr=openbao,
    )
    db = await Database.connect(_env("AGENT_BUILDER_DATABASE_URL"), role="agent_builder_app")
    catalog = load_catalog(*_env("CONNECTOR_CATALOG", "connectors/catalog").split(","))
    connections = ConnectionService(db, OpenBaoKV(openbao, openbao_token()), catalog)

    sandboxes = None
    if os.environ.get("SANDBOX_LAUNCHER_URL"):
        sandboxes = SandboxLauncher(os.environ["SANDBOX_LAUNCHER_URL"], _env("LAUNCHER_TOKEN"))
        runtime = None
        mode = "each run's own sandbox"
    elif os.environ.get("PIECE_RUNTIME_URL") == "none":
        runtime = None
        mode = "none: piece connectors are unavailable here"
    else:
        runtime = PieceRuntimeClient(
            _env("PIECE_RUNTIME_URL", "http://127.0.0.1:8484"), _env("PIECE_RUNTIME_TOKEN")
        )
        mode = "the shared piece runtime (development only)"
    run_files = _run_files(db, openbao)  # steps' files (#244), and their text (#245)
    tika_url = os.environ.get("TIKA_URL")
    parser = None
    if tika_url:
        from .knowledge.parser import TikaParser

        parser = TikaParser(tika_url)
    renderer = None
    if os.environ.get("RENDERER_URL"):  # PDFs (#246), from the renderer with no network
        from .renderer_client import RendererClient

        renderer = RendererClient(os.environ["RENDERER_URL"], _env("RENDERER_TOKEN"))
    connectors = CatalogConnectors(
        catalog=catalog,
        connections=connections,
        runtime=runtime,
        pieces=CatalogConnectors.pieces_from_lock(_env("PIECES_LOCK", "connectors/pieces.lock")),
        sandboxes=sandboxes,
        files=run_files,
    )

    memory = MemoryStore(db)
    if os.environ.get("EMBEDDINGS_URL"):
        from .knowledge.embeddings import NOMIC_EMBED_TEXT, OpenAIEmbeddings
        from .knowledge.search import KnowledgeSearch

        # By profile: a search embeds its query with the model its index was built with.
        embeddings = OpenAIEmbeddings(os.environ["EMBEDDINGS_URL"], NOMIC_EMBED_TEXT)
        search = KnowledgeSearch(
            KnowledgeRetriever(db), IndexStore(db), {NOMIC_EMBED_TEXT.name: embeddings}
        )
        platform = PlatformActions(memory=memory, search=search, embeddings=embeddings,
                                   files=run_files, parser=parser, renderer=renderer)  # fmt: skip
    else:
        platform = PlatformActions(memory=memory, search=None, files=run_files, parser=parser,
                                   renderer=renderer)  # fmt: skip

    destinations = DestinationPolicy(  # where webhooks and A2A pushes may go (#27)
        allow_http=os.environ.get("WEBHOOK_ALLOW_HTTP") == "1",
        allowed_networks=[
            n for n in os.environ.get("WEBHOOK_ALLOWED_NETWORKS", "").split(",") if n
        ],
    )
    work = selected_work(os.environ.get("WORKER_QUEUES"))
    queue = os.environ.get("AGENT_TASK_QUEUE", DEFAULT_TASK_QUEUE)
    from .chat_stream import StreamNotifier

    worker = (
        None
        if "runs" not in work
        else build_worker(
            client,
            task_queue=queue,
            models=ProxyModels(
                _env("MODEL_PROXY_URL"),
                _env("MODEL_PROXY_TOKEN"),
                notifier=StreamNotifier(db, asyncio.get_running_loop()),  # chat replies (#251)
            ),
            connectors=connectors,
            emitter=LogEmitter(),
            journal=PostgresOperationJournal(db),
            platform=platform,
            sandboxes=sandboxes,
            ledger=Ledger(db),
            limits=ProviderLimits(db),
            runs=RunIndex(db),
            builder_db=db,  # the builder sessions' index (#162)
            builder_catalog=catalog,  # what the builder may choose from (#163)
            webhooks=WebhookDeliveries(
                db, OpenBaoKV(openbao, openbao_token(), mount="webhooks"), destinations
            ),
            # A2A push notifications (#214): the same destinations' rules, and the
            # tenant's key to open what a caller gave to authenticate them.
            pushes=PushDeliveries(db, _keys(openbao), destinations),
            authorizer=Reauthorizer(
                db, connections, seconds=float(os.environ.get("AUTHORIZATION_SECONDS", "3600"))
            ),
            max_concurrent_activities=int(os.environ.get("MAX_CONCURRENT_ACTIVITIES", "16")),
            graceful_shutdown=timedelta(seconds=float(os.environ.get("GRACEFUL_SECONDS", "100"))),
        )
    )
    # Tenant and user deletion, and retention (docs/operations/data-deletion.md, #39):
    # durable workflows on their own task queue, in the same process.
    from platform_db.deletion import Deletion

    from .cli import _store
    from .deletion import DeletionActivities, build_deletion_worker

    objects = _store(os.environ.get("S3_ENDPOINT"))
    deletions = (
        None
        if "maintenance" not in work
        else (
            build_deletion_worker(
                client,
                DeletionActivities(
                    deletion=Deletion(db),
                    objects=objects,
                    memory=memory,
                    client=client,
                    connections=connections,
                    webhook_secrets=OpenBaoKV(openbao, openbao_token(), mount="webhooks"),
                ),
            )
            if objects is not None
            else None
        )
    )
    # Connection steps the gateway asks for (#216): sign-ins and revocations, which need
    # the secrets only workers can reach. Their own queue, in the same process.
    from .connection_ops import ConnectionActivities, build_connections_worker

    connection_steps = (
        build_connections_worker(client, ConnectionActivities(connections))
        if "connections" in work
        else None
    )
    from .cli import _keys

    files_keys = _keys(openbao)  # files are encrypted as payloads are (ADR 0019 §1)
    ingestion = knowledge_worker(client, db, objects, files_keys) if "ingestion" in work else None
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    off = "off (not in WORKER_QUEUES)"
    async with (
        worker or contextlib.nullcontext(),
        connection_steps or contextlib.nullcontext(),
        deletions or contextlib.nullcontext(),
        ingestion or contextlib.nullcontext(),
    ):
        log.info(
            json.dumps(
                {
                    "event": "worker_ready",
                    "work": work,
                    "task_queue": queue if worker else off,
                    "namespace": os.environ.get("TEMPORAL_NAMESPACE", "dev"),
                    "pieces": mode,
                    "deletions": "platform-maintenance"
                    if deletions
                    else (off if "maintenance" not in work else "off (no S3_ENDPOINT)"),
                    "connections": "connections" if connection_steps else off,
                    "knowledge": "knowledge-ingestion"
                    if ingestion
                    else (off if "ingestion" not in work else "off (see TIKA_URL)"),
                }
            )
        )
        await stop.wait()
        log.info(json.dumps({"event": "worker_stopping"}))  # finishes in-flight tasks
    await db.close()
    return 0


def knowledge_worker(client, db, objects, keys=None):  # type: ignore[no-untyped-def]
    """Document ingestion (ADR 0008, #219): scan, parse, chunk and embed uploads, on the
    `knowledge-ingestion` queue. Needs object storage, Tika and ClamAV; embeddings too,
    if EMBEDDINGS_URL is set (else documents are searched by text only)."""
    tika, clamav = os.environ.get("TIKA_URL"), os.environ.get("CLAMAV_ADDR")
    if objects is None or not tika or not clamav:
        return None
    from platform_db.index import IndexStore
    from platform_db.knowledge import KnowledgeStore

    from .knowledge.activities import KnowledgeActivities, build_knowledge_worker
    from .knowledge.parser import TikaParser
    from .knowledge.scanner import ClamdScanner

    host, _, port = clamav.rpartition(":")
    index, indexer = None, None
    if os.environ.get("EMBEDDINGS_URL"):
        from .knowledge.chunker import CHUNKER_VERSION
        from .knowledge.embeddings import NOMIC_EMBED_TEXT, GenerationIndexer, OpenAIEmbeddings

        index = IndexStore(db)
        models = {NOMIC_EMBED_TEXT.name: OpenAIEmbeddings(os.environ["EMBEDDINGS_URL"],
                                                          NOMIC_EMBED_TEXT)}  # fmt: skip
        indexer = GenerationIndexer(index, models, chunker_version=CHUNKER_VERSION)
    return build_knowledge_worker(
        client,
        KnowledgeActivities(
            store=KnowledgeStore(db),
            objects=objects,
            scanner=ClamdScanner(host or "127.0.0.1", int(port or 3310)),
            parser=TikaParser(tika),
            indexer=indexer,
            index=index,
            keys=keys,  # originals encrypted at rest (#244)
        ),
        files=_file_scans(db, objects, keys, ClamdScanner(host or "127.0.0.1", int(port or 3310))),
    )


def _run_files(db, openbao):  # type: ignore[no-untyped-def]
    """Files into and out of connector steps (ADR 0019, #244): encrypted in the payload
    store with the payloads' key; a file a piece writes is scanned when ClamAV is here."""
    from platform_db.files import FileIndex

    from .cli import _keys, _store
    from .files import FileVault
    from .run_files import RunFiles

    objects = _store(os.environ.get("S3_ENDPOINT"))
    if objects is None:
        return None
    scanner = None
    if os.environ.get("CLAMAV_ADDR"):
        from .knowledge.scanner import ClamdScanner

        host, _, port = os.environ["CLAMAV_ADDR"].rpartition(":")
        scanner = ClamdScanner(host or "127.0.0.1", int(port or 3310))
    return RunFiles(FileIndex(db), FileVault(objects, _keys(openbao)), scanner)


def _file_scans(db, objects, keys, scanner):  # type: ignore[no-untyped-def]
    """Uploaded files' scans (ADR 0019 §3, #244), on the same workers as documents'."""
    from platform_db.files import FileIndex

    from .files import FileVault
    from .files_scan import FileScanActivities

    return FileScanActivities(FileIndex(db), FileVault(objects, keys), scanner)
