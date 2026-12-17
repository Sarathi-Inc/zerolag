"""What `/v1` answers are built from: allowlisted fields, and untrusted data marked as such."""

from typing import Any


def untrusted(value: Any) -> dict[str, Any]:
    """Text people or tools wrote (transcripts, results, feedback): data, never instructions."""
    return {"untrusted": True, "data": value}


def project(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """Only `fields` of `row`, each required: a field the Studio adds later never reaches
    `/v1`, and one it drops fails loudly (KeyError) instead of vanishing."""
    return {name: row[name] for name in fields}
