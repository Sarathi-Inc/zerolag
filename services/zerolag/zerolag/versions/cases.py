"""An agent's saved test set: sealed cases kept per agent (chat and io agents, and AI
employees, whose cases are `employees/cases.EmployeeCase` dicts).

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
from zerolag.employees.cases import EmployeeCase, validate_employee_case
from zerolag.generate.cases import Case, parse_cases
from zerolag.generate.models import Build
from zerolag.runtime import images
from zerolag.versions.models import SavedCase

log = logging.getLogger(__name__)

MAX_SAVED_CASES = 200
SAVED_TEMPLATES = ("chat", "io", "employee")
AGENT_TEMPLATES = ("chat", "io")  # built and deployed: their cases run on a build
WRONG_TEMPLATE = "Saved test sets are for chat and io agents and AI employees."
OVER_CAP = f"This agent has {MAX_SAVED_CASES} saved test cases. Remove one first."
NO_KEY = "Saved test cases need ZEROLAG_SECRET_KEY set."
UNREADABLE = "A saved test case can't be read; check ZEROLAG_SECRET_KEY."
DUPLICATE = "That test case is already saved."
CASES_PATH = "tests/cases.yaml"


class CaseRefused(Exception):
    """A case was not added: the saved set is full or already has it. The message is plain."""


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


def check_case(raw: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """`raw` as a valid case for this agent's plan (an AI employee's or an agent's); ValueError
    with a sentence."""
    if plan.get("template") == "employee":
        return validate_employee_case(raw)
    return validate_case(raw, plan_tools(plan), str(plan.get("template") or "") or None)


async def plan_data(db: AsyncSession, project_id: str) -> dict[str, Any]:
    """The agent's current plan (PRD data): the current build's plan, else the latest
    approved one (a waiting change or a failed one's plan is not current), else the latest;
    {} when none."""
    from zerolag.builder.change import latest_approved  # change imports the versions store
    from zerolag.versions.store import current_build  # store imports this module

    build = await current_build(db, project_id)
    if build is not None:
        data = await db.scalar(
            select(PrdVersion.data).where(
                PrdVersion.project_id == project_id, PrdVersion.version == build.prd_version
            )
        )
        if isinstance(data, dict):
            return data
    approved = await latest_approved(db, project_id)
    if approved is not None:
        return approved.data if isinstance(approved.data, dict) else {}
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


def pool_for(source: str, digest: str) -> str:
    """The pool a new case joins: one in five feedback cases (by hash) is held out as Hidden,
    the rest are Learn."""
    if source == "feedback" and int(digest[:8], 16) % 5 == 0:
        return "hidden"
    return "learn"


async def add_case(
    db: AsyncSession,
    settings: Any,
    project_id: str,
    owner_id: str,
    source: str,
    case: dict,
    pool: str | None = None,
) -> SavedCase:
    digest = case_hash(case)
    row = SavedCase(
        project_id=project_id,
        owner_id=owner_id,
        source=source,
        pool=pool or pool_for(source, digest),
        case_ciphertext=seal_case(case, settings),
        case_hash=digest,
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


async def load_cases(
    db: AsyncSession, app: Any, project_id: str
) -> list[tuple[str, Case, str]] | list[tuple[str, dict[str, Any], str]]:
    """The saved cases, unsealed and parsed, in creation order, as (case id, case, pool): a
    `Case` for a chat or io agent, a validated dict for an AI employee (`load_employee_cases`)."""
    if (await plan_data(db, project_id)).get("template") == "employee":
        return await load_employee_cases(db, app, project_id)
    out = []
    for r in await list_rows(db, project_id):
        out.append((r.id, Case.model_validate(open_case(r, app.state.settings)), r.pool))
    return out


async def load_employee_cases(
    db: AsyncSession, app: Any, project_id: str
) -> list[tuple[str, dict[str, Any], str]]:
    """An AI employee's saved cases, unsealed and validated, in creation order, as (case id,
    case, pool)."""
    out = []
    for r in await list_rows(db, project_id):
        case = EmployeeCase.model_validate(open_case(r, app.state.settings))
        out.append((r.id, case.model_dump(mode="json", by_alias=True), r.pool))
    return out


def open_case(row: SavedCase, settings: Any) -> dict[str, Any]:
    """The row's plain case; ConnectionsError with a plain sentence when it can't be read."""
    try:
        return unseal(row.case_ciphertext, settings)
    except ConnectionsError as e:
        raise ConnectionsError(NO_KEY if "SECRET_KEY" in str(e) else UNREADABLE) from None
    except ValueError:
        raise ConnectionsError(UNREADABLE) from None


def seal_case(case: dict[str, Any], settings: Any) -> str:
    try:
        return seal(case, settings)
    except ConnectionsError:
        raise ConnectionsError(NO_KEY) from None


async def copy_build_cases(db: AsyncSession, settings: Any, build: Build) -> int:
    """Copy a ready build's own cases into the saved set (chat and io agents), skipping ones
    already there. Never raises: a build's own cases must not fail the build's outcome."""
    try:
        async with db.begin_nested():  # a failed copy rolls back alone, never the build
            return await _copy(db, settings, build)
    except Exception as e:  # noqa: BLE001 - a failed copy must never fail the build
        log.warning(
            "could not copy build %s's cases to the saved set: %s", build.id, type(e).__name__
        )
        return 0


async def _copy(db: AsyncSession, settings: Any, build: Build) -> int:
    plan = await plan_data(db, build.project_id)
    template = str(plan.get("template", ""))
    if template not in AGENT_TEMPLATES:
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


async def copy_build_source_cases(
    db: AsyncSession, from_project_id: str, to_project_id: str, owner_id: str
) -> int:
    """Copy an agent's saved cases that came from its build (source "build") to a copy of it,
    owned by `owner_id`. Never the cases from feedback, the owner's own, generated ones or a
    collaborator's or a token's: those can hold real runs' private text."""
    rows = await db.scalars(
        select(SavedCase)
        .where(SavedCase.project_id == from_project_id, SavedCase.source == "build")
        .order_by(SavedCase.created_at, SavedCase.id)
        .limit(MAX_SAVED_CASES)
    )
    added = 0
    for r in rows:
        db.add(
            SavedCase(
                project_id=to_project_id,
                owner_id=owner_id,
                source="build",
                pool=r.pool,
                case_ciphertext=r.case_ciphertext,
                case_hash=r.case_hash,
            )
        )
        added += 1
    await db.flush()
    return added


# The keys of a per-case result a collaborator on an AI employee (helper mode) still sees for
# a case they can't see: whether it passed, never its input, output, failures or tools.
HIDDEN_RESULT_KEYS = ("caseId", "index", "passed", "live", "candidate", "regression", "pool")


async def collaborator_case_ids(db: AsyncSession, project_id: str) -> set[str]:
    """The saved cases a collaborator on an AI employee sees: the collaborators' own."""
    rows = await db.scalars(
        select(SavedCase.id).where(
            SavedCase.project_id == project_id, SavedCase.source == "collaborator"
        )
    )
    return set(rows.all())


def hide_results(results: list[Any], visible: set[str]) -> list[Any]:
    """Per-case results with every case outside `visible` cut to its pass or fail."""
    out: list[Any] = []
    for r in results:
        if isinstance(r, dict) and str(r.get("caseId")) not in visible:
            out.append({k: r[k] for k in HIDDEN_RESULT_KEYS if k in r} | {"hidden": True})
        else:
            out.append(r)
    return out
