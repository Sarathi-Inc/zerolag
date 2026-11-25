"""Run the gateway (ADR 0012, #137).

Settings (environment):
    AGENT_BUILDER_DATABASE_URL   the platform database
    OIDC_ISSUER                  the identity provider's issuer URL (unset: API keys only)
    OIDC_AUDIENCE                the audience tokens must be for (default: agent-builder)
    OIDC_JWKS_URL                its signing keys (default: Keycloak's path under the issuer)
    OIDC_ORGANIZATION_CLAIM      default: organization
    OIDC_ROLES_CLAIM             default: realm_access.roles
    MCP_AUDIENCE                 the audience tokens for /mcp must be for (default:
                                 agent-builder-mcp): never the REST audience (ADR 0015)
    MCP_RESOURCE_URL             /mcp's public URL, as clients reach it (default:
                                 http://127.0.0.1:8480/mcp)
    A2A_AUDIENCE                 the audience tokens for /a2a must be for (default:
                                 agent-builder-a2a): never the REST or MCP one (ADR 0016)
    A2A_BASE_URL                 the gateway's public URL, for agents' cards (default:
                                 http://127.0.0.1:8480)
    A2A_SYNC_SECONDS             how long SendMessage waits for its run (default 20)
    MCP_SYNC_SECONDS             how long an MCP call waits for its run before answering
                                 with its handle (default 20)
    MCP_ALLOWED_HOSTS            Host values /mcp serves besides its URL's own (and any
                                 port on loopback, when served there); `host:*` for any port
    MCP_ALLOWED_ORIGINS          browser origins /mcp accepts besides its own; requests
                                 without an Origin (apps, not browsers) are unaffected
    GATEWAY_HOST / GATEWAY_PORT  default 127.0.0.1:8480
    GATEWAY_CATALOG              connector catalog directories, comma-separated
                                 (default connectors/catalog)
    GATEWAY_RATES                the rate card (rates.yaml): publishing refuses unpriced models
    GATEWAY_MODELS               the model catalog (models.yaml): publishing refuses others
    GATEWAY_SYNC_SECONDS         how long create_run waits for a run to settle (default 10)
    GATEWAY_CALLER_RPM           requests a minute per caller, unless a tenant has its own
                                 (default 120; 0: unlimited)
    GATEWAY_MAX_ACTIVE_RUNS      active runs per tenant, unless it has its own (default 100)
    WEBHOOK_ALLOW_HTTP           1: let webhooks use plain http (local receivers only)
    WEBHOOK_ALLOWED_NETWORKS     internal networks webhooks may reach, comma-separated
                                 (an on-premises receiver); metadata addresses never
    OPENBAO_WEBHOOKS_TOKEN       a token under the webhooks-gateway policy (default:
                                 OPENBAO_TOKEN)
    OPENBAO_CONNECTIONS_TOKEN    a token under the connections-gateway policy: writes a typed-in
                                 API key, can't read or overwrite one (default:
                                 OPENBAO_TOKEN; neither: API-key connections are refused).
                                 OAuth sign-ins run on workers
    CONNECTIONS_REDIRECT_URI     where providers send a person after signing in: the UI's
                                 callback page (default http://localhost:3000/connections/callback)
    BUILDER_SESSION_CREDITS      what one builder session may spend (default 5)
    BUILDER_SYNC_SECONDS         how long a builder message waits for its turn (default 120)
    GATEWAY_AUTHORIZATION_SECONDS  how long a run's authorisation lasts before it's
                                 rechecked (default 3600)
    TEMPORAL_ADDRESS             default 127.0.0.1:7233
    TEMPORAL_NAMESPACE           default: dev (the local stack's; the workers' must match)
    AGENT_TASK_QUEUE             the workers' task queue (default: agents-standard)
    S3_ENDPOINT, OPENBAO_ADDR    the payload store and keys: the same as the workers'
    PACKAGE_PUBLIC_KEY           the key packages are signed with: a file, the PEM, or
                                 openbao://<transit key> (read with this gateway's OpenBao
                                 login); unset, runs start from the published spec
                                 (development)
    PACKAGE_REGISTRY             host[:port]: build, push and sign each published version's
                                 package there (ADR 0010, #235); unset, nothing is built
    PACKAGE_BASE                 the sandbox runtime base, by digest (any registry it can read)
    PACKAGE_SIGNING_KEY          the OpenBao transit key that signs (default: agent-packages);
                                 this gateway's OpenBao login needs agent-packages-signer
    PACKAGE_PLATFORM             default linux/amd64: the cluster's nodes'
    PACKAGE_INSECURE_REGISTRIES  registries reached over plain HTTP (an in-cluster evaluation
                                 one), comma-separated; never by default
    AGENT_BUILDER_REGISTRY_USER, AGENT_BUILDER_REGISTRY_PASSWORD   for PACKAGE_REGISTRY
    PIECES_LOCK, PACKAGE_PIECES_DIR, PACKAGE_PIECES_META   the vetted piece bundles and their
                                 provenance (the image's, by default)
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

import uvicorn

from .app import create_app
from .identity import Authenticator, OidcVerifier


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    issuer = os.environ.get("OIDC_ISSUER")
    verifier = (
        OidcVerifier(
            issuer,
            os.environ.get("OIDC_AUDIENCE", "agent-builder"),
            jwks_url=os.environ.get("OIDC_JWKS_URL"),
            organization_claim=os.environ.get("OIDC_ORGANIZATION_CLAIM", "organization"),
            roles_claim=os.environ.get("OIDC_ROLES_CLAIM", "realm_access.roles"),
        )
        if issuer
        else None
    )

    mcp_verifier = (
        OidcVerifier(
            issuer,
            os.environ.get("MCP_AUDIENCE", "agent-builder-mcp"),
            jwks_url=os.environ.get("OIDC_JWKS_URL"),
            organization_claim=os.environ.get("OIDC_ORGANIZATION_CLAIM", "organization"),
            roles_claim=os.environ.get("OIDC_ROLES_CLAIM", "realm_access.roles"),
        )
        if issuer
        else None
    )
    a2a_verifier = (
        OidcVerifier(
            issuer,
            os.environ.get("A2A_AUDIENCE", "agent-builder-a2a"),
            jwks_url=os.environ.get("OIDC_JWKS_URL"),
            organization_claim=os.environ.get("OIDC_ORGANIZATION_CLAIM", "organization"),
            roles_claim=os.environ.get("OIDC_ROLES_CLAIM", "realm_access.roles"),
        )
        if issuer
        else None
    )
    from agent_telemetry import setup

    setup("agent-gateway")  # spans to OTEL_EXPORTER_OTLP_ENDPOINT, when it's set (#38)

    @asynccontextmanager
    async def lifespan(app):  # type: ignore[no-untyped-def]
        from platform_db import Database

        db = await Database.connect(
            os.environ["AGENT_BUILDER_DATABASE_URL"], role="agent_builder_app"
        )
        app.state.db = db
        app.state.authenticator = Authenticator(db, verifier)
        app.state.registry = registry_from_env(db)
        app.state.callers = callers_from_env(db)
        app.state.webhooks = webhooks_from_env(db)
        app.state.runs = await runs_from_env(db, app.state.registry, app.state.callers)
        from platform_db.triggers import TriggerStore

        from .triggers import Triggers

        app.state.files = files_from_env(db, app.state.runs)
        app.state.conversations = conversations_from_env(db, app.state.runs)
        app.state.triggers = Triggers(  # ADR 0018: schedules in Temporal, firings by agent-triggers
            app.state.registry,
            app.state.runs.client,
            TriggerStore(db),
            authorization_days=float(os.environ.get("TRIGGERS_AUTHORIZATION_DAYS", "30")),
        )
        app.state.connections = connections_from_env(db, app.state.registry, app.state.runs)
        app.state.memories, app.state.knowledge = memory_and_knowledge(db, app.state.runs)
        from .builder import BuilderSessions

        app.state.builder = BuilderSessions(  # the chat builder (ADR 0013, #162)
            db,
            app.state.runs.client,
            app.state.registry,
            task_queue=app.state.runs.task_queue,
            budget_credits=float(os.environ.get("BUILDER_SESSION_CREDITS", "5")),
            sync_budget=float(os.environ.get("BUILDER_SYNC_SECONDS", "120")),
        )
        mcp.authenticator = Authenticator(db, mcp_verifier)
        mcp.callers = app.state.callers
        mcp.registry = app.state.registry
        mcp.runs = app.state.runs
        mcp.conversations = app.state.conversations  # chat agents (ADR 0020 §5)
        a2a.authenticator = Authenticator(db, a2a_verifier)
        a2a.callers, a2a.registry, a2a.runs = app.state.callers, app.state.registry, app.state.runs
        a2a.conversations = app.state.conversations  # chat agents (ADR 0020 §5)
        a2a.pushes = _push_configs(db)  # push notifications (#214)
        try:
            async with mcp.run():
                yield
        finally:
            await db.close()

    from .mcp import McpAdapter

    # Its authenticator and rate limits need the database: set at startup, above.
    mcp = McpAdapter(
        None,  # type: ignore[arg-type]
        resource_url=os.environ.get("MCP_RESOURCE_URL", "http://127.0.0.1:8480/mcp"),
        sync_seconds=float(os.environ.get("MCP_SYNC_SECONDS", "20")),
        allowed_hosts=_listed("MCP_ALLOWED_HOSTS"),
        allowed_origins=_listed("MCP_ALLOWED_ORIGINS"),
        authorization_servers=(issuer,) if issuer else (),
    )
    from .a2a import A2AAdapter

    a2a = A2AAdapter(
        None,  # type: ignore[arg-type]  # set at startup, with the database
        base_url=os.environ.get("A2A_BASE_URL", "http://127.0.0.1:8480"),
        issuer=issuer,
        sync_seconds=float(os.environ.get("A2A_SYNC_SECONDS", "20")),
    )
    uvicorn.run(
        create_app(lifespan=lifespan, mcp=mcp, a2a=a2a),
        host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
        port=int(os.environ.get("GATEWAY_PORT", "8480")),
        proxy_headers=True,
        log_level="info",
    )


def _listed(name: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in os.environ.get(name, "").split(",") if v.strip())


def registry_from_env(db, *, builds=True):  # type: ignore[no-untyped-def]
    """The registry. `builds=False` for processes that never publish (the triggers
    worker): no package builder, so no signing key."""
    import yaml

    from agent_spec.catalog import load_catalog

    from .registry import Registry

    rates = models = None
    if os.environ.get("GATEWAY_RATES"):
        from agent_engine.rates import RateCard

        with open(os.environ["GATEWAY_RATES"]) as f:
            rates = RateCard.parse(yaml.safe_load(f))
    if os.environ.get("GATEWAY_MODELS"):
        from agent_model_proxy import ModelCatalog

        models = ModelCatalog.load(os.environ["GATEWAY_MODELS"])
    catalog = load_catalog(*os.environ.get("GATEWAY_CATALOG", "connectors/catalog").split(","))
    builder = package_builder(catalog) if builds else None
    return Registry(db, catalog, rates=rates, models=models, builder=builder)


def package_builder(catalog, env=None):  # type: ignore[no-untyped-def]
    """Builds each published version's package, when the deployment has a registry (#235)."""
    from pathlib import Path

    env = os.environ if env is None else env
    host = env.get("PACKAGE_REGISTRY")
    if not host:
        return None
    from agent_openbao import token_source
    from agent_packaging import ImageRef, OpenBaoKey

    from .packages import PackageBuilder

    base = env.get("PACKAGE_BASE", "")
    try:
        if ImageRef.parse(base).digest is None:
            raise ValueError("not by digest")
    except ValueError as exc:
        raise SystemExit(f"PACKAGE_BASE must be the runtime base by digest ({exc})") from None
    address = env.get("OPENBAO_ADDR", "")
    token = token_source(env, address=address)
    if not address or token is None:
        raise SystemExit(
            "PACKAGE_REGISTRY needs OpenBao to sign with: set OPENBAO_ADDR and a login"
        )
    root = Path(env.get("PACKAGE_PIECES_ROOT", "/etc/agent-builder"))
    return PackageBuilder(
        catalog=catalog,
        registry_host=host,
        base=base,
        pieces_lock=Path(env.get("PIECES_LOCK", root / "pieces.lock")),
        pieces_dir=Path(env.get("PACKAGE_PIECES_DIR", root / "pieces")),
        pieces_meta=Path(env.get("PACKAGE_PIECES_META", root / "pieces-meta")),
        signing_key=OpenBaoKey(env.get("PACKAGE_SIGNING_KEY", "agent-packages"), address, token),
        platform=env.get("PACKAGE_PLATFORM", "linux/amd64"),
        registry_user=env.get("AGENT_BUILDER_REGISTRY_USER"),
        registry_password=env.get("AGENT_BUILDER_REGISTRY_PASSWORD"),
        insecure_registries=tuple(
            x.strip() for x in env.get("PACKAGE_INSECURE_REGISTRIES", "").split(",") if x.strip()
        ),
    )


