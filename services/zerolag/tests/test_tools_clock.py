from datetime import UTC, datetime

import pytest

from zerolag.tools.clock import ClockError, datetime_now

FIXED = datetime(2026, 11, 28, 4, 30, 15, tzinfo=UTC)


def test_default_is_utc():
    out = datetime_now({}, now=lambda: FIXED)
    assert out == {"now": "2026-11-28T04:30:15+00:00", "timezone": "UTC"}


def test_timezone():
    out = datetime_now({"timezone": "Asia/Kolkata"}, now=lambda: FIXED)
    assert out == {"now": "2026-11-28T10:00:15+05:30", "timezone": "Asia/Kolkata"}


def test_real_now_is_utc_iso():
    out = datetime_now({})
    assert datetime.fromisoformat(out["now"]).utcoffset().total_seconds() == 0


def test_convert():
    out = datetime_now(
        {"convert": {"time": "2026-11-28T10:00", "from": "Asia/Kolkata", "to": "America/New_York"}}
    )
    assert out == {"converted": "2026-11-27T23:30:00-05:00", "timezone": "America/New_York"}


@pytest.mark.parametrize(
    "arg",
    [
        {"timezone": "Mars/Base"},
        {"timezone": "../etc/passwd"},
        {"convert": {"time": "2026-11-28T10:00", "from": "Nope", "to": "UTC"}},
        {"convert": {"time": "2026-11-28T10:00", "from": "UTC", "to": "Nope"}},
        {"convert": {"time": "not a time", "from": "UTC", "to": "UTC"}},
    ],
)
def test_plain_errors(arg):
    with pytest.raises(ClockError) as exc:
        datetime_now(arg)
    assert str(exc.value).endswith(".")


@pytest.mark.parametrize(
    "conv",
    [
        {"time": "0001-01-01T00:00", "from": "Asia/Kolkata", "to": "UTC"},
        {"time": "9999-12-31T23:59", "from": "America/New_York", "to": "Asia/Kolkata"},
    ],
)
def test_out_of_range(conv):
    with pytest.raises(ClockError) as exc:
        datetime_now({"convert": conv})
    assert str(exc.value) == "That time is out of range."
