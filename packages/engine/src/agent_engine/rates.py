"""The rate card: what model and connector calls cost, in credits (ADR 0011 §3, #127).

    version: "2026-11-20"
    models:
      - { provider: example_provider, model_id: example-small-2026-01-01,
          input_per_1k: 0.01, output_per_1k: 0.03 }
    connectors:
      default_per_call: 0
      per_call: { gmail: 0.001 }

Admission pins the card in the run's input, so a run's estimates are deterministic
and replay the same, whatever the card says later. Every model the spec uses must be
priced; a connector without its own rate uses `default_per_call`.

* The **estimate** of a model call, held before it starts, is
  `input_per_1k * ⌈input bytes / 3⌉ / 1000 + output_per_1k * max_output_tokens / 1000`.
  Bytes over three overestimates tokens, on purpose.
* The **actual cost** is the same prices times the tokens the provider reports.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from .executors import ConnectorCall, ModelCall


class RateCardError(ValueError):
    pass


@dataclass(frozen=True)
class ModelRate:
    input_per_1k: float
    output_per_1k: float


@dataclass(frozen=True)
class RateCard:
    version: str
    models: dict[tuple[str, str], ModelRate] = field(default_factory=dict)
    connector_default: float = 0.0
    connectors: dict[str, float] = field(default_factory=dict)

    # --- loading and pinning -----------------------------------------------------------

    @classmethod
    def parse(cls, data: dict[str, Any]) -> RateCard:
        version = str(data.get("version") or "")
        if not version:
            raise RateCardError("a rate card needs a version")
        models = {}
        for m in data.get("models") or []:
            rate = ModelRate(float(m["input_per_1k"]), float(m["output_per_1k"]))
            if rate.input_per_1k < 0 or rate.output_per_1k < 0:
                raise RateCardError(f"{m['provider']}/{m['model_id']}: rates can't be negative")
            models[(str(m["provider"]), str(m["model_id"]))] = rate
        connectors = data.get("connectors") or {}
        per_call = {str(k): float(v) for k, v in (connectors.get("per_call") or {}).items()}
        default = float(connectors.get("default_per_call") or 0)
        if default < 0 or any(v < 0 for v in per_call.values()):
            raise RateCardError("connector rates can't be negative")
        return cls(version, models, default, per_call)

    def as_dict(self) -> dict[str, Any]:
        """The form pinned in a run's input (JSON, for Temporal history)."""
        return {
            "version": self.version,
            "models": [
                {
                    "provider": p,
                    "model_id": m,
                    "input_per_1k": r.input_per_1k,
                    "output_per_1k": r.output_per_1k,
                }
                for (p, m), r in sorted(self.models.items())
            ],
            "connectors": {"default_per_call": self.connector_default, "per_call": self.connectors},
        }

    def unpriced(self, spec: Any) -> list[str]:
        """The spec's models (and fallbacks) this card has no rate for."""
        missing = []
        for cfg in spec.models.values():
            for provider, model_id in [(cfg.provider, cfg.model_id)] + [
                (f.provider, f.model_id) for f in cfg.fallbacks
            ]:
                if (provider, model_id) not in self.models:
                    missing.append(f"{provider}/{model_id}")
        return sorted(set(missing))

    # --- pricing a call ----------------------------------------------------------------

    def model_rate(self, call: ModelCall) -> ModelRate:
        rates = [self.models.get((call.provider, call.model_id))]
        for target in call.fallbacks:  # a fallback may answer: hold the dearest
            provider, _, model_id = target.partition("/")
            rates.append(self.models.get((provider, model_id)))
        known = [r for r in rates if r is not None]
        if not known:
            raise RateCardError(f"no rate for {call.provider}/{call.model_id}")
        return ModelRate(max(r.input_per_1k for r in known), max(r.output_per_1k for r in known))

    def estimate(self, call: Any) -> float:
        """The most a call can cost: what's held before it starts."""
        if isinstance(call, ModelCall):
            rate = self.model_rate(call)
            data = json.dumps(dict(call.input), sort_keys=True, ensure_ascii=False)
            input_tokens = math.ceil(len((call.instructions + data).encode()) / 3)
            return (
                rate.input_per_1k * input_tokens + rate.output_per_1k * call.max_output_tokens
            ) / 1000
        if isinstance(call, ConnectorCall):
            if call.platform is not None or call.connector_id is None:
                return 0.0  # memory and knowledge: the platform's own
            return self.connectors.get(call.connector_id, self.connector_default)
        return 0.0

    def billing(self, call: Any, *, agent_id: str, agent_version: str) -> dict[str, Any] | None:
        """What the activity needs to hold and settle this call on the ledger."""
        if not isinstance(call, (ModelCall, ConnectorCall)):
            return None
        info: dict[str, Any] = {
            "max_cost": self.estimate(call),
            "rates_version": self.version,
            "agent_id": agent_id,
            "agent_version": agent_version,
        }
        if isinstance(call, ModelCall):
            rate = self.model_rate(call)
            info["input_per_1k"], info["output_per_1k"] = rate.input_per_1k, rate.output_per_1k
        else:
            info["per_call"] = info["max_cost"]
        return info


def model_cost(billing: dict[str, Any], input_tokens: int, output_tokens: int) -> float:
    """The actual cost of a model call, from the prices pinned on it."""
    return (
        float(billing.get("input_per_1k", 0)) * input_tokens
        + float(billing.get("output_per_1k", 0)) * output_tokens
    ) / 1000