def package_verification(env=None):  # type: ignore[no-untyped-def]
    """(public key, registry, cosign) runs' packages are verified with, or Nones."""
    env = os.environ if env is None else env
    value = env.get("PACKAGE_PUBLIC_KEY")
    if not value:
        return None, None, None
    from agent_openbao import token_source
    from agent_packaging import Cosign, Registry, load_public_key, tools

    address = env.get("OPENBAO_ADDR")
    key = load_public_key(value, address=address, token=token_source(env, address=address))
    insecure = tuple(
        x.strip() for x in env.get("PACKAGE_INSECURE_REGISTRIES", "").split(",") if x.strip()
    )
    registry = None
    if env.get("PACKAGE_REGISTRY"):
        registry = Registry(
            env["PACKAGE_REGISTRY"],
            username=env.get("AGENT_BUILDER_REGISTRY_USER"),
            password=env.get("AGENT_BUILDER_REGISTRY_PASSWORD"),
            insecure=env["PACKAGE_REGISTRY"] in insecure,
        )
    return key, registry, Cosign(tools.cosign(), insecure_registries=insecure)


class _NoSecrets:
    """The gateway never reads or writes connection secrets: only the workers do. The
    connection service is given this, so a mistake can't reach them either."""

    async def read(self, path: str):  # type: ignore[no-untyped-def]
        raise PermissionError("the gateway has no access to secrets")

    write = delete = list = read  # type: ignore[assignment]


