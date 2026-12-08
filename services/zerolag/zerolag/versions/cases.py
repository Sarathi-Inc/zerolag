"""An agent's saved test set: sealed cases kept per agent (chat and io agents only).

Reads and writes on the caller's session; the caller commits."""

import hashlib
import json
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.runtime import seal, unseal
from zerolag.builder.models import PrdVersion
from zerolag.connections.crypto import ConnectionsError
from zerolag.generate.cases import Case, parse_cases
from zerolag.generate.models import Build
from zerolag.runtime import images
from zerolag.versions.models import SavedCase

log = logging.getLogger(__name__)

MAX_SAVED_CASES = 200
SAVED_TEMPLATES = ("chat", "io")
WRONG_TEMPLATE = "Saved test sets are for chat and io agents."
OVER_CAP = f"This agent has {MAX_SAVED_CASES} saved test cases. Remove one first."
DUPLICATE = "That test case is already saved."
CASES_PATH = "tests/cases.yaml"


def case_hash(case: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(case, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def case_dict(case: Case) -> dict[str, Any]:
    return case.model_dump(mode="json")


def validate_case(raw: dict[str, Any], tools: list[str], template: str | None) -> dict[str, Any]:
    """The plain dict of one valid case (judge checks allowed); ValueError with a sentence."""
    (case,) = parse_cases(json.dumps([raw], ensure_ascii=False), tools, template, allow_judge=True)
    return case_dict(case)


async def plan_data(db: AsyncSession, project_id: str) -> dict[str, Any]:
    """The agent's latest plan (PRD data); {} when it has none."""
    data = await db.scalar(
        select(PrdVersion.data)
        .where(PrdVersion.project_id == project_id)
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )
    return data if isinstance(data, dict) else {}


def plan_tools(plan: dict[str, Any]) -> list[str]:
    tools = plan.get("tools")
    return [t for t in tools if isinstance(t, str)] if isinstance(tools, list) else []


async def count(db: AsyncSession, project_id: str) -> int:
    return (await db.scalar(select(func.count()).where(SavedCase.project_id == project_id))) or 0


async def find_by_hash(db: AsyncSession, project_id: str, digest: str) -> SavedCase | None:
    return await db.scalar(
        select(SavedCase).where(SavedCase.project_id == project_id, SavedCase.case_hash == digest)
    )


async def add_case(
    db: AsyncSession, settings: Any, project_id: str, owner_id: str, source: str, case: dict
) -> SavedCase:
    row = SavedCase(
        project_id=project_id,
        owner_id=owner_id,
        source=source,
        case_ciphertext=seal(case, settings),
        case_hash=case_hash(case),
    )
    db.add(row)
    await db.flush()
    return row


async def list_rows(db: AsyncSession, project_id: str) -> list[SavedCase]:
    rows = await db.scalars(
        select(SavedCase)
        .where(SavedCase.project_id == project_id)
        .order_by(SavedCase.created_at, SavedCase.id)
    )
    return list(rows)


async def load_cases(db: AsyncSession, app: Any, project_id: str) -> list[tuple[str, Case]]:
    """The saved cases, unsealed and parsed, in creation order, as (case id, case)."""
    return [
        (r.id, Case.model_validate(unseal(r.case_ciphertext, app.state.settings)))
        for r in await list_rows(db, project_id)
    ]


async def copy_build_cases(db: AsyncSession, settings: Any, build: Build) -> int:
    """Copy a ready build's own cases into the saved set (chat and io agents), skipping ones
    already there. Never raises: a build's own cases must not fail the build's outcome."""
    try:
        plan = await plan_data(db, build.project_id)
        template = str(plan.get("template", ""))
        if template not in SAVED_TEMPLATES:
            return 0
        text = (await images.package_files(db, build.id)).get(CASES_PATH)
        if not text:
            return 0
        tools = plan_tools(plan)
        parsed = parse_cases(text, tools, template)
        total = await count(db, build.project_id)
        added = 0
        for case in parsed:
            if total >= MAX_SAVED_CASES:
                break
            plain = case_dict(case)
            if await find_by_hash(db, build.project_id, case_hash(plain)) is not None:
                continue
            await add_case(db, settings, build.project_id, build.owner_id, "build", plain)
            total += 1
            added += 1
        return added
    except (ValueError, ConnectionsError):
        log.exception("could not copy build %s's cases to the saved set", build.id)
        return 0
