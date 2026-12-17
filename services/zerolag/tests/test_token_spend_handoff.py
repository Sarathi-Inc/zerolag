"""Build-from-your-AI-tool plan 1, Task 2: a hand-off's job carries its caller's personal token."""

# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import update
from test_assistant_brain import Script
from test_handoffs_employee import (
    ANSWER,
    REQUEST,
    _fresh_dbos_database,
    _job,
    _row,
    _setup,
    running,
    settings,
)

from zerolag.assistant.models import AssistantJob
from zerolag.handoffs import to_employee
from zerolag.outside import tokens


async def test_a_hand_off_child_job_carries_the_token(running):
    app = running
    Script(app, [ANSWER])
    ctx, pos, member = await _setup(app, outside=True)
    async with app.state.sessionmaker() as db:
        pt, _ = await tokens.create(
            db,
            ctx.owner_id,
            name="Claude Code",
            permissions=["delegate"],
            all_agents=True,
            project_ids=[],
            daily_cap_usd=Decimal("1.00"),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.execute(
            update(AssistantJob)
            .where(AssistantJob.id == ctx.job_id)
            .values(personal_token_id=pt.id)
        )
        await db.commit()
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    row = await _row(app, out.wait.ref)
    assert (await _job(app, row.job_id)).personal_token_id == pt.id
