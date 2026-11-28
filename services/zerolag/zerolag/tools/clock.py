"""datetime_now: current time and zone conversion."""

from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ClockError(Exception):
    pass


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ClockError(f"'{name}' isn't a time zone I know. Use a name like Asia/Kolkata.") from None


def datetime_now(data: dict, now: Callable[[], datetime] | None = None) -> dict:
    current = (now or (lambda: datetime.now(UTC)))()
    convert = data.get("convert")
    if convert:
        src, dst = _zone(convert["from"]), _zone(convert["to"])
        try:
            moment = datetime.fromisoformat(convert["time"])
        except ValueError:
            raise ClockError("That time isn't a valid ISO 8601 date and time.") from None
        moment = moment.replace(tzinfo=src) if moment.tzinfo is None else moment
        return {"converted": moment.astimezone(dst).isoformat(), "timezone": convert["to"]}
    name = data.get("timezone") or "UTC"
    return {"now": current.astimezone(_zone(name)).isoformat(), "timezone": name}
