from dataclasses import replace
from pathlib import Path

import pytest

from zerolag.config import Settings
from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.routing import (
    configured_providers,
    effective_route,
    load_provider_base_urls,
    load_provider_keys,
    resolve_model_name,
)


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return Catalog.load(Settings(_env_file=None).models_config)


def test_route_direct(catalog):
    route = effective_route(catalog, catalog.get("openai/gpt-6-luna"), {"openai": "k"})
    assert route is not None
    assert route.provider.name == "openai"
    assert route.api_model == "gpt-6-luna"
    assert route.key == "k"


def test_route_openai_never_via_openrouter(catalog):
    keys = {"openrouter": "r"}
    assert effective_route(catalog, catalog.get("openai/gpt-6-luna"), keys) is None
    assert effective_route(catalog, catalog.get("anthropic/claude-haiku-5-5"), keys) is None


def test_route_openrouter_fallback(catalog):
    route = effective_route(catalog, catalog.get("moonshot/kimi-k2.7-code"), {"openrouter": "r"})
    assert route is not None
    assert route.provider.name == "openrouter"
    assert route.api_model == "moonshotai/kimi-k2.7-code"


def test_route_none_without_keys(catalog):
    assert all(effective_route(catalog, m, {}) is None for m in catalog.models)


def test_route_repr_hides_key(catalog):
    route = effective_route(catalog, catalog.get("openai/gpt-6-luna"), {"openai": "sekret-123"})
    assert "sekret-123" not in repr(route)


def test_configured_providers():
    assert configured_providers(None, {"openai": "k", "groq": ""}) == {"openai"}


def test_resolve_model_name(catalog):
    assert resolve_model_name(catalog, "claude-haiku-5-5").id == "anthropic/claude-haiku-5-5"
    assert (
        resolve_model_name(catalog, "anthropic/claude-haiku-5-5").id == "anthropic/claude-haiku-5-5"
    )
    assert resolve_model_name(catalog, "openai/gpt-6-luna").id == "openai/gpt-6-luna"
    assert resolve_model_name(catalog, "gpt-6-luna") is None
    assert resolve_model_name(catalog, "nope") is None


def test_load_provider_keys_precedence(catalog, tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=file\nGROQ_API_KEY=\n")
    keys = load_provider_keys(catalog, env_file=env_file, environ={"OPENAI_API_KEY": "env"})
    assert keys == {"openai": "env"}


def test_load_provider_keys_missing_file(catalog, tmp_path: Path):
    assert load_provider_keys(catalog, env_file=tmp_path / "none", environ={}) == {}
    assert load_provider_keys(catalog, env_file=None, environ={"GROQ_API_KEY": "g"}) == {
        "groq": "g"
    }


def test_load_provider_base_urls_from_env_file(catalog, tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("ZEROLAG_ANTHROPIC_BASE_URL=http://mock.local\n")
    urls = load_provider_base_urls(catalog, env_file=env_file, environ={})
    assert urls == {"anthropic": "http://mock.local"}
    route = effective_route(
        catalog, catalog.get("anthropic/claude-haiku-5-5"), {"anthropic": "k"}, urls
    )
    assert route.base_url == "http://mock.local"


def test_load_provider_base_urls_environ_wins(catalog, tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("ZEROLAG_ANTHROPIC_BASE_URL=http://file.local\nQWEN_BASE_URL=\n")
    environ = {"ZEROLAG_ANTHROPIC_BASE_URL": "http://env.local", "QWEN_BASE_URL": "http://q"}
    urls = load_provider_base_urls(catalog, env_file=env_file, environ=environ)
    assert urls == {"anthropic": "http://env.local", "qwen": "http://q"}
    assert load_provider_base_urls(catalog, env_file=None, environ={}) == {}


def test_route_base_url_defaults_to_catalog(catalog):
    route = effective_route(catalog, catalog.get("openai/gpt-6-luna"), {"openai": "k"})
    assert route.base_url == "https://api.openai.com/v1"
    gateway = effective_route(
        catalog,
        catalog.get("moonshot/kimi-k2.7-code"),
        {"openrouter": "r"},
        {"moonshot": "http://ignored-for-openrouter"},
    )
    assert gateway.base_url == "https://openrouter.ai/api/v1"


def test_route_honours_openrouter_fallback_false(catalog):
    model = catalog.get("moonshot/kimi-k2.7-code")
    providers = catalog.providers
    providers["moonshot"] = replace(providers["moonshot"], openrouter_fallback=False)
    strict = Catalog(catalog.models, providers)
    assert effective_route(strict, model, {"openrouter": "r"}) is None
    # its own key still routes directly
    assert effective_route(strict, model, {"moonshot": "m"}).provider.name == "moonshot"
    # the shipped catalog (fallback true) still falls back
    assert effective_route(catalog, model, {"openrouter": "r"}).provider.name == "openrouter"