def conversations_from_env(db, runs):  # type: ignore[no-untyped-def]
    """Chat agents' conversations (ADR 0020): transcripts encrypted with the platform's
    key service, as files and payloads are."""
    from agent_worker.cli import _keys
    from platform_db.conversations import ConversationStore

    from .conversations import Conversations

    return Conversations(ConversationStore(db), runs, _keys(os.environ.get("OPENBAO_ADDR")))


def files_from_env(db, runs):  # type: ignore[no-untyped-def]
    """Files (ADR 0019, #244): bytes encrypted in the payload store, with the same key."""
    from agent_worker.cli import _keys, _store
    from agent_worker.files import FileVault
    from platform_db.files import FileIndex

    from .files import Files

    objects = _store(os.environ.get("S3_ENDPOINT"))
    if objects is None:
        return None
    vault = FileVault(objects, _keys(os.environ.get("OPENBAO_ADDR")))
    max_bytes = int(os.environ.get("FILES_MAX_BYTES", "0")) or None
    return Files(FileIndex(db), vault, runs.client, runs, max_bytes=max_bytes)


def _push_configs(db):  # type: ignore[no-untyped-def]
    """A2A push configs (#214): their URLs checked as webhooks' are, and what a client
    gives to authenticate them sealed with the tenant's key."""
    from agent_worker.cli import _keys

    from .a2a_push import PushConfigs

    return PushConfigs(db, _keys(os.environ.get("OPENBAO_ADDR")), webhook_policy_from_env())


