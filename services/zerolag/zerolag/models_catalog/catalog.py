from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, get_args

import yaml

Tier = Literal["small", "standard", "large"]
TIER_ORDER: tuple[Tier, ...] = get_args(Tier)


class CatalogError(Exception):
    pass


class TierDisabled(Exception):
    pass


class NoModelForTier(Exception):
    def __init__(self, tier: str):
        super().__init__(f"no enabled model available for tier {tier!r}")
        self.tier = tier


Wire = Literal["anthropic", "openai"]


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    label: str
    env_key: str
    base_url: str
    wire: Wire
    openrouter_fallback: bool
    base_url_env: str | None = None
    fee_multiplier: Decimal = Decimal(1)


@dataclass(frozen=True)
class LongContextPrice:
    threshold_tokens: int
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_read_per_mtok: Decimal | None = None


@dataclass(frozen=True)
class ModelInfo:
    id: str
    provider: str
    api_model: str
    label: str
    tier: Tier
    enabled: bool
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_read_per_mtok: Decimal
    context: int
    max_output: int
    supports_tools: bool
    supports_vision: bool
    long_context: LongContextPrice | None = None
    openrouter_model: str | None = None
    # False for models whose API refuses `temperature` (Claude 5.5): it is never sent to them.
    supports_temperature: bool = True


_REQUIRED = {
    "id", "provider", "api_model", "label", "tier", "enabled", "input_per_mtok",
    "output_per_mtok", "cache_read_per_mtok", "context", "max_output",
    "supports_tools", "supports_vision",
}  # fmt: skip
_ALLOWED = _REQUIRED | {"long_context", "openrouter_model", "supports_temperature"}
_LC_REQUIRED = {"threshold_tokens", "input_per_mtok", "output_per_mtok"}
_LC_KEYS = _LC_REQUIRED | {"cache_read_per_mtok"}
_PROVIDER_REQUIRED = {"label", "env_key", "base_url", "wire", "openrouter_fallback"}
_PROVIDER_ALLOWED = _PROVIDER_REQUIRED | {"base_url_env", "fee_multiplier"}


class _BadEntry(Exception):
    pass


def _price(raw: Any) -> Decimal:
    if isinstance(raw, bool):
        raise _BadEntry("price must be a number")
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        raise _BadEntry(f"bad price {raw!r}") from None
    if not value.is_finite() or value < 0:
        raise _BadEntry(f"bad price {raw!r}")
    return value


def _parse_provider(name: str, raw: Any) -> ProviderInfo:
    if not isinstance(raw, dict):
        raise _BadEntry("entry must be a mapping")
    keys = set(raw)
    if unknown := keys - _PROVIDER_ALLOWED:
        raise _BadEntry(f"unknown keys {sorted(unknown)}")
    if missing := _PROVIDER_REQUIRED - keys:
        raise _BadEntry(f"missing keys {sorted(missing)}")
    if raw["wire"] not in get_args(Wire):
        raise _BadEntry(f"unknown wire {raw['wire']!r}")
    for k in ("label", "env_key", "base_url"):
        if not isinstance(raw[k], str) or not raw[k]:
            raise _BadEntry(f"{k} must be a non-empty string")
    if not isinstance(raw["openrouter_fallback"], bool):
        raise _BadEntry("openrouter_fallback must be true or false")
    base_url_env = raw.get("base_url_env")
    if base_url_env is not None and (not isinstance(base_url_env, str) or not base_url_env):
        raise _BadEntry("base_url_env must be a non-empty string")
    fee = _price(raw.get("fee_multiplier", 1))
    if fee < 1:
        raise _BadEntry("fee_multiplier must be at least 1")
    return ProviderInfo(
        name=name,
        label=raw["label"],
        env_key=raw["env_key"],
        base_url=raw["base_url"],
        wire=raw["wire"],
        openrouter_fallback=raw["openrouter_fallback"],
        base_url_env=base_url_env,
        fee_multiplier=fee,
    )


