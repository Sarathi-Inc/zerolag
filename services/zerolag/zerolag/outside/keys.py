"""Outside access: switching it on for an AI employee, its keys, and who a key opens.

A key is shown once and stored hashed. An employee is addressed by its slug, assigned the first
time outside access is switched on and never changed after.
"""

import base64
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.runtime import seal
from zerolag.employees.models import Employee
from zerolag.employees.names import employee_name
from zerolag.outside.models import EmployeeKey
from zerolag.proxy.tokens import hash_token
from zerolag.runtime.models import slugify

if TYPE_CHECKING:
    from zerolag.outside.models import PersonalToken

KEY_PREFIX = "zle_"
SECRET_PREFIX = "whsec_"
MAX_KEYS = 10
LAST_USED_EVERY = timedelta(minutes=1)

NOT_FOUND = "That AI employee wasn't found."
BAD_KEY = "That key isn't valid."
PAUSED = "This AI employee is paused."
TOO_MANY_KEYS = "An AI employee can have at most 10 keys. Revoke one first."


class OutsideRefused(Exception):
    """A request outside access refuses, with the status and the plain sentence to send."""

    def __init__(self, status: int, sentence: str, retry_after: int | None = None) -> None:
        super().__init__(sentence)
        self.status = status
        self.sentence = sentence
        self.retry_after = retry_after


def new_webhook_secret() -> str:
    """`whsec_` and standard base64 (Standard Webhooks; a url-safe one would not decode)."""
    return SECRET_PREFIX + base64.b64encode(secrets.token_bytes(24)).decode()


async def owned_employee(
    db: AsyncSession, owner_id: str, project_id: str, lock: bool = False
) -> Employee:
    stmt = select(Employee).where(Employee.project_id == project_id, Employee.owner_id == owner_id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise OutsideRefused(404, NOT_FOUND)
    return row


async def enable(
    db: AsyncSession, owner_id: str, project_id: str, settings: Any = None
) -> Employee:
    """Switch outside access on. The first time it also assigns the slug and (when `settings`
    is given) the sealed webhook secret."""
    employee = await owned_employee(db, owner_id, project_id, lock=True)
    if employee.slug is None:
        taken = set(await db.scalars(select(Employee.slug).where(Employee.slug.is_not(None))))
        employee.slug = slugify(await employee_name(db, employee), taken)
    if employee.webhook_secret is None and settings is not None:
        employee.webhook_secret = seal(new_webhook_secret(), settings)
    employee.outside_enabled = True
    await db.flush()
    return employee


async def disable(db: AsyncSession, owner_id: str, project_id: str, settings: Any) -> None:
    """Switch outside access off: every key is revoked and every queued task ends
    `cancelled` (no webhook). Tasks already running carry on."""
    from zerolag.outside import tasks  # tasks imports this module

    employee = await owned_employee(db, owner_id, project_id, lock=True)
    employee.outside_enabled = False
    await db.execute(
        update(EmployeeKey)
        .where(EmployeeKey.employee_id == employee.id, EmployeeKey.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await tasks.cancel_queued(db, settings, employee.id)


async def create_key(
    db: AsyncSession, owner_id: str, project_id: str, name: str
) -> tuple[EmployeeKey, str]:
    employee = await owned_employee(db, owner_id, project_id, lock=True)
    live = await db.scalar(
        select(func.count())
        .select_from(EmployeeKey)
        .where(EmployeeKey.employee_id == employee.id, EmployeeKey.revoked_at.is_(None))
    )
    if (live or 0) >= MAX_KEYS:
        raise OutsideRefused(409, TOO_MANY_KEYS)
    plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
    key = EmployeeKey(
        employee_id=employee.id, owner_id=owner_id, name=name, key_hash=hash_token(plaintext)
    )
    db.add(key)
    await db.flush()
    return key, plaintext


async def revoke_key(
    db: AsyncSession, owner_id: str, project_id: str, key_id: str, settings: Any
) -> None:
    """Revoke a key: its queued tasks end `cancelled` (no webhook). Tasks already running
    carry on."""
    from zerolag.outside import tasks  # tasks imports this module

    employee = await owned_employee(db, owner_id, project_id)
    key = await db.scalar(
        select(EmployeeKey).where(EmployeeKey.id == key_id, EmployeeKey.employee_id == employee.id)
    )
    if key is None:
        raise OutsideRefused(404, NOT_FOUND)
    if key.revoked_at is None:
        key.revoked_at = datetime.now(UTC)
    await tasks.cancel_queued(db, settings, employee.id, key.id)


async def rotate_webhook_secret(
    db: AsyncSession, owner_id: str, project_id: str, settings: Any
) -> str:
    employee = await owned_employee(db, owner_id, project_id, lock=True)
    secret = new_webhook_secret()
    employee.webhook_secret = seal(secret, settings)
    return secret


async def authenticate(
    db: AsyncSession, slug: str, bearer: str | None
) -> tuple[Employee, "EmployeeKey | PersonalToken"]:
    """The employee at `slug` (outside access on) and who calls it: one of its keys, or a
    personal token with `use` that reaches it (a use token). A bad token is refused with the
    tokens' sentence, a bad key with the keys'."""
    from zerolag.outside import tokens  # lazy: tokens imports this module

    employee = await db.scalar(select(Employee).where(Employee.slug == slug))
    if employee is None or not employee.outside_enabled:
        raise OutsideRefused(404, NOT_FOUND)
    if bearer and bearer.startswith(tokens.TOKEN_PREFIX):
        token = await tokens.authenticate(db, bearer, datetime.now(UTC))
        await tokens.owner_live(db, token)
        if not tokens.can_use(token, employee.owner_id, employee.project_id):
            raise OutsideRefused(401, tokens.BAD_TOKEN)
        if employee.status == "paused":
            raise OutsideRefused(409, PAUSED)
        return employee, token
    key = None
    if bearer and bearer.startswith(KEY_PREFIX):
        key = await db.scalar(
            select(EmployeeKey).where(
                EmployeeKey.key_hash == hash_token(bearer),
                EmployeeKey.employee_id == employee.id,
                EmployeeKey.revoked_at.is_(None),
            )
        )
    if key is None:
        raise OutsideRefused(401, BAD_KEY)
    if employee.status == "paused":
        raise OutsideRefused(409, PAUSED)
    now = datetime.now(UTC)
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_EVERY:
        key.last_used_at = now
    return employee, key