def webhook_policy_from_env():  # type: ignore[no-untyped-def]
    from agent_worker.webhooks import DestinationPolicy

    networks = [n for n in os.environ.get("WEBHOOK_ALLOWED_NETWORKS", "").split(",") if n]
    return DestinationPolicy(
        allow_http=os.environ.get("WEBHOOK_ALLOW_HTTP") == "1", allowed_networks=networks
    )


def webhooks_from_env(db):  # type: ignore[no-untyped-def]
    from agent_connections.secrets import OpenBaoKV
    from agent_openbao import token_source

    from .hooks import Webhooks

    token = os.environ.get("OPENBAO_WEBHOOKS_TOKEN") or token_source() or ""
    secrets = OpenBaoKV(
        os.environ.get("OPENBAO_ADDR", "http://127.0.0.1:8200"), token, mount="webhooks"
    )
    return Webhooks(db, secrets, webhook_policy_from_env())


def connections_from_env(db, registry, runs):  # type: ignore[no-untyped-def]
    from agent_connections.secrets import OpenBaoKV
    from agent_openbao import token_source
    from agent_worker.connection_ops import TemporalConnectionOps

    from .connections import Connections

    token = os.environ.get("OPENBAO_CONNECTIONS_TOKEN") or token_source()
    keys = (
        OpenBaoKV(os.environ.get("OPENBAO_ADDR", "http://127.0.0.1:8200"), token) if token else None
    )
    return Connections(
        db,
        registry.catalog,
        TemporalConnectionOps(runs.client),
        redirect_uri=os.environ.get(
            "CONNECTIONS_REDIRECT_URI", "http://localhost:3000/connections/callback"
        ),
        key_secrets=keys,
    )


