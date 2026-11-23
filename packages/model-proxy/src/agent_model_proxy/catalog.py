"""The deployment's model catalog: the providers it runs and the exact models allowed.

    providers:
      local:
        type: openai_compatible            # Ollama, vLLM, llama.cpp, SGLang, LocalAI
        base_url: http://ollama:11434/v1
        api_key_secret: model-providers/local   # optional: an OpenBao KV path
        timeout_seconds: 120
    models:
      - provider: local
        model_id: qwen2.5:0.5b
        context_window: 32768
        max_output_tokens: 2048
      - provider: local
        model_id: support-small-2026-01-01      # the exact ID specs pin
        served_model: qwen2.5:0.5b              # what the server calls it (default: model_id)
        context_window: 32768
        max_output_tokens: 2048
      - provider: anthropic                     # a Claude model (type: anthropic)
        model_id: claude-haiku-5-5
        context_window: 100000
        max_output_tokens: 4096
        effort: low                             # how hard it thinks (default: high)
        thinking: disabled                      # adaptive (default) or disabled
        min_output_tokens: 0                    # room to think (default: 32000)
        fallbacks: false                        # server-side fallbacks (default: true)

A spec names a provider and an exact model ID (ADR 0011 §1). Only pairs listed here
can be called; anything else is refused before a request is sent. The same file is
checked when an agent is published. `served_model` is the operator's choice of what
serves a pinned ID; changing it is a deployment change, recorded in this file.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

TYPES = ("openai_compatible", "anthropic")  # anthropic: Claude, opt-in (#166)
EFFORTS = ("low", "medium", "high", "xhigh", "max")


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class Provider:
    name: str
    type: str
    base_url: str
    api_key_secret: str | None = None
    timeout_seconds: float = 120.0
    # A reasoning model's API (OpenAI's current models): `max_completion_tokens`, no
    # `temperature`, and room to think. Self-hosted servers keep the classic form (#166).
    reasoning: bool = False


@dataclass(frozen=True)
class Model:
    provider: str
    model_id: str
    context_window: int
    max_output_tokens: int
    served_model: str = ""
    # Claude only (type: anthropic). The defaults are the builder's: it thinks hard and
    # long. A model agents run on is told otherwise in the catalog (#199).
    effort: str = "high"  # low | medium | high | xhigh | max
    thinking: str = "adaptive"  # adaptive | disabled
    min_output_tokens: int = 32000  # room to think, whatever a node asks for
    fallbacks: bool = True  # server-side fallbacks, where the model has them

    @property
    def served(self) -> str:
        return self.served_model or self.model_id


_ENV = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::-([^}]*))?\}")


def _expand(value: str) -> str:
    """`${NAME:-default}` in a base_url: where a provider runs can differ per host (the
    builder's model on a Mac's own Ollama, #165). Only base_url is expanded: a model's
    name and a key's path are the catalog's own."""

    def one(match: re.Match[str]) -> str:
        found = os.environ.get(match[1])
        if found:
            return found
        if match[2] is None:
            raise CatalogError(f"{match[1]} isn't set, and has no default")
        return match[2]

    return _ENV.sub(one, value)


@dataclass(frozen=True)
class ModelCatalog:
    providers: dict[str, Provider]
    models: dict[tuple[str, str], Model]

    def get(self, provider: str, model_id: str) -> tuple[Provider, Model] | None:
        model = self.models.get((provider, model_id))
        if model is None:
            return None
        return self.providers[provider], model

    @classmethod
    def load(cls, path: str | Path) -> ModelCatalog:
        return cls.parse(yaml.safe_load(Path(path).read_text()) or {})

    @classmethod
    def parse(cls, data: dict[str, Any]) -> ModelCatalog:
        providers = {}
        for name, p in (data.get("providers") or {}).items():
            if p.get("type") not in TYPES:
                raise CatalogError(f"provider {name}: unsupported type {p.get('type')!r}")
            default = "https://api.anthropic.com" if p["type"] == "anthropic" else ""
            url = _expand(str(p.get("base_url") or default))
            if not url.startswith(("http://", "https://")):
                raise CatalogError(f"provider {name}: base_url must be http(s)")
            providers[name] = Provider(
                name=name,
                type=p["type"],
                base_url=url.rstrip("/"),
                api_key_secret=p.get("api_key_secret"),
                timeout_seconds=float(p.get("timeout_seconds", 120)),
                reasoning=bool(p.get("reasoning", False)),
            )
        models = {}
        for m in data.get("models") or []:
            if m.get("provider") not in providers:
                raise CatalogError(f"model {m.get('model_id')}: unknown provider")
            model = Model(
                provider=m["provider"],
                model_id=str(m["model_id"]),
                context_window=int(m["context_window"]),
                max_output_tokens=int(m["max_output_tokens"]),
                served_model=str(m.get("served_model") or ""),
                effort=str(m.get("effort", "high")),
                thinking=str(m.get("thinking", "adaptive")),
                min_output_tokens=int(m.get("min_output_tokens", 32000)),
                fallbacks=bool(m.get("fallbacks", True)),
            )
            if model.effort not in EFFORTS:
                raise CatalogError(f"model {model.model_id}: effort must be one of {EFFORTS}")
            if model.thinking not in ("adaptive", "disabled"):
                raise CatalogError(f"model {model.model_id}: thinking is adaptive or disabled")
            if model.thinking == "disabled" and model.effort in ("xhigh", "max"):
                raise CatalogError(  # the API takes thinking off only at high or below
                    f"model {model.model_id}: thinking can't be disabled at effort {model.effort}"
                )
            models[(model.provider, model.model_id)] = model
        return cls(providers, models)
