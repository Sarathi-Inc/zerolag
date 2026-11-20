"""The rate card (ADR 0011 §3, #127)."""

import json
import math
from pathlib import Path

import pytest
import yaml

from agent_engine import ConnectorCall, ModelCall
from agent_engine.rates import RateCard, RateCardError, model_cost
from agent_spec import parse_spec

ROOT = Path(__file__).resolve().parents[3]
CARD = RateCard.parse(
    {
        "version": "2026-11-20",
        "models": [
            {"provider": "p", "model_id": "small", "input_per_1k": 0.01, "output_per_1k": 0.03},
            {"provider": "p", "model_id": "big", "input_per_1k": 0.10, "output_per_1k": 0.30},
        ],
        "connectors": {"default_per_call": 0.001, "per_call": {"gmail": 0.002}},
    }
)


def model_call(**kw):
    fields = {
        "execution_id": "e",
        "node_id": "n",
        "instance": "n",
        "model": "m",
        "provider": "p",
        "model_id": "small",
        "instructions": "Classify.",
        "input": {"text": "hello"},
        "output_schema": {},
        "max_output_tokens": 100,
        "attempt": 1,
    }
    return ModelCall(**{**fields, **kw})


def connector_call(connector_id="gmail", **kw):
    return ConnectorCall(
        execution_id="e",
        node_id="n",
        instance="n",
        connector="mail",
        action="send",
        input={},
        idempotency_key="k",
        side_effects=True,
        attempt=1,
        connector_id=connector_id,
        **kw,
    )


def test_a_model_call_is_estimated_high_from_its_bytes_and_its_output_cap():
    call = model_call()
    data = json.dumps({"text": "hello"}, sort_keys=True)
    tokens = math.ceil(len(("Classify." + data).encode()) / 3)
    assert CARD.estimate(call) == pytest.approx((0.01 * tokens + 0.03 * 100) / 1000)
    # The actual cost is what the provider counted, at the same prices: never more.
    billing = CARD.billing(call, agent_id="a", agent_version="1")
    assert model_cost(billing, 10, 20) < billing["max_cost"]


def test_a_fallback_holds_the_dearest_price():
    cheap = CARD.estimate(model_call())
    with_fallback = CARD.estimate(model_call(fallbacks=("p/big",)))
    assert with_fallback == pytest.approx(cheap * 10)


def test_connectors_are_priced_per_call_and_platform_actions_are_free():
    assert CARD.estimate(connector_call("gmail")) == 0.002
    assert CARD.estimate(connector_call("slack")) == 0.001  # the default
    assert CARD.estimate(connector_call(None, platform={"agent_id": "a"})) == 0.0


def test_a_spec_with_an_unpriced_model_is_found():
    data = yaml.safe_load((ROOT / "examples" / "support-triage.yaml").read_text())
    data["models"] = {
        "a": {"provider": "p", "model_id": "small"},
        "b": {
            "provider": "p",
            "model_id": "missing",
            "fallbacks": [{"provider": "q", "model_id": "also-missing"}],
        },
    }
    data["workflow"]["nodes"][1]["model"] = "a"
    assert CARD.unpriced(parse_spec(data)) == ["p/missing", "q/also-missing"]


def test_the_card_survives_pinning_and_refuses_nonsense():
    assert RateCard.parse(CARD.as_dict()) == CARD
    with pytest.raises(RateCardError, match="version"):
        RateCard.parse({"models": []})
    with pytest.raises(RateCardError, match="negative"):
        RateCard.parse(
            {
                "version": "v",
                "models": [
                    {"provider": "p", "model_id": "m", "input_per_1k": -1, "output_per_1k": 0}
                ],
            }
        )
