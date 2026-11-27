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


@dataclass(frozen=True)
class LongContextPrice:
    threshold_tokens: int
    input_per_mtok: Decimal
    output_per_mtok: Decimal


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


_REQUIRED = {
    "id", "provider", "api_model", "label", "tier", "enabled", "input_per_mtok",
    "output_per_mtok", "cache_read_per_mtok", "context", "max_output",
    "supports_tools", "supports_vision",
}  # fmt: skip
_ALLOWED = _REQUIRED | {"long_context"}
_LC_KEYS = {"threshold_tokens", "input_per_mtok", "output_per_mtok"}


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


def _parse_entry(raw: Any) -> ModelInfo:
    if not isinstance(raw, dict):
        raise _BadEntry("entry must be a mapping")
    keys = set(raw)
    if unknown := keys - _ALLOWED:
        raise _BadEntry(f"unknown keys {sorted(unknown)}")
    if missing := _REQUIRED - keys:
        raise _BadEntry(f"missing keys {sorted(missing)}")
    if raw["tier"] not in TIER_ORDER:
        raise _BadEntry(f"unknown tier {raw['tier']!r}")
    if raw["id"] != f"{raw['provider']}/{raw['api_model']}":
        raise _BadEntry("id must be provider/api_model")
    for flag in ("enabled", "supports_tools", "supports_vision"):
        if not isinstance(raw[flag], bool):
            raise _BadEntry(f"{flag} must be true or false")
    for n in ("context", "max_output"):
        if not isinstance(raw[n], int) or isinstance(raw[n], bool) or raw[n] <= 0:
            raise _BadEntry(f"{n} must be a positive integer")
    long_context = None
    if (lc := raw.get("long_context")) is not None:
        if not isinstance(lc, dict) or set(lc) != _LC_KEYS:
            raise _BadEntry(f"long_context needs exactly {sorted(_LC_KEYS)}")
        if not isinstance(lc["threshold_tokens"], int) or lc["threshold_tokens"] <= 0:
            raise _BadEntry("threshold_tokens must be a positive integer")
        long_context = LongContextPrice(
            lc["threshold_tokens"], _price(lc["input_per_mtok"]), _price(lc["output_per_mtok"])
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
    )


class Catalog:
    def __init__(self, models: list[ModelInfo]):
        self._models = list(models)
        self._by_id = {m.id: m for m in self._models}

    @classmethod
    def load(cls, path: Path) -> "Catalog":
        try:
            data = yaml.safe_load(Path(path).read_text())
        except (OSError, yaml.YAMLError) as exc:
            raise CatalogError(f"cannot read catalog {path}: {exc}") from exc
        entries = data.get("models") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise CatalogError(f"{path}: top level must have a 'models' list")
        models: list[ModelInfo] = []
        seen: set[str] = set()
        for i, raw in enumerate(entries):
            name = raw.get("id", f"#{i}") if isinstance(raw, dict) else f"#{i}"
            try:
                model = _parse_entry(raw)
                if model.id in seen:
                    raise _BadEntry("duplicate id")
            except _BadEntry as exc:
                raise CatalogError(f"model entry {name}: {exc}") from exc
            seen.add(model.id)
            models.append(model)
        return cls(models)

    @property
    def models(self) -> list[ModelInfo]:
        return list(self._models)

    def get(self, id: str) -> ModelInfo | None:
        return self._by_id.get(id)

    def by_api_model(self, provider: str, api_model: str) -> ModelInfo | None:
        return self._by_id.get(f"{provider}/{api_model}")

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
