"""Outside access, Task 1: the tables and the outside thread flag."""

import pytest
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantThread
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.outside.models import EmployeeKey, EmployeeTask


async def _employee(db) -> tuple[Employee, str, str]:
    user = User(email="outside@example.com", password_hash="x")
    db.add(user)
    await db.flush()
    project = Project(owner_id=user.id, title="Helper", prompt="", status="ready")
    db.add(project)
    await db.flush()
    employee = Employee(project_id=project.id, owner_id=user.id, prd_version=1)
    db.add(employee)
    await db.flush()
    return employee, user.id, project.id


async def test_an_employee_can_have_many_outside_threads_beside_its_chat(app) -> None:
    async with app.state.sessionmaker() as db:
        _, owner, agent = await _employee(db)
        db.add(AssistantThread(owner_id=owner, agent_id=agent))
        db.add(AssistantThread(owner_id=owner, agent_id=agent, outside=True))
        db.add(AssistantThread(owner_id=owner, agent_id=agent, outside=True))
        await db.commit()


async def test_a_second_chat_thread_is_still_refused(app) -> None:
    async with app.state.sessionmaker() as db:
        _, owner, agent = await _employee(db)
        db.add(AssistantThread(owner_id=owner, agent_id=agent))
        db.add(AssistantThread(owner_id=owner, agent_id=agent))
        with pytest.raises(IntegrityError):
            await db.commit()


async def test_idempotency_key_is_unique_per_key(app) -> None:
    async with app.state.sessionmaker() as db:
        employee, owner, _ = await _employee(db)
        key = EmployeeKey(employee_id=employee.id, owner_id=owner, name="k", key_hash="h")
        db.add(key)
        await db.flush()

        def task() -> EmployeeTask:
            return EmployeeTask(
                employee_id=employee.id,
                owner_id=owner,
                key_id=key.id,
                input_json="x",
                limits_json={},
                idempotency_key="same",
            )

        db.add(task())
        await db.flush()
        db.add(task())
        with pytest.raises(IntegrityError):
            await db.flush()
