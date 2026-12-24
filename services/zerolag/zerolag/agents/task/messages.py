"""Every sentence a person may read, in one place."""

STOPPED_TIME = "Stopped after {minutes} minutes. Here is what it found so far."
STOPPED_CALLS = "Stopped after {n} searches and page reads. Here is what it found so far."
STOPPED_COST = "Stopped after spending ${usd:.2f}. Here is what it found so far."
EXPIRED = "This task couldn't finish within a day. Start it again."
INTERRUPTED_UPDATE = "This task was stopped by an update to the agent. Start it again."
TOO_MANY_QUEUED = "This agent has too many tasks waiting. Try again later."
DRAINING = "This agent is restarting. Try again in a minute."
USE_TASKS = "This agent works on long tasks. Start one with POST /v1/tasks."
UNKNOWN_OUTCOME = "This action may or may not have happened. Check before trying again."
LIMIT_TOO_HIGH = "A task can't raise the agent's {name} (at most {max})."
LIMIT_NOT_POSITIVE = "A task's {name} must be more than zero."
IDEMPOTENCY_CONFLICT = "That Idempotency-Key was already used for a different task."
BAD_WEBHOOK_URL = "The webhook URL must be a public https address."
NO_WEBHOOK_SECRET = "This agent has no webhook secret set."
CANCELLED = "The task was cancelled."
TAKEN_OFFLINE = "This agent was taken offline before the task finished."
ALL_ITEMS_FAILED = "Every item failed."
NOTE_LIMIT = "This task already has 200 notes."
NO_FINISH = "The model answered without calling finish."
NOTHING_YET = "It found nothing yet."
ITEM_TIME = "This item took longer than {minutes} minutes."
ITEM_COUNT = "A batch needs between 1 and 1,000 items."
ITEM_TOO_LARGE = "Item {index} is larger than 16 KB as JSON."
INPUT_TOO_LARGE = "The whole input is larger than 2 MB as JSON."
ITEM_ERROR = "This item hit an unexpected error."
TASK_NOT_FOUND = "There's no task with that id."
BODY_TOO_LARGE = "The request body is larger than 2 MB."
BAD_BODY = "The request body must be a JSON object."
UNKNOWN_FIELD = "The field {name} isn't allowed here."
NEEDS_INPUT = "This agent researches one question: send it as input (text)."
NO_ITEMS = "This agent researches one question: send input, not items."
NEEDS_ITEMS = "This agent works through a list: send items, not input."
BAD_INSTRUCTION = "The instruction must be text."
BAD_LIMITS = "Limits must be an object with time_minutes, tool_calls or cost_usd."
LIMIT_NOT_NUMBER = "The {name} must be a number."
BAD_IDEMPOTENCY_KEY = "The Idempotency-Key header must be at most 255 characters."
BAD_PAGE_LIMIT = "The limit must be a whole number from 1 to 100."
BAD_CURSOR = "That cursor isn't valid; use next_cursor from the last page."
BAD_STATUS = "The status must be one of: {statuses}."
BAD_EVENT_ID = "Last-Event-ID must be a whole number."
TASK_ENDED = "That task has already ended."
NO_WEBHOOK = "That task has no webhook."
UNEXPECTED = "Something went wrong running the agent."
RESTART_FAILED = "This task couldn't be restarted. It carries on when Zerolag next starts."
TEXT_TOO_LARGE = "The input or instruction is larger than 2 MB."

# Each limit in plain words: a sentence never shows the request's field names.
LIMIT_WORDS = {
    "time_minutes": "time limit",
    "tool_calls": "tool call limit",
    "cost_usd": "cost limit",
    "item_time_s": "time limit per item",
}


def limit_words(key: str) -> str:
    return LIMIT_WORDS.get(key, "limit")


def limit_too_high(key: str, most: float) -> str:
    """`most` in the request's unit: minutes, calls or US dollars."""
    if key == "time_minutes":
        shown = f"{most:g} minutes"
    elif key == "cost_usd":
        shown = f"${most:.2f}"
    else:
        shown = f"{most:g}"
    return LIMIT_TOO_HIGH.format(name=limit_words(key), max=shown)


def limit_not_positive(key: str) -> str:
    return LIMIT_NOT_POSITIVE.format(name=limit_words(key))


def limit_not_number(key: str) -> str:
    return LIMIT_NOT_NUMBER.format(name=limit_words(key))