def _parse_entry(raw: Any, providers: dict[str, ProviderInfo]) -> ModelInfo:
    if not isinstance(raw, dict):
        raise _BadEntry("entry must be a mapping")
    keys = set(raw)
    if unknown := keys - _ALLOWED:
        raise _BadEntry(f"unknown keys {sorted(unknown)}")
    if missing := _REQUIRED - keys:
        raise _BadEntry(f"missing keys {sorted(missing)}")
    if raw["tier"] not in TIER_ORDER:
        raise _BadEntry(f"unknown tier {raw['tier']!r}")
    if raw["provider"] not in providers:
        raise _BadEntry(f"unknown provider {raw['provider']!r}")
    if not isinstance(raw["id"], str) or not raw["id"].startswith(f"{raw['provider']}/"):
        raise _BadEntry(f"id must start with '{raw['provider']}/'")
    orm = raw.get("openrouter_model")
    if orm is not None and (not isinstance(orm, str) or not orm):
        raise _BadEntry("openrouter_model must be a non-empty string")
    for flag in ("enabled", "supports_tools", "supports_vision"):
        if not isinstance(raw[flag], bool):
            raise _BadEntry(f"{flag} must be true or false")
    if not isinstance(raw.get("supports_temperature", True), bool):
        raise _BadEntry("supports_temperature must be true or false")
    for n in ("context", "max_output"):
        if not isinstance(raw[n], int) or isinstance(raw[n], bool) or raw[n] <= 0:
            raise _BadEntry(f"{n} must be a positive integer")
    long_context = None
    if (lc := raw.get("long_context")) is not None:
        if not isinstance(lc, dict) or not _LC_REQUIRED <= set(lc) <= _LC_KEYS:
            raise _BadEntry(
                f"long_context needs {sorted(_LC_REQUIRED)}, optionally cache_read_per_mtok"
            )
        if not isinstance(lc["threshold_tokens"], int) or lc["threshold_tokens"] <= 0:
            raise _BadEntry("threshold_tokens must be a positive integer")
        long_context = LongContextPrice(
            lc["threshold_tokens"],
            _price(lc["input_per_mtok"]),
            _price(lc["output_per_mtok"]),
            _price(lc["cache_read_per_mtok"]) if "cache_read_per_mtok" in lc else None,
        )
    return ModelInfo(
        id=raw["id"],
        provider=raw["provider"],
        api_model=raw["api_model"],
        label=raw["label"],
        tier=raw["tier"],
        enabled=raw["enabled"],
        input_per_mtok=_price(raw["input_per_mtok"]),
        output_per_mtok=_price(raw["output_per_mtok"]),
        cache_read_per_mtok=_price(raw["cache_read_per_mtok"]),
        context=raw["context"],
        max_output=raw["max_output"],
        supports_tools=raw["supports_tools"],
        supports_vision=raw["supports_vision"],
        long_context=long_context,
        openrouter_model=orm,
        supports_temperature=raw.get("supports_temperature", True),
    )


class Catalog:
    def __init__(self, models: list[ModelInfo], providers: dict[str, ProviderInfo] | None = None):
        self._models = list(models)
        self._by_id = {m.id: m for m in self._models}
        self._providers = dict(providers or {})

    @classmethod
    def load(cls, path: Path) -> "Catalog":
        try:
            data = yaml.safe_load(Path(path).read_text())
        except (OSError, yaml.YAMLError) as exc:
            raise CatalogError(f"cannot read catalog {path}: {exc}") from exc
        raw_providers = data.get("providers") if isinstance(data, dict) else None
        if not isinstance(raw_providers, dict) or not raw_providers:
            raise CatalogError(f"{path}: top level must have a 'providers' mapping")
        providers: dict[str, ProviderInfo] = {}
        for pname, praw in raw_providers.items():
            try:
                providers[str(pname)] = _parse_provider(str(pname), praw)
            except _BadEntry as exc:
                raise CatalogError(f"provider {pname}: {exc}") from exc
        entries = data.get("models") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise CatalogError(f"{path}: top level must have a 'models' list")
        models: list[ModelInfo] = []
        seen: set[str] = set()
        for i, raw in enumerate(entries):
            name = raw.get("id", f"#{i}") if isinstance(raw, dict) else f"#{i}"
            try:
                model = _parse_entry(raw, providers)
                if model.id in seen:
                    raise _BadEntry("duplicate id")
            except _BadEntry as exc:
                raise CatalogError(f"model entry {name}: {exc}") from exc
            seen.add(model.id)
            models.append(model)
        return cls(models, providers)

    @property
    def models(self) -> list[ModelInfo]:
        return list(self._models)

    @property
    def providers(self) -> dict[str, ProviderInfo]:
        return dict(self._providers)

    def provider(self, name: str) -> ProviderInfo | None:
        return self._providers.get(name)

    def get(self, id: str) -> ModelInfo | None:
        return self._by_id.get(id)

    def by_api_model(self, provider: str, api_model: str) -> ModelInfo | None:
        for m in self._models:
            if m.provider == provider and m.api_model == api_model:
                return m
        return None

    def resolve_tier(
        self, tier: Tier, *, prefer_provider: str | None, configured_providers: set[str]
    ) -> ModelInfo:
        if tier == "large":
            raise TierDisabled("the large tier is disabled")
        idx = TIER_ORDER.index(tier)
        for t in TIER_ORDER[max(idx - 1, 0) : idx + 1][::-1]:  # this tier, then one down
            candidates = [
                m
                for m in self._models
                if m.tier == t and m.enabled and m.provider in configured_providers
            ]
            for m in candidates:
                if m.provider == prefer_provider:
                    return m
            if candidates:
                return candidates[0]
        raise NoModelForTier(tier)
