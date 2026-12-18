"""The Assistant's job kind: its tools, the chat messages they post, and its waits.

Registered with the job runtime as kind `assistant` (the routes start jobs of that kind).

Tools: the tool gateway's web, knowledge, app, browser and built-in tools, run as the owner's
Assistant identity through the gateway's own checks, memory's three when memory is on and the
chat isn't private (`memory/tools.py`), plus five of Zerolag's own:
- `share_plan {steps}` posts a `plan` message `{steps}`. It must come first: any other tool
  (but `final_answer`, `propose_employee`, `ask_person` and memory's three, which touch
  nothing outside Zerolag) called before a plan is refused, not run, and the model is told to
  share a plan.
- `progress {step}` posts a `progress` message `{step, text}` (the plan step's own text) when
  the model starts that step. The model calls it explicitly, often alongside the step's first
  tool. Neither it nor `share_plan` counts toward the job's step limit.
- `propose_employee {name, why, request}` posts an `employee` message; it creates nothing.
- `ask_person {question}` ends the job with a `question` message `{text}` (the job `done`);
  the person's answer is the thread's next job. Once per task: when the thread already has a
  question it is refused and the job carries on. Not offered to AI employees.
- `final_answer {text, sources?}` ends the job: a `result` message `{text, sources?}` (its
  numbered sources; a URL no tool step of the thread's jobs saw is kept as plain text), the job `done`.

Waits:
- A gateway tool answering `approval_required` posts an `approval` message `{approval_id}`
  (Studio renders the approval card inline) and the job waits (`waiting`) until the approval
  is answered and its actions have run, rejected or expired. The model then gets the
  approval's outcome: each action's result, or the decline or expiry sentence.
- `browser_task` posts a `browser` message `{run_id}` (Studio shows the live view, and Take
  over when needed) and the job waits until the browser job ends; the model then gets its
  `browser_status`.

Every gateway tool result and every wait's outcome reaches the model wrapped as untrusted
data. Only Zerolag's own tools' results (and the plan-first refusal) are not wrapped.
"""

import json
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, update

from zerolag.assistant import runtime as jobs
from zerolag.assistant import sources
from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantStep, AssistantThread
from zerolag.assistant.prompt import MAX_PLAN_STEPS, system_prompt
from zerolag.browser import runs as browser_runs
from zerolag.browser import tools as browser_tools
from zerolag.browser.models import BrowserRun
from zerolag.connections import approvals
from zerolag.connections import tools as app_tools
from zerolag.knowledge import tool as knowledge_tool
from zerolag.memory import tools as memory
from zerolag.skills import tools as skill_tools
from zerolag.tools.registry import REGISTRY

KIND = "assistant"
APPROVAL = "approval"  # waiter kinds
BROWSER = "browser"

SHARE_PLAN = "share_plan"
PROGRESS = "progress"
PROPOSE_EMPLOYEE = "propose_employee"
ASK_PERSON = "ask_person"
FINAL_ANSWER = "final_answer"
ASK_PREFIX = "ask_"  # Level 9's ask tools (`handoffs/tools.py`): replies are untrusted data
OWN = (SHARE_PLAN, PROGRESS, PROPOSE_EMPLOYEE, ASK_PERSON, FINAL_ANSWER)
# They touch nothing outside Zerolag (memory's tools post their own chat messages).
NO_PLAN_NEEDED = (FINAL_ANSWER, PROPOSE_EMPLOYEE, ASK_PERSON, *memory.NAMES, *skill_tools.NAMES)

WEB_TOOLS = ("web_search", "read_page")
BUILT_INS = ("calculator", "datetime_now")
GATEWAY_TOOLS = (
    *WEB_TOOLS,
    knowledge_tool.NAME,
    *app_tools.NAMES,
    *BUILT_INS,
)

TITLE_MAX = 60
STEP_TEXT_MAX = 120

