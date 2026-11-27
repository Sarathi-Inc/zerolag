from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from zerolag.models_catalog.catalog import Catalog, ModelInfo, ProviderInfo

OPENROUTER = "openrouter"
_DIRECT_ONLY = {"anthropic", "openai"}


def load_provider_keys(
    catalog: Catalog, *, env_file: Path | None, environ: Mapping[str, str]
) -> dict[str, str]:
    """Provider name -> key. The process environment beats the .env file; empty values drop."""
    file_values: Mapping[str, str | None] = {}
    if env_file is not None and Path(env_file).is_file():
        file_values = dotenv_values(env_file)
    keys: dict[str, str] = {}
    for name, provider in catalog.providers.items():
        value = environ.get(provider.env_key) or file_values.get(provider.env_key)
        if value:
            keys[name] = value
    return keys


@dataclass(frozen=True)
class Route:
    provider: ProviderInfo
    api_model: str
    key: str = field(repr=False)


def effective_route(catalog: Catalog, model: ModelInfo, keys: Mapping[str, str]) -> Route | None:
    own = catalog.provider(model.provider)
    if own is not None and keys.get(model.provider):
        return Route(own, model.api_model, keys[model.provider])
    if model.provider in _DIRECT_ONLY:
        return None
    gateway = catalog.provider(OPENROUTER)
    if model.openrouter_model and gateway is not None and keys.get(OPENROUTER):
        return Route(gateway, model.openrouter_model, keys[OPENROUTER])
    return None


def configured_providers(catalog: Catalog | None, keys: Mapping[str, str]) -> set[str]:
    return {name for name, key in keys.items() if key}


def resolve_model_name(catalog: Catalog, name: str) -> ModelInfo | None:
    return catalog.get(name) or catalog.get(f"anthropic/{name}")
