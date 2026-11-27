from decimal import Decimal
from pathlib import Path

import pytest

from zerolag.config import Settings
from zerolag.models_catalog import Catalog, CatalogError, NoModelForTier, TierDisabled


def _entry(provider, api_model, tier, enabled=True, id=None):
    return f"""  - id: {id or f"{provider}/{api_model}"}
    provider: {provider}
    api_model: {api_model}
    label: {api_model}
    tier: {tier}
    enabled: {str(enabled).lower()}
    input_per_mtok: 1.0
    output_per_mtok: 2.0
    cache_read_per_mtok: 0.1
    context: 1000
    max_output: 100
    supports_tools: true
    supports_vision: false
"""


def _provider(name, wire="anthropic", extra=""):
    return f"""  {name}:
    label: {name}
    env_key: {name.upper()}_API_KEY
    base_url: https://{name}.example
    wire: {wire}
    openrouter_fallback: false
{extra}"""


_PROVIDERS = _provider("anthropic") + _provider("other", "openai")


def _write(tmp_path: Path, *entries: str, providers: str | None = None) -> Path:
    p = tmp_path / "models.yaml"
    p.write_text(
        "providers:\n"
        + (_PROVIDERS if providers is None else providers)
        + "models:\n"
        + "".join(entries)
    )
    return p


def _repo_catalog() -> Catalog:
    return Catalog.load(Settings(_env_file=None).models_config)


def test_repo_catalog_loads():
    c = _repo_catalog()
    haiku = c.get("anthropic/claude-haiku-5-5")
    sonnet = c.get("anthropic/claude-sonnet-5-5")
    opus = c.get("anthropic/claude-opus-5-5")
    assert haiku.tier == "small" and haiku.enabled
    assert haiku.long_context.threshold_tokens == 100000
    assert sonnet.tier == "standard" and sonnet.enabled
    assert opus.tier == "large" and not opus.enabled
    assert sonnet.input_per_mtok == Decimal("2.00")
    assert c.by_api_model("anthropic", "claude-sonnet-5-5") is sonnet
    assert c.by_api_model("anthropic", "nope") is None


def test_resolve_small_and_standard():
    c = _repo_catalog()
    kw = {"prefer_provider": None, "configured_providers": {"anthropic"}}
    assert c.resolve_tier("small", **kw).id == "anthropic/claude-haiku-5-5"
    assert c.resolve_tier("standard", **kw).id == "anthropic/claude-sonnet-5-5"


def test_resolve_large_refused():
    with pytest.raises(TierDisabled):
        _repo_catalog().resolve_tier(
            "large", prefer_provider=None, configured_providers={"anthropic"}
        )


def test_resolve_falls_down_never_up(tmp_path):
    kw = {"prefer_provider": None, "configured_providers": {"anthropic"}}
    small_only = Catalog.load(_write(tmp_path, _entry("anthropic", "s", "small")))
    assert small_only.resolve_tier("standard", **kw).id == "anthropic/s"
    std_only = Catalog.load(_write(tmp_path, _entry("anthropic", "t", "standard")))
    with pytest.raises(NoModelForTier):
        std_only.resolve_tier("small", **kw)


def test_resolve_unconfigured_provider():
    with pytest.raises(NoModelForTier):
        _repo_catalog().resolve_tier("small", prefer_provider=None, configured_providers=set())


def test_resolve_prefers_provider(tmp_path):
    c = Catalog.load(
        _write(tmp_path, _entry("anthropic", "a", "small"), _entry("other", "b", "small"))
    )
    got = c.resolve_tier(
        "small", prefer_provider="other", configured_providers={"anthropic", "other"}
    )
    assert got.id == "other/b"


def test_catalog_rejects_id_without_provider_prefix(tmp_path):
    p = _write(tmp_path, _entry("anthropic", "x", "small", id="other/x"))
    with pytest.raises(CatalogError, match="other/x"):
        Catalog.load(p)


def test_catalog_rejects_unknown_provider(tmp_path):
    p = _write(tmp_path, _entry("ghost", "x", "small"))
    with pytest.raises(CatalogError, match="ghost/x"):
        Catalog.load(p)


