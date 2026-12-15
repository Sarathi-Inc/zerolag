"""Outside access: the one intake every surface (REST, MCP, A2A) starts tasks through."""

# ruff: noqa: F401, F811

import pytest
from test_outside_routes import (
    NO_TASK,
    TOO_FAST,
    _new_key,
    outside_employee_key,
    running_app,
    settings,
    settings_low_limits,
)

from zerolag.outside import intake
from zerolag.outside.keys import OutsideRefused


async def test_start_refuses_bad_input_with_rests_sentence(running_app, outside_employee_key):
    employee, key, _ = outside_employee_key
    with pytest.raises(OutsideRefused) as e:
        await intake.start(running_app, employee, key, {"input": "  "}, None)
    assert (e.value.status, e.value.sentence) == (422, intake.BAD_INPUT)
    with pytest.raises(OutsideRefused) as e:
        await intake.start(running_app, employee, key, {"input": "x", "nope": 1}, None)
    assert (e.value.status, e.value.sentence) == (400, intake.UNKNOWN_FIELD)


async def test_start_returns_the_same_task_for_a_repeated_idempotency_key(
    running_app, outside_employee_key
):
    employee, key, _ = outside_employee_key
    first = await intake.start(running_app, employee, key, {"input": "Sort."}, "once")
    again = await intake.start(running_app, employee, key, {"input": "Sort."}, "once")
    assert again.id == first.id


async def test_start_refuses_past_the_hourly_limit(
    running_app, settings_low_limits, outside_employee_key
):
    employee, key, _ = outside_employee_key
    for _ in range(2):
        await intake.start(running_app, employee, key, {"input": "Sort."}, None)
    with pytest.raises(OutsideRefused) as e:
        await intake.start(running_app, employee, key, {"input": "Sort."}, None)
    assert (e.value.status, e.value.sentence, e.value.retry_after) == (429, TOO_FAST, 60)
    # a repeated idempotency key is still answered past the limit
    await intake.start(running_app, employee, key, {"input": "Sort."}, "k") if False else None


async def test_own_task_hides_another_keys_task(running_app, outside_employee_key):
    employee, key, _ = outside_employee_key
    other, _ = await _new_key(running_app, employee, "Other")
    task = await intake.start(running_app, employee, key, {"input": "Sort."}, None)
    assert (await intake.own_task(running_app, key, task.id)).id == task.id
    with pytest.raises(OutsideRefused) as e:
        await intake.own_task(running_app, other, task.id)
    assert (e.value.status, e.value.sentence) == (404, NO_TASK)


async def test_start_answers_a_repeated_idempotency_key_past_the_hourly_limit(
    running_app, settings_low_limits, outside_employee_key
):
    employee, key, _ = outside_employee_key
    first = await intake.start(running_app, employee, key, {"input": "Sort."}, "k")
    await intake.start(running_app, employee, key, {"input": "Sort."}, None)  # limit is 2
    with pytest.raises(OutsideRefused) as e:
        await intake.start(running_app, employee, key, {"input": "Sort."}, "new")
    assert e.value.status == 429
    again = await intake.start(running_app, employee, key, {"input": "Sort."}, "k")
    assert again.id == first.id
