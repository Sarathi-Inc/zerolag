"""Starting an improvement: one way for the owner's Improve and for the agent's own triggers
(Level 8).

Every check the Improve button has always made, in the same order and with the same
sentences: the template, a version to improve, the latest template, no build going, the run
slot free, no proposal waiting for review, saved cases, and the daily cap. A refusal raises
`Refused` (its sentence and HTTP status); the route answers it as it always did."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.change import held_for_deploy
from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.plan import EMPLOYEE
from zerolag.generate.build import (
    TEMPLATE_FIRST_MESSAGE,
    build_running,
    busy_message,
    on_latest_template,
)
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import split_rules
from zerolag.improve import run as improve_run
from zerolag.improve.models import IMPROVEMENT_TRIGGERS, Improvement
from zerolag.proxy.limits import limit_message
from zerolag.proxy.tokens import token_kw
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions import store as versions_store

IMPROVE_TEMPLATES = ("chat", "io", "employee")

WRONG_TEMPLATE = "Only chat and io agents and AI employees can learn from feedback for now."
NO_VERSION = "Build the agent before improving it."
REVIEW_WAITING = "Approve or discard the proposal that's waiting first."
NO_CASES = "Add saved test cases first: Improve needs them to measure the change."
NO_AGENT = "No such agent."
HELD = "A change to this agent is waiting for you to redeploy it."


class Refused(Exception):
    """The improvement can't start (or be released): a plain `sentence` and the HTTP `status`
    the owner's route answers with."""

    def __init__(self, sentence: str, status: int = 409):
        super().__init__(sentence)
        self.sentence, self.status = sentence, status


async def plan_template(db: AsyncSession, project_id: str, build: Build | None) -> str:
    """The template of the current build's plan (else the latest plan)."""
    if build is not None:
        data = await db.scalar(
            select(PrdVersion.data).where(
                PrdVersion.project_id == project_id, PrdVersion.version == build.prd_version
            )
        )
        plan = data if isinstance(data, dict) else {}
    else:
        plan = await saved.plan_data(db, project_id)
    return str(plan.get("template") or "")


async def cap_reached(db: AsyncSession, settings: Any, owner_id: str, now: datetime) -> str | None:
    """The spending refusal (with the admin contact) when the owner may not spend now;
    None otherwise."""
    return await limit_message(db, await db.get(User, owner_id), settings, now)


async def start(
    app: Any,
    project_id: str,
    trigger: str,
    personal_token_id: str | None = None,
    payer_id: str | None = None,
) -> Improvement:
    """Start an improvement of the agent in the background (see the module); returns its row,
    committed and `running`. Raises `Refused`. `personal_token_id`: the personal token that
    started it (its spend counts toward the token's cap). `payer_id`: the co-editor who
    pressed Improve (it runs on their account and caps); None: the owner's, as automatic
    improvement always is."""
    assert trigger in IMPROVEMENT_TRIGGERS
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, project_id, with_for_update=True)
        if project is None:
            raise Refused(NO_AGENT, 404)
        version = await versions_store.current_version(db, project.id)
        build = (
            await db.get(Build, version.build_id)
            if version is not None and version.build_id is not None
            else None
        )
        template = await plan_template(db, project.id, build)
        if template not in IMPROVE_TEMPLATES:
            raise Refused(WRONG_TEMPLATE)
        # An AI employee's version is its plan and learned rules: no build, no template to be on.
        employee = template == EMPLOYEE
        if employee and (version is None or version.build_id is not None):
            raise Refused(runs.NO_VERSION)
        if not employee and (version is None or build is None):
            raise Refused(NO_VERSION)
        assert version is not None
        if build is not None and not await on_latest_template(db, build):
            raise Refused(TEMPLATE_FIRST_MESSAGE)
        if trigger != "owner" and await held_for_deploy(db, project.id):
            raise Refused(HELD)  # a plan change waits for the owner: no surprise go-live
        if build_running(project.id) or project.status == "building":
            raise Refused(busy_message(project.id))
        if runs.busy(project.id):
            raise Refused(await runs.busy_detail(db, project.id))
        rows = list(
            await db.scalars(
                select(Improvement).where(
                    Improvement.project_id == project.id,
                    Improvement.status.in_(("running", "review")),
                )
            )
        )
        for row in rows:
            improve_run.end_if_interrupted(row)  # cut off by a restart: no run here owns it
        if any(r.status == "review" for r in rows):
            raise Refused(REVIEW_WAITING)
        if await saved.count(db, project.id) == 0:
            raise Refused(NO_CASES)
        payer = payer_id or project.owner_id
        capped = await cap_reached(db, app.state.settings, payer, datetime.now(UTC))
        if capped:
            raise Refused(capped, 429)
        if build is None:
            old_rules = version.rules or ""
        else:
            prompt = await db.scalar(
                select(BuildFile.content).where(
                    BuildFile.build_id == build.id, BuildFile.path == "prompt.md"
                )
            )
            old_rules = split_rules(prompt or "")[1]
        if not runs.reserve(project.id):
            raise Refused(await runs.busy_detail(db, project.id))
        try:
            row = Improvement(
                project_id=project.id,
                owner_id=project.owner_id,
                status="running",
                attempt=1,
                base_version_id=version.id,
                old_rules=old_rules,
                trigger=trigger,
            )
            db.add(row)
            await db.commit()
        except BaseException:
            runs.release(project.id)
            raise
    improve_run.start(
        app, row.id, project_id, **token_kw(personal_token_id), **improve_run.payer_kw(payer_id)
    )
    return row
