"""The local stack's model catalog and rate card (deploy/model-proxy, ADR 0013 §4, #165)."""

from pathlib import Path

import yaml

from agent_model_proxy import ModelCatalog

DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "model-proxy"


def test_the_builder_alias_is_served_by_an_open_model_and_priced():
    catalog = ModelCatalog.load(DEPLOY / "models.yaml")
    provider, model = catalog.get("builder", "builder")
    assert model.served == "qwen2.5:14b-instruct-q4_K_M"  # Apache-2.0, on the stack's Ollama
    assert provider.base_url.startswith("http://ollama:")
    rates = yaml.safe_load((DEPLOY / "rates.yaml").read_text())
    priced = {(m["provider"], m["model_id"]) for m in rates["models"]}
    assert ("builder", "builder") in priced


def test_every_model_is_priced_and_none_leaves_the_stack_by_default():
    catalog = yaml.safe_load((DEPLOY / "models.yaml").read_text())
    rates = yaml.safe_load((DEPLOY / "rates.yaml").read_text())
    priced = {(m["provider"], m["model_id"]) for m in rates["models"]}
    for model in catalog["models"]:
        assert (model["provider"], model["model_id"]) in priced, model  # nothing unmetered
    for name, provider in catalog["providers"].items():
        assert "api_key_secret" not in provider, name  # frontier providers are opt-in
    for provider in ModelCatalog.load(DEPLOY / "models.yaml").providers.values():
        assert provider.base_url.startswith("http://ollama:"), provider.name  # in the stack


def test_a_base_url_may_name_where_a_provider_runs(monkeypatch):
    import pytest

    from agent_model_proxy.catalog import CatalogError

    monkeypatch.setenv("BUILDER_MODEL_URL", "http://host.docker.internal:11434/v1")
    provider, _ = ModelCatalog.load(DEPLOY / "models.yaml").get("builder", "builder")
    assert provider.base_url == "http://host.docker.internal:11434/v1"  # a Mac's own Ollama
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    with pytest.raises(CatalogError, match="NOT_SET_ANYWHERE"):
        ModelCatalog.parse(
            {"providers": {"p": {"type": "openai_compatible", "base_url": "${NOT_SET_ANYWHERE}"}}}
        )