def memory_and_knowledge(db, runs):  # type: ignore[no-untyped-def]
    """#219. Uploads go to object storage (the payload store's S3, under the tenant's
    prefix) and are ingested by workers; without S3_ENDPOINT, sources can be listed
    and managed but not uploaded to or deleted."""
    from agent_worker.cli import _store
    from agent_worker.deletion import delete_source
    from agent_worker.knowledge.activities import Ingestion
    from platform_db.knowledge import KnowledgeStore

    from .knowledge import Knowledge
    from .memory import Memories

    objects = _store(os.environ.get("S3_ENDPOINT"))
    from agent_worker.cli import _keys

    keys = _keys(os.environ.get("OPENBAO_ADDR"))  # originals encrypted at rest (#244)
    ingestion = Ingestion(runs.client, KnowledgeStore(db), objects, keys=keys) if objects else None

    async def delete(tenant_id: str, source_id: str):  # type: ignore[no-untyped-def]
        return await delete_source(runs.client, tenant_id, source_id)

    return Memories(db), Knowledge(db, ingestion=ingestion, delete=delete if objects else None)


def callers_from_env(db):  # type: ignore[no-untyped-def]
    from platform_db.callers import CallerLimits

    rpm = float(os.environ.get("GATEWAY_CALLER_RPM", "120"))
    active = int(os.environ.get("GATEWAY_MAX_ACTIVE_RUNS", "100"))
    return CallerLimits(db, requests_per_minute=rpm or None, max_active_runs=active or None)


async def runs_from_env(db, registry, callers=None):  # type: ignore[no-untyped-def]
    from agent_connections import ConnectionService
    from agent_worker import DEFAULT_TASK_QUEUE
    from agent_worker.cli import connect_client
    from platform_db.files import FileIndex
    from platform_db.ledger import Ledger
    from platform_db.runs import RunIndex

    from .runs import Runs

    client = await connect_client(
        os.environ.get("TEMPORAL_ADDRESS", "127.0.0.1:7233"),
        os.environ.get("TEMPORAL_NAMESPACE", "dev"),
        s3_endpoint=os.environ.get("S3_ENDPOINT"),
        openbao_addr=os.environ.get("OPENBAO_ADDR"),
    )
    package_key, package_registry, package_cosign = package_verification()
    return Runs(
        registry,
        client,
        RunIndex(db),
        catalog=registry.catalog,
        task_queue=os.environ.get("AGENT_TASK_QUEUE", DEFAULT_TASK_QUEUE),
        rate_card=registry.rates,
        connections=ConnectionService(db, _NoSecrets(), registry.catalog),
        ledger=Ledger(db),
        package_key=package_key,
        package_registry=package_registry,
        package_cosign=package_cosign,
        files=FileIndex(db),
        callers=callers,
        sync_budget=float(os.environ.get("GATEWAY_SYNC_SECONDS", "10")),
        authorization_seconds=float(os.environ.get("GATEWAY_AUTHORIZATION_SECONDS", "3600")),
    )


if __name__ == "__main__":
    main()
