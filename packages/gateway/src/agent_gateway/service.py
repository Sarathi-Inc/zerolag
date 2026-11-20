"""Run the gateway (ADR 0012, #137).

Settings (environment):
    AGENT_BUILDER_DATABASE_URL   the platform database
    OIDC_ISSUER                  the identity provider's issuer URL (unset: API keys only)
    OIDC_AUDIENCE                the audience tokens must be for (default: agent-builder)
    OIDC_JWKS_URL                its signing keys (default: Keycloak's path under the issuer)
    OIDC_ORGANIZATION_CLAIM      default: organization
    OIDC_ROLES_CLAIM             default: realm_access.roles
    GATEWAY_HOST / GATEWAY_PORT  default 127.0.0.1:8480
    GATEWAY_CATALOG              connector catalog directories, comma-separated
                                 (default connectors/catalog)
    GATEWAY_RATES                the rate card (rates.yaml): publishing refuses unpriced models
    GATEWAY_MODELS               the model catalog (models.yaml): publishing refuses others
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

    @asynccontextmanager
    async def lifespan(app):  # type: ignore[no-untyped-def]
        from platform_db import Database

        db = await Database.connect(
            os.environ["AGENT_BUILDER_DATABASE_URL"], role="agent_builder_app"
        )
        app.state.db = db
        app.state.authenticator = Authenticator(db, verifier)
        app.state.registry = registry_from_env(db)
        try:
            yield
        finally:
            await db.close()

    uvicorn.run(
        create_app(lifespan=lifespan),
        host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
        port=int(os.environ.get("GATEWAY_PORT", "8480")),
        proxy_headers=True,
        log_level="info",
    )


def registry_from_env(db):  # type: ignore[no-untyped-def]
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
    return Registry(db, catalog, rates=rates, models=models)


if __name__ == "__main__":
    main()
