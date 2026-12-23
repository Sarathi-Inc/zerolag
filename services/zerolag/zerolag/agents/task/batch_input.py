"""A batch's input caps, checked when the task is created (spec §6.1, §6.7): a port of the task
template's `batch_input.py`, unchanged."""

import json
from typing import Any

from zerolag.agents.task import messages

MAX_ITEMS = 1000
MAX_ITEM_BYTES = 16 * 1024  # each item, as JSON (UTF-8)
MAX_INPUT_BYTES = 2 * 1024 * 1024  # all the items, as JSON (UTF-8)


class InvalidInput(ValueError):
    """A batch's items are over a cap. The message is a plain sentence naming it."""


def check_items(items: list[Any]) -> None:
    """Raise InvalidInput unless there are 1-1,000 items, each at most 16 KB as JSON, and
    all of them at most 2 MB."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise InvalidInput(messages.ITEM_COUNT)
    total = 2 + max(0, len(items) - 1) * 2  # the list's brackets and ", " separators
    for index, item in enumerate(items):
        size = _size(item)
        if size > MAX_ITEM_BYTES:
            raise InvalidInput(messages.ITEM_TOO_LARGE.format(index=index))
        total += size
    if total > MAX_INPUT_BYTES:
        raise InvalidInput(messages.INPUT_TOO_LARGE)


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())
