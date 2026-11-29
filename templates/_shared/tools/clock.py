"""Vendored from Zerolag's services/zerolag/zerolag/tools/clock.py: keep identical (templates/test_vendored_tools.py checks).

datetime_now: current time and zone conversion."""

from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ClockError(Exception):
    pass


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ClockError(
            f"'{name}' isn't a time zone I know. Use a name like Asia/Kolkata."
        ) from None


def datetime_now(data: dict, now: Callable[[], datetime] | None = None) -> dict:
    """Current time in `timezone` (default UTC), or a conversion.

    `convert` wins over `timezone` when both are given. In `convert`, a `time` that
    carries its own offset (aware) ignores `from`; a naive one is read in `from`.
    """
    current = (now or (lambda: datetime.now(UTC)))()
    convert = data.get("convert")
    if convert:
        src, dst = _zone(convert["from"]), _zone(convert["to"])
        try:
            moment = datetime.fromisoformat(convert["time"])
        except ValueError:
            raise ClockError("That time isn't a valid ISO 8601 date and time.") from None
        try:
            moment = moment.replace(tzinfo=src) if moment.tzinfo is None else moment
            return {"converted": moment.astimezone(dst).isoformat(), "timezone": convert["to"]}
        except (OverflowError, ValueError):
            raise ClockError("That time is out of range.") from None
    name = data.get("timezone") or "UTC"
    return {"now": current.astimezone(_zone(name)).isoformat(), "timezone": name}
