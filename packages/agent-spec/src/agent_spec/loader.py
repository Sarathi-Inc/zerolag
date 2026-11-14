"""Load agent specs from YAML or JSON."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from .migrations import migrate
from .spec import AgentSpec


class SpecLoadError(ValueError):
    """Raised when a spec file cannot be read or parsed into a mapping."""


def parse_spec(data: Mapping[str, Any]) -> AgentSpec:
    """Validate a parsed spec document, upgrading older schema versions first.

    Raises pydantic.ValidationError.
    """
    return AgentSpec.model_validate(migrate(data).data)


def read_document(path: str | Path) -> Mapping[str, Any]:
    """Read a `.yaml`, `.yml` or `.json` file into a mapping, without validating it."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    try:
        if path.suffix in {".yaml", ".yml"}:
            data = yaml.safe_load(text)
        elif path.suffix == ".json":
            data = json.loads(text)
        else:
            raise SpecLoadError(f"unsupported spec file type: {path.suffix or '(none)'}")
    except (yaml.YAMLError, json.JSONDecodeError) as exc:
        raise SpecLoadError(f"could not parse {path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise SpecLoadError(f"{path} must contain a mapping at the top level")
    return data


def load_spec(path: str | Path) -> AgentSpec:
    """Load a spec from a `.yaml`, `.yml` or `.json` file."""
    return parse_spec(read_document(path))
