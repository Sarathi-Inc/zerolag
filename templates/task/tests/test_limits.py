import importlib
import importlib.util
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SKELETON = Path(__file__).resolve().parents[1] / "skeleton"
_pkg = f"agent_{uuid.uuid4().hex}"
_init = SKELETON / "app" / "__init__.py"
_spec = importlib.util.spec_from_file_location(
    _pkg, _init, submodule_search_locations=[str(_init.parent)]
)
assert _spec and _spec.loader
_module = importlib.util.module_from_spec(_spec)
sys.modules[_pkg] = _module
_spec.loader.exec_module(_module)
limits = importlib.import_module(f"{_pkg}.limits")
messages = importlib.import_module(f"{_pkg}.messages")
ts = importlib.import_module(f"{_pkg}.taskstore")
settings_mod = importlib.import_module(f"{_pkg}.settings")

Limits = limits.Limits


def usage(**kw):
    base = {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "tool_calls": 0, "running_s": 0.0}
    return ts.TaskUsage(**{**base, **kw})


def test_defaults():
    lim = Limits()
    assert (lim.time_s, lim.tool_calls, lim.cost_usd, lim.item_time_s) == (1800, 150, 2.0, 300)


def test_lowered_only_lowers():
    lim = Limits()
    with pytest.raises(limits.LimitTooHigh) as e:
        lim.lowered({"cost_usd": 5})
    assert str(e.value) == "A task can't raise the agent's cost limit (at most $2.00)."
    assert lim.lowered({"cost_usd": 1}).cost_usd == 1.0
    assert lim.lowered({"time_minutes": 10, "tool_calls": 5}) == Limits(time_s=600, tool_calls=5)
    assert lim.lowered(None) == lim
    assert lim.lowered({}) == lim
    with pytest.raises(limits.LimitTooHigh):
        lim.lowered({"time_minutes": 31})
    with pytest.raises(limits.LimitTooHigh):
        lim.lowered({"tool_calls": 151})


@pytest.mark.parametrize("key", ["time_minutes", "tool_calls", "cost_usd"])
@pytest.mark.parametrize("value", [0, -1])
def test_lowered_rejects_non_positive(key, value):
    with pytest.raises(ValueError) as e:
        Limits().lowered({key: value})
    assert str(e.value) == messages.limit_not_positive(key)
    assert key not in str(e.value)
    assert not isinstance(e.value, limits.LimitTooHigh)


def test_stop_reason_each():
    lim = Limits()
    assert limits.stop_reason(usage(running_s=1800), lim) == (
        "Stopped after 30 minutes. Here is what it found so far."
    )
    assert limits.stop_reason(usage(tool_calls=150), lim) == (
        "Stopped after 150 searches and page reads. Here is what it found so far."
    )
    assert limits.stop_reason(usage(cost_usd=2.0), lim) == (
        "Stopped after spending $2.00. Here is what it found so far."
    )
    assert limits.stop_reason(usage(running_s=1799, tool_calls=149, cost_usd=1.99), lim) is None


def test_stop_reason_order_cost_calls_time():
    lim = Limits()
    allhit = usage(running_s=9999, tool_calls=999, cost_usd=99)
    assert limits.stop_reason(allhit, lim) == messages.STOPPED_COST.format(usd=2.0)
    calls_time = usage(running_s=9999, tool_calls=999)
    assert limits.stop_reason(calls_time, lim) == messages.STOPPED_CALLS.format(n=150)


def test_queued_time_not_counted():
    # Only running_s is compared; there is no wall-clock input to be fooled by.
    assert limits.stop_reason(usage(running_s=0.0), Limits()) is None


def test_expired_at_24h():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    assert not limits.expired(t, t + timedelta(hours=24) - timedelta(seconds=1))
    assert limits.expired(t, t + timedelta(hours=24))
    naive = datetime(2026, 1, 1)
    assert limits.expired(naive, naive + timedelta(days=2))


@pytest.mark.parametrize(
    "spec", [{"time_minutes": 0}, {"tool_calls": 0}, {"cost_usd": -1}, {"time_minutes": -5}]
)
def test_check_rejects_non_positive_in_spec(spec):
    with pytest.raises(ValueError, match="more than zero"):
        Limits.from_spec(spec).check_ceiling()


def test_check_rejects_non_positive_item_time():
    with pytest.raises(ValueError, match="more than zero"):
        Limits(item_time_s=0).check_ceiling()


def test_ceiling_unchanged():
    Limits.from_spec({"time_minutes": 240, "tool_calls": 1000, "cost_usd": 20}).check_ceiling()
    with pytest.raises(ValueError):
        Limits.from_spec({"time_minutes": 241}).check_ceiling()


def _spec(**task):
    return {"model": "m", "template": "task@1.0", "task": task}


def _settings(spec):
    return settings_mod.Settings(agent_api_key="a", model_api_key="k", spec=spec)


def test_settings_validates_shape_and_output():
    assert _settings(_spec(shape="batch", output="json")).task.shape == "batch"
    with pytest.raises(ValueError, match="shape"):
        _settings(_spec(shape="weird"))
    with pytest.raises(ValueError, match="output"):
        _settings(_spec(output="xml"))
    with pytest.raises(ValueError, match="more than zero"):
        _settings(_spec(limits={"cost_usd": 0}))