# What the model is told (Zerolag's own sentences, not shown to the person).
PLAN_FIRST = (
    "Not run: share your plan first. Call share_plan with 1 to "
    f"{MAX_PLAN_STEPS} short steps, then call this tool again."
)
PLAN_FIRST_RESULT = {"ok": False, "error": PLAN_FIRST, "not_run": True}
BAD_PLAN = f"A plan needs 1 to {MAX_PLAN_STEPS} short steps, each a few words."
PLAN_SHARED = "Plan shared. Call progress with a step's number when you start that step."
NO_PLAN = "There's no plan yet: call share_plan first."
BAD_STEP = "That step isn't in the plan."
PROGRESS_SHOWN = "Progress shown."
EMPLOYEE_SHOWN = (
    "The person sees a card offering to create this AI employee. Nothing is created unless "
    "they click it."
)
BAD_EMPLOYEE = "An AI employee proposal needs a name, why it fits and the request to build it."
QUESTION_MAX = 500
BAD_QUESTION = f"A question needs 1 to {QUESTION_MAX} characters."
ASKED_ALREADY = (
    "You already asked a question in this task. Make a sensible assumption, say it in your "
    "answer, and carry on."
)

_STRING = {"type": "string", "minLength": 1}


def _own_schemas() -> dict[str, tuple[str, dict]]:
    return {
        SHARE_PLAN: (
            (
                "Show the person your plan before doing anything else: 1 to "
                f"{MAX_PLAN_STEPS} short steps. Call it again to revise the plan."
            ),
            {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_PLAN_STEPS,
                        "items": {**_STRING, "maxLength": STEP_TEXT_MAX},
                    }
                },
                "required": ["steps"],
                "additionalProperties": False,
            },
        ),
        PROGRESS: (
            "Show the person which plan step you are starting (its number, from 1).",
            {
                "type": "object",
                "properties": {"step": {"type": "integer", "minimum": 1}},
                "required": ["step"],
                "additionalProperties": False,
            },
        ),
        PROPOSE_EMPLOYEE: (
            (
                "Offer the person an AI employee for recurring or long-lived work: a card with "
                "a Create button. It creates nothing by itself."
            ),
            {
                "type": "object",
                "properties": {
                    "name": {**_STRING, "maxLength": 80},
                    "why": {**_STRING, "maxLength": 400},
                    "request": {**_STRING, "maxLength": 4000},
                },
                "required": ["name", "why", "request"],
                "additionalProperties": False,
            },
        ),
        ASK_PERSON: (
            (
                "Ask the person one short question when the request is genuinely unclear and "
                "no sensible assumption exists. Ask before share_plan and before any other "
                "tool. At most once per task."
            ),
            {
                "type": "object",
                "properties": {"question": {**_STRING, "maxLength": QUESTION_MAX}},
                "required": ["question"],
                "additionalProperties": False,
            },
        ),
        FINAL_ANSWER: (
            (
                "Finish the job with its result for the person, in plain sentences. List the "
                "sources the text cites as [n], in order, in sources."
            ),
            {
                "type": "object",
                "properties": {
                    "text": {**_STRING, "maxLength": 20_000},
                    "sources": {
                        "type": "array",
                        "maxItems": sources.MAX_SOURCES,
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {**_STRING, "maxLength": sources.TITLE_MAX},
                                "url": {"type": "string", "maxLength": sources.URL_MAX},
                            },
                            "required": ["title"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        ),
    }


# --- what the job has posted -----------------------------------------------------------------


async def _job_messages(ctx: jobs.JobContext, kind: str) -> list[dict]:
    async with ctx.app.state.sessionmaker() as db:
        rows = (
            await db.scalars(
                select(AssistantMessage.body_json)
                .where(AssistantMessage.job_id == ctx.job_id, AssistantMessage.kind == kind)
                .order_by(AssistantMessage.created_at, AssistantMessage.id)
            )
        ).all()
    return [jobs.unseal(r, ctx.settings) or {} for r in rows]


async def _plan(ctx: jobs.JobContext) -> list[str] | None:
    plans = await _job_messages(ctx, "plan")
    return list(plans[-1].get("steps") or []) if plans else None


# --- Zerolag's own tools ---------------------------------------------------------------------


async def share_plan(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    steps = data.get("steps")
    if (
        not isinstance(steps, list)
        or not 1 <= len(steps) <= MAX_PLAN_STEPS
        or not all(isinstance(s, str) and s.strip() for s in steps)
    ):
        return jobs.ToolOutcome({"ok": False, "error": BAD_PLAN})
    clean = [" ".join(s.split())[:STEP_TEXT_MAX] for s in steps]
    await ctx.post("plan", {"steps": clean})
    numbered = [{"step": i, "text": s} for i, s in enumerate(clean, start=1)]
    return jobs.ToolOutcome({"ok": True, "steps": numbered, "message": PLAN_SHARED})


async def progress(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    plan = await _plan(ctx)
    if not plan:
        return jobs.ToolOutcome({"ok": False, "error": NO_PLAN})
    step = data.get("step")
    if isinstance(step, bool) or not isinstance(step, int) or not 1 <= step <= len(plan):
        return jobs.ToolOutcome({"ok": False, "error": BAD_STEP})
    await ctx.post("progress", {"step": step, "text": plan[step - 1]})
    return jobs.ToolOutcome({"ok": True, "step": step, "message": PROGRESS_SHOWN})


async def propose_employee(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    fields = {k: data.get(k) for k in ("name", "why", "request")}
    if not all(isinstance(v, str) and v.strip() for v in fields.values()):
        return jobs.ToolOutcome({"ok": False, "error": BAD_EMPLOYEE})
    body = {
        "name": fields["name"].strip()[:80],
        "why": fields["why"].strip()[:400],
        "request": fields["request"].strip()[:4000],
    }
    await ctx.post("employee", body)
    return jobs.ToolOutcome({"ok": True, "message": EMPLOYEE_SHOWN})


def _title_of(text: str) -> str:
    text = " ".join(text.split())
    return f"{text[: TITLE_MAX - 3]}..." if len(text) > TITLE_MAX else text


def _first_request(messages: Any) -> str:
    for m in messages if isinstance(messages, list) else []:
        if isinstance(m, dict) and m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(
                    b.get("text", "") for b in content if isinstance(b, dict) and "text" in b
                )
    return ""


async def final_answer(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    text = data.get("text")
    text = text.strip() if isinstance(text, str) else ""
    cited: list[dict] = []
    async with ctx.app.state.sessionmaker() as db:
        if data.get("sources"):
            # Only URLs a tool step of this thread (the task: every job in it) saw stay links.
            rows = (
                await db.execute(
                    select(AssistantStep.name, AssistantStep.body_json)
                    .join(AssistantJob, AssistantJob.id == AssistantStep.job_id)
                    .where(
                        AssistantJob.thread_id == ctx.thread_id,
                        AssistantJob.owner_id == ctx.owner_id,
                        AssistantStep.kind == "tool",
                    )
                )
            ).all()
            seen = sources.seen_urls(
                [(name, jobs.unseal(body, ctx.settings) or {}) for name, body in rows]
            )
            cited = sources.validate(data.get("sources"), seen)
        await _title_thread(ctx, db)
    return jobs.ToolOutcome({"ok": True}, final=text or "Done.", sources=cited or None)


async def _title_thread(ctx: jobs.JobContext, db: Any) -> None:
    """A thread without a title takes it from the job's first request."""
    job = await db.get(AssistantJob, ctx.job_id)
    if job is not None:
        title = _title_of(_first_request(jobs.unseal(job.input_json, ctx.settings)))
        if title:
            await db.execute(
                update(AssistantThread)
                .where(AssistantThread.id == ctx.thread_id, AssistantThread.title == "")
                .values(title=title)
            )
            await db.commit()


async def ask_person(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    """Ends the job with a `question` message; the person's answer starts the next job in
    the thread. Once per task (thread): a second ask is refused and the job carries on."""
    question = data.get("question")
    question = " ".join(question.split()) if isinstance(question, str) else ""
    if not question:
        return jobs.ToolOutcome({"ok": False, "error": BAD_QUESTION})
    async with ctx.app.state.sessionmaker() as db:
        asked = await db.scalar(
            select(AssistantMessage.id)
            .where(
                AssistantMessage.thread_id == ctx.thread_id,
                AssistantMessage.kind == "question",
            )
            .limit(1)
        )
        if asked is not None:
            return jobs.ToolOutcome({"ok": False, "error": ASKED_ALREADY})
        await _title_thread(ctx, db)
    return jobs.ToolOutcome({"ok": True}, final=question[:QUESTION_MAX], final_kind="question")


# --- around every tool: plan first, approvals and browser jobs become waits --------------------


def _inner(body: dict) -> dict:
    inner = body.get("result")
    return inner if isinstance(inner, dict) else {}


async def _posted_approval(ctx: jobs.JobContext, approval_id: str) -> bool:
    return any(b.get("approval_id") == approval_id for b in await _job_messages(ctx, "approval"))


async def _on_helper_thread(ctx: jobs.JobContext) -> bool:
    """The job runs in a collaborator's helper thread (their test of an AI employee). Fails
    closed: a thread that isn't found gets the collaborator's wording, which promises nothing
    about who answers."""
    async with ctx.app.state.sessionmaker() as db:
        found = (
            await db.execute(
                select(AssistantThread.helper_user_id).where(AssistantThread.id == ctx.thread_id)
            )
        ).first()
    return found is None or found[0] is not None


async def around_tool(ctx: jobs.JobContext, name: str, data: dict, run) -> jobs.ToolOutcome:
    if name not in (SHARE_PLAN, *NO_PLAN_NEEDED) and await _plan(ctx) is None:
        return jobs.ToolOutcome(dict(PLAN_FIRST_RESULT))  # refused: never run
    outcome = await run()
    if (
        name in OWN
        or name in skill_tools.NAMES
        or outcome.wait is not None
        or outcome.final is not None
    ):
        return outcome
    inner = _inner(outcome.result)
    approval_id = inner.get("approval_id")
    if inner.get("status") == "approval_required" and isinstance(approval_id, str):
        if not await _posted_approval(ctx, approval_id):  # a repeat ask shares one card
            card: dict[str, Any] = {"approval_id": approval_id}
            if await _on_helper_thread(ctx):
                # Only the owner answers it: the collaborator's chat says so.
                card["text"] = approvals.MSG_WAITING_OWNER
            await ctx.post("approval", card)
        outcome.wait = jobs.Wait(APPROVAL, approval_id)
        return outcome
    run_id = inner.get("run_id")
    if name == browser_tools.BROWSER_TASK and inner.get("ok") and isinstance(run_id, str):
        await ctx.post("browser", {"run_id": run_id})
        outcome.wait = jobs.Wait(BROWSER, run_id)
    return outcome


# --- the waiters -----------------------------------------------------------------------------


def _as_token(ctx: jobs.JobContext) -> Any:
    """What the gateway's status readers look at: the owner and the agent (the Assistant)."""
    return SimpleNamespace(owner_id=ctx.owner_id, agent_id=ctx.agent_id, purpose="assistant")


def _caller(ctx: jobs.JobContext) -> Any:
    from zerolag.tools.routes import AppCaller

    return AppCaller(ctx.app)


ITEM_OPEN = ("pending", "running")


async def approval_outcome(ctx: jobs.JobContext, approval_id: str) -> dict | None:
    """None while the approval waits for the person or its approved actions still run; then
    `approval_status`'s answer (each action's result, or the decline or expiry sentence).
    Read directly, not through the gateway: polls are not tool calls."""
    status = await app_tools.approval_status(_caller(ctx), _as_token(ctx), approval_id)
    result = dict(status.result or {})
    state = result.get("status")
    if state == "pending":
        return None
    if state in ("approved", "partly_approved") and any(
        i.get("status") in ITEM_OPEN for i in result.get("items") or []
    ):
        return None
    result["ok"] = state == "done" or state in ("approved", "partly_approved")
    # The reads an app_propose batch ran at once (and what an employee tool left out of the
    # batch) come along with the outcome.
    earlier = await _asked_with(ctx, approval_id)
    for key in ("reads", "counts", "skipped"):
        if key in earlier:
            result[key] = earlier[key]
    return result


async def _asked_with(ctx: jobs.JobContext, approval_id: str) -> dict:
    async with ctx.app.state.sessionmaker() as db:
        body = await db.scalar(
            select(AssistantStep.body_json)
            .where(AssistantStep.job_id == ctx.job_id, AssistantStep.approval_id == approval_id)
            .order_by(AssistantStep.seq.desc())
            .limit(1)
        )
    stored = (jobs.unseal(body, ctx.settings) or {}) if body else {}
    result = stored.get("result") if isinstance(stored, dict) else None
    return _inner(result) if isinstance(result, dict) else {}


async def browser_outcome(ctx: jobs.JobContext, run_id: str) -> dict | None:
    """None while the browser job runs (or waits on an approval or the person); then its
    `browser_status`."""
    async with ctx.app.state.sessionmaker() as db:
        status = await db.scalar(
            select(BrowserRun.status).where(
                BrowserRun.id == run_id,
                BrowserRun.owner_id == ctx.owner_id,
                BrowserRun.agent_id == ctx.agent_id,
            )
        )
    if status in browser_runs.ACTIVE:
        return None
    return await browser_tools.browser_status(_caller(ctx), _as_token(ctx), run_id)


# --- the spec --------------------------------------------------------------------------------


def wrap_result(name: str, result: dict) -> str:
    """Zerolag's own tools' results (and the plan-first refusal) as they are; everything
    else (gateway tools, waits' outcomes) as untrusted data. An ask tool's result (another
    agent's reply, or the hand-off waiter's outcome) is always untrusted data."""
    if name.startswith(ASK_PREFIX) and name != ASK_PERSON:
        return jobs.wrap_untrusted(name, result)
    if name in skill_tools.NAMES and isinstance(result.get("text"), str):
        return result["text"]  # the person's own skill: not untrusted data
    if name in OWN or result == PLAN_FIRST_RESULT:
        data = json.dumps(result, ensure_ascii=False, default=str)
        return f"Result of {name} (from Zerolag):\n{data}"
    return jobs.wrap_untrusted(name, result)


def gateway_tool_names(app: Any) -> list[str]:
    names = list(GATEWAY_TOOLS)
    if browser_runs.enabled(app):  # Browserbase unset: the browser isn't offered
        names += list(browser_tools.NAMES)
    return [n for n in names if n in REGISTRY]


def base_tools(app: Any) -> list[jobs.JobTool]:
    """The gateway tools and Zerolag's own five (memory's are added by `build`)."""
    own = _own_schemas()
    runs = {
        SHARE_PLAN: share_plan,
        PROGRESS: progress,
        PROPOSE_EMPLOYEE: propose_employee,
        ASK_PERSON: ask_person,
        FINAL_ANSWER: final_answer,
    }
    tools = [
        jobs.JobTool(REGISTRY[n].name, REGISTRY[n].description, REGISTRY[n].input_schema)
        for n in gateway_tool_names(app)
    ]
    tools += [
        jobs.JobTool(
            name,
            own[name][0],
            own[name][1],
            runs[name],
            repeatable=True,
            counts=name not in (SHARE_PLAN, PROGRESS),
        )
        for name in OWN
    ]
    return tools


async def with_memory(ctx: jobs.JobContext, tools: list[jobs.JobTool]) -> tuple[list, str]:
    """`tools` plus memory's, and memory's prompt section; unchanged and "" when memory is
    off or the thread is private."""
    section = await memory.prompt_additions(ctx)
    return (tools + memory.memory_tools(ctx), section) if section else (tools, "")


async def build(ctx: jobs.JobContext) -> jobs.JobSpec:
    tools = base_tools(ctx.app)
    if ctx.outside:  # an outside task (a personal token's): it can't offer the person a card
        tools = [t for t in tools if t.name != PROPOSE_EMPLOYEE]
    tools, section = await with_memory(ctx, tools)
    skills, skill_section = await skill_tools.for_delegate(ctx)
    tools += skills
    # Level 9: one ask tool per member (every owned AI employee and deployed chat or io agent).
    from zerolag.handoffs.tools import ask_tools

    asks, members = await ask_tools(ctx, taken=[t.name for t in tools])
    tools += asks
    return jobs.JobSpec(
        system_prompt=system_prompt(
            section, outside=ctx.outside, members=members, skills=skill_section
        ),
        tools=tools,
        wrap_result=wrap_result,
        around_tool=around_tool,
    )


jobs.register_kind(KIND, build)
jobs.register_waiter(APPROVAL, approval_outcome)
jobs.register_waiter(BROWSER, browser_outcome)
