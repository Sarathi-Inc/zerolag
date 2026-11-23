"""The local stack's model catalog and rate card (deploy/model-proxy, ADR 0013 §4, #165, #166)."""

from pathlib import Path

import yaml

from agent_model_proxy import ModelCatalog

DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "model-proxy"


def test_the_builder_is_claude_sonnet_priced_with_its_key_in_openbao():
    catalog = ModelCatalog.load(DEPLOY / "models.yaml")
    provider, model = catalog.get("builder", "builder")
    assert (provider.type, model.served) == ("anthropic", "claude-sonnet-5-5")  # #166
    assert provider.api_key_secret == "model-providers/anthropic"
    assert provider.base_url == "https://api.anthropic.com"
    rates = yaml.safe_load((DEPLOY / "rates.yaml").read_text())
    [rate] = [
        m for m in rates["models"] if (m["provider"], m["model_id"]) == ("builder", "builder")
    ]
    assert (rate["input_per_1k"], rate["output_per_1k"]) == (0.002, 0.01)  # $2 / $10 per M


HOSTED = {"builder", "anthropic"}  # by choice: the builder's model (#166), agents' (#199)


def test_every_model_is_priced_and_only_the_chosen_ones_leave_the_stack():
    catalog = yaml.safe_load((DEPLOY / "models.yaml").read_text())
    rates = yaml.safe_load((DEPLOY / "rates.yaml").read_text())
    priced = {(m["provider"], m["model_id"]) for m in rates["models"]}
    for model in catalog["models"]:
        assert (model["provider"], model["model_id"]) in priced, model  # nothing unmetered
    for provider in ModelCatalog.load(DEPLOY / "models.yaml").providers.values():
        if provider.name in HOSTED:
            assert provider.type == "anthropic", provider.name
            assert provider.api_key_secret == "model-providers/anthropic", provider.name
            continue
        assert provider.api_key_secret is None, provider.name  # everything else: in the stack
        assert provider.base_url.startswith("http://ollama:"), provider.name


def test_agents_run_on_claude_haiku_by_default_at_its_list_price():
    """#199: low effort, no thinking, no fallbacks; its window held to 100K, where its
    lower rate applies, so the rate card's one price is the price."""
    catalog = ModelCatalog.load(DEPLOY / "models.yaml")
    _, model = catalog.get("anthropic", "claude-haiku-5-5")
    assert (model.effort, model.thinking, model.min_output_tokens, model.fallbacks) == (
        "low",
        "disabled",
        0,
        False,
    )
    assert model.context_window == 100_000
    rates = yaml.safe_load((DEPLOY / "rates.yaml").read_text())
    first = rates["models"][0]  # the builder's default for agents
    assert (first["provider"], first["model_id"]) == ("anthropic", "claude-haiku-5-5")
    assert (first["input_per_1k"], first["output_per_1k"]) == (0.0001, 0.0005)  # $0.10/$0.50


def test_a_base_url_may_name_where_a_provider_runs(monkeypatch):
    import pytest

    from agent_model_proxy.catalog import CatalogError

    monkeypatch.setenv("MODEL_HOST_URL", "http://host.docker.internal:11434/v1")
    catalog = ModelCatalog.parse(
        {
            "providers": {"p": {"type": "openai_compatible", "base_url": "${MODEL_HOST_URL}"}},
            "models": [],
        }
    )
    assert catalog.providers["p"].base_url == "http://host.docker.internal:11434/v1"
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    with pytest.raises(CatalogError, match="NOT_SET_ANYWHERE"):
        ModelCatalog.parse(
            {"providers": {"p": {"type": "openai_compatible", "base_url": "${NOT_SET_ANYWHERE}"}}}
        )
