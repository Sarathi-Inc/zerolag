from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from zerolag.models_catalog.catalog import Catalog, ModelInfo, ProviderInfo

OPENROUTER = "openrouter"
_DIRECT_ONLY = {"anthropic", "openai"}


def _env_lookup(env_file: Path | None, environ: Mapping[str, str]):
    """name -> value: the process environment beats the .env file; empty values count as unset."""
    file_values: Mapping[str, str | None] = {}
    if env_file is not None and Path(env_file).is_file():
        file_values = dotenv_values(env_file)

    def lookup(name: str) -> str | None:
        return environ.get(name) or file_values.get(name) or None

    return lookup


def load_provider_keys(
    catalog: Catalog, *, env_file: Path | None, environ: Mapping[str, str]
) -> dict[str, str]:
    """Provider name -> key. The process environment beats the .env file; empty values drop."""
    lookup = _env_lookup(env_file, environ)
    return {
        name: value
        for name, provider in catalog.providers.items()
        if (value := lookup(provider.env_key))
    }


def load_provider_base_urls(
    catalog: Catalog, *, env_file: Path | None, environ: Mapping[str, str]
) -> dict[str, str]:
    """Provider name -> base-URL override, from the same source and precedence as the keys."""
    lookup = _env_lookup(env_file, environ)
    return {
        name: value
        for name, provider in catalog.providers.items()
        if provider.base_url_env and (value := lookup(provider.base_url_env))
    }


@dataclass(frozen=True)
class Route:
    provider: ProviderInfo
    api_model: str
    key: str = field(repr=False)
    base_url: str = ""

    def __post_init__(self) -> None:
        if not self.base_url:
            object.__setattr__(self, "base_url", self.provider.base_url)


def effective_route(
    catalog: Catalog,
    model: ModelInfo,
    keys: Mapping[str, str],
    base_urls: Mapping[str, str] | None = None,
) -> Route | None:
    base_urls = base_urls or {}
    own = catalog.provider(model.provider)
    if own is not None and keys.get(model.provider):
        url = base_urls.get(model.provider, "")
        return Route(own, model.api_model, keys[model.provider], url)
    if model.provider in _DIRECT_ONLY or (own is not None and not own.openrouter_fallback):
        return None
    gateway = catalog.provider(OPENROUTER)
    if model.openrouter_model and gateway is not None and keys.get(OPENROUTER):
        url = base_urls.get(OPENROUTER, "")
        return Route(gateway, model.openrouter_model, keys[OPENROUTER], url)
    return None


def configured_providers(catalog: Catalog | None, keys: Mapping[str, str]) -> set[str]:
    return {name for name, key in keys.items() if key}


def resolve_model_name(catalog: Catalog, name: str) -> ModelInfo | None:
    return catalog.get(name) or catalog.get(f"anthropic/{name}")