def test_catalog_rejects_bad_providers(tmp_path):
    e = _entry("anthropic", "x", "small")
    with pytest.raises(CatalogError, match="anthropic"):
        Catalog.load(_write(tmp_path, e, providers=_provider("anthropic", extra="    bogus: 1\n")))
    with pytest.raises(CatalogError, match="anthropic"):
        Catalog.load(_write(tmp_path, e, providers=_provider("anthropic", wire="grpc")))
    with pytest.raises(CatalogError, match="anthropic"):
        Catalog.load(
            _write(tmp_path, e, providers=_provider("anthropic", extra="    fee_multiplier: 0.9\n"))
        )
    p = tmp_path / "m.yaml"
    p.write_text("models:\n" + e)
    with pytest.raises(CatalogError, match="providers"):
        Catalog.load(p)


def test_repo_catalog_providers():
    c = _repo_catalog()
    assert set(c.providers) == {
        "anthropic", "openai", "moonshot", "qwen", "deepseek", "groq", "openrouter"
    }  # fmt: skip
    assert c.provider("openai").wire == "openai"
    assert c.provider("anthropic").wire == "anthropic"
    assert c.provider("openrouter").fee_multiplier == Decimal("1.06")
    assert c.provider("openai").openrouter_fallback is False
    assert c.provider("nope") is None


def test_repo_catalog_enabled_set():
    assert {m.id for m in _repo_catalog().models if m.enabled} == {
        "anthropic/claude-haiku-5-5",
        "anthropic/claude-sonnet-5-5",
        "openai/gpt-6-luna",
        "openai/gpt-6.1-terra",
        "openai/gpt-6.2-sol",
    }


def test_repo_catalog_large_and_third_party_disabled():
    for m in _repo_catalog().models:
        if m.tier == "large" or m.provider in {"moonshot", "qwen", "groq", "deepseek"}:
            assert not m.enabled, m.id


def test_openai_prices():
    sol = _repo_catalog().get("openai/gpt-6.2-sol")
    assert (sol.input_per_mtok, sol.cache_read_per_mtok, sol.output_per_mtok) == (
        Decimal("2.00"), Decimal("0.10"), Decimal("10.00"),
    )  # fmt: skip
    lc = sol.long_context
    assert lc.threshold_tokens == 272000
    assert (lc.input_per_mtok, lc.cache_read_per_mtok, lc.output_per_mtok) == (
        Decimal("4.00"), Decimal("0.20"), Decimal("15.00"),
    )  # fmt: skip


def test_api_model_may_contain_slash():
    c = _repo_catalog()
    m = c.get("groq/gpt-oss-20b")
    assert m.api_model == "openai/gpt-oss-20b"
    assert m.openrouter_model == "openai/gpt-oss-20b"
    assert c.by_api_model("groq", "openai/gpt-oss-20b") is m
    assert c.get("anthropic/claude-haiku-5-5").openrouter_model is None


def test_effective_base_url_env_override(monkeypatch):
    qwen = _repo_catalog().provider("qwen")
    monkeypatch.delenv("QWEN_BASE_URL", raising=False)
    assert qwen.effective_base_url == qwen.base_url
    monkeypatch.setenv("QWEN_BASE_URL", "https://x")
    assert qwen.effective_base_url == "https://x"


def test_catalog_rejects_unknown_key_dup_tier_price(tmp_path):
    good = _entry("anthropic", "x", "small")
    with pytest.raises(CatalogError, match="anthropic/x"):
        Catalog.load(_write(tmp_path, good + "    surprise: 1\n"))
    with pytest.raises(CatalogError, match="anthropic/x"):
        Catalog.load(_write(tmp_path, good, good))
    with pytest.raises(CatalogError, match="anthropic/x"):
        Catalog.load(_write(tmp_path, _entry("anthropic", "x", "huge")))
    with pytest.raises(CatalogError, match="anthropic/x"):
        Catalog.load(_write(tmp_path, good.replace("input_per_mtok: 1.0", "input_per_mtok: -1")))
