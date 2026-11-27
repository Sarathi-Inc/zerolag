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


def _write(tmp_path: Path, *entries: str) -> Path:
    p = tmp_path / "models.yaml"
    p.write_text("models:\n" + "".join(entries))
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


def test_catalog_rejects_bad_entry(tmp_path):
    p = _write(tmp_path, _entry("anthropic", "x", "small", id="anthropic/wrong"))
    with pytest.raises(CatalogError, match="anthropic/wrong"):
        Catalog.load(p)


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
