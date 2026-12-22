"""`/v1` calls that try an agent: saved tests (add, edit, run, read a run), feedback on a run,
and the test session (start it, run an io agent, chat with a chat agent). Needs `build`. Each
runs the Studio's own function as the owner, directly: nothing live changes, so none of them
becomes a confirmation request. What the agent produced (outputs, replies) is untrusted data.
"""

import json
import re
from typing import Any

from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.feedback.routes import EMPLOYEE_ORIGINS, FeedbackBody
from zerolag.feedback.routes import rate_run as studio_rate_run
from zerolag.outside.keys import OutsideRefused
from zerolag.proxy.tokens import acting_for
from zerolag.public_api import views
from zerolag.public_api.body import created, json_body
from zerolag.public_api.core import Ctx, agent, call
from zerolag.runtime import preview
from zerolag.sharing.access import AgentAccess, not_owner, payer_id_of
from zerolag.versions import cases as saved
from zerolag.versions import routes as version_routes
from zerolag.versions import store as versions_store

BAD_CASE = "The test must be a JSON object under `case`."
BAD_VERSION = "The version must be a whole number of 1 or more."
BAD_FEEDBACK = (
    "Feedback needs a `run_id`, a `rating` of up or down, and optionally a `correction` "
    "of at most 2,000 characters."
)
BAD_ORIGIN = "Feedback `origin` must be {allowed} for this agent."
BAD_INPUT = "The input must be text of 1 to 100,000 characters."
BAD_CHAT = "The message must be text of 1 to 100,000 characters."
BAD_CONVERSATION = "The conversation id isn't valid."
AGENT_FAILED = "The agent couldn't answer that. Try again."
AGENT_ORIGINS = ("test", "activity")
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _id_ok(value: Any) -> bool:
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _data(response: Response) -> Any:
    """What a Studio preview route answered: its JSON, or a sentence when the agent failed."""
    if response.status_code >= 400:
        raise OutsideRefused(502, AGENT_FAILED)
    try:
        return json.loads(bytes(response.body))
    except ValueError:
        raise OutsideRefused(502, AGENT_FAILED) from None


# --- saved tests -------------------------------------------------------------------------


ADD_TEST_BODY = {
    "case": "object: the test as the Test tab saves it (its input and checks)",
}


@call("POST", "/v1/agents/{project_id}/tests", "add_test", "build", body=ADD_TEST_BODY)
async def add_test(ctx: Ctx, project_id: str) -> Any:
    """Save a test for the agent."""
    body = await json_body(ctx.request, BAD_CASE)
    return created(await add_test_view(ctx, project_id, body.get("case")), 201)


async def add_test_view(ctx: Ctx, project_id: str, case: Any) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    row = await version_routes.add_case(
        ctx.owner,
        None,
        access,
        _case_body(case),
        ctx.request,  # type: ignore[arg-type]
    )
    return {"id": row["id"]}


def _case_body(case: Any) -> version_routes.CaseBody:
    try:
        return version_routes.CaseBody(case=case)
    except ValidationError:
        raise OutsideRefused(422, BAD_CASE) from None


EDIT_TEST_BODY = {
    "case": "object: the test's new content, as the Test tab saves it",
}


@call("PUT", "/v1/agents/{project_id}/tests/{case}", "edit_test", "build", body=EDIT_TEST_BODY)
async def edit_test(ctx: Ctx, project_id: str, case: str) -> dict[str, Any]:
    """Change one of the agent's saved tests."""
    body = await json_body(ctx.request, BAD_CASE)
    return await edit_test_view(ctx, project_id, case, body.get("case"))


async def edit_test_view(ctx: Ctx, project_id: str, case_id: str, case: Any) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    row = await version_routes.edit_case(
        case_id,
        ctx.owner,
        None,
        access,
        _case_body(case),
        ctx.request,  # type: ignore[arg-type]
    )
    return {"id": row["id"]}


async def _current_version(db: AsyncSession, project: Project) -> int:
    """The version the Studio runs the tests on: the agent's current one (1 when it has none,
    and the Studio says so)."""
    current = await versions_store.current_version(db, project.id)
    return current.number if current is not None else 1


def _version(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise OutsideRefused(422, BAD_VERSION)
    return value


RUN_TESTS_BODY = {
    "version": "optional whole number, 1 or more (default the current version)",
}


@call("POST", "/v1/agents/{project_id}/tests/runs", "run_tests", "build", body=RUN_TESTS_BODY)
async def run_tests(ctx: Ctx, project_id: str) -> Any:
    """Run the agent's saved tests on its current version or the one given."""
    body = await json_body(ctx.request, BAD_VERSION)
    return created(await run_tests_view(ctx, project_id, body.get("version")), 202)


async def run_tests_view(ctx: Ctx, project_id: str, version: Any = None) -> dict[str, Any]:
    number = _version(version)
    access = await agent(ctx, project_id, "edit")
    if number is None:
        number = await _current_version(ctx.db, access.project)
    run = await version_routes.start_run(
        ctx.owner,
        None,
        access,
        version_routes.RunBody(version=number),
        ctx.request,  # type: ignore[arg-type]
    )
    return {"id": run["id"]}


@call("GET", "/v1/agents/{project_id}/tests/runs/{run}", "get_test_run", "build")
async def get_test_run(ctx: Ctx, project_id: str, run: str) -> dict[str, Any]:
    """One test run and its results."""
    return await get_test_run_view(ctx, project_id, run)


async def get_test_run_view(ctx: Ctx, project_id: str, run_id: str) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    shown = await version_routes.get_run(run_id, access, ctx.request)
    total, passed = shown["total"], shown["passed"]
    cases = [
        {
            "id": r.get("caseId"),
            "passed": bool(r.get("passed")),
            "output": views.untrusted(r.get("output")),
        }
        for r in shown["results"]
        if isinstance(r, dict)
    ]
    return {
        "id": shown["id"],
        "status": shown["status"],
        "passed": passed,
        "failed": total - passed if total is not None and passed is not None else None,
        "cases": cases,
    }


# --- feedback ----------------------------------------------------------------------------


GIVE_FEEDBACK_BODY = {
    "run_id": "text: the run's id (up to 128 letters, digits, - or _)",
    "rating": "up or down",
    "correction": "optional text, up to 2,000 characters: what the answer should have been",
    "origin": "optional: test or activity for an agent, chat or routine for an AI employee",
    "from": "optional: the older name for origin, read only when origin is absent",
}


@call("POST", "/v1/agents/{project_id}/feedback", "give_feedback", "build", body=GIVE_FEEDBACK_BODY)
async def give_feedback(ctx: Ctx, project_id: str) -> Any:
    """Rate one of the agent's runs, with a correction if it was wrong."""
    body = await json_body(ctx.request, BAD_FEEDBACK)
    # `origin`, as on /mcp; `from` is still read when `origin` is absent (an earlier name)
    origin = body.get("origin", body.get("from"))
    view = await give_feedback_view(
        ctx, project_id, body.get("run_id"), body.get("rating"), body.get("correction"), origin
    )
    return created(view, 201)


async def give_feedback_view(
    ctx: Ctx,
    project_id: str,
    run_id: Any,
    rating: Any,
    correction: Any = None,
    origin: Any = None,
) -> dict[str, Any]:
    access = await agent(ctx, project_id, "edit")
    employee = (await saved.plan_data(ctx.db, access.project.id)).get("template") == "employee"
    allowed = EMPLOYEE_ORIGINS if employee else AGENT_ORIGINS
    if origin is None:
        origin = allowed[0]
    if origin not in allowed:
        raise OutsideRefused(422, BAD_ORIGIN.format(allowed=" or ".join(allowed)))
    try:
        body = FeedbackBody.model_validate(
            {"runId": run_id, "rating": rating, "correction": correction, "from": origin}
        )
    except ValidationError:
        raise OutsideRefused(422, BAD_FEEDBACK) from None
    with acting_for(access.personal_token_id):  # the sorting it starts counts on the token
        item = await studio_rate_run(
            ctx.owner,
            None,  # type: ignore[arg-type]
            access,
            body,
            ctx.request,
        )
    return {"id": item["id"]}


# --- the test session --------------------------------------------------------------------


async def _session(ctx: Ctx, project_id: str) -> AgentAccess:
    """The agent as the Studio's preview routes take it; the call's writes are committed first
    so no connection is held while the agent answers."""
    access = await agent(ctx, project_id, "edit")
    # a co-editor's token: the session is theirs (their account pays) and hides the owner's
    # spending refusals, as the Studio's preview routes do for them
    ctx.request.state.collaborator = not_owner(access)
    ctx.request.state.payer = payer_id_of(access) or access.project.owner_id
    ctx.request.state.own_session = ctx.request.state.payer != access.project.owner_id
    await ctx.db.commit()
    return access


@call("POST", "/v1/agents/{project_id}/preview", "start_preview", "build")
async def start_preview(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Start a test preview of the agent's current version."""
    return await start_preview_view(ctx, project_id)


async def start_preview_view(ctx: Ctx, project_id: str) -> dict[str, Any]:
    access = await _session(ctx, project_id)
    # a session the token starts carries it: the agent's model calls count toward its cap
    with acting_for(access.personal_token_id):
        state = await preview.start_preview(
            ctx.request,
            None,  # type: ignore[arg-type]
            access.project,
        )
    return {"status": state["status"], "expires_at": state["expiresAt"]}


PREVIEW_RUN_BODY = {
    "input": "text, 1 to 100,000 characters: the input to run",
}


@call("POST", "/v1/agents/{project_id}/preview/runs", "preview_run", "build", body=PREVIEW_RUN_BODY)
async def preview_run(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Send the agent's test preview one input and get its answer."""
    body = await json_body(ctx.request, BAD_INPUT)
    return await preview_run_view(ctx, project_id, body.get("input"))


async def preview_run_view(ctx: Ctx, project_id: str, text: Any) -> dict[str, Any]:
    try:
        body = preview.RunBody(input=text)
    except ValidationError:
        raise OutsideRefused(422, BAD_INPUT) from None
    project = (await _session(ctx, project_id)).project
    shown = await preview.preview_run(ctx.request, None, project, body)  # type: ignore[arg-type]
    run = _data(shown)
    run_id = run.get("run_id") if isinstance(run, dict) else None
    if not _id_ok(run_id):  # the agent's own text: never passed on as an id
        raise OutsideRefused(502, AGENT_FAILED)
    return {"id": run_id, "output": views.untrusted(run)}


PREVIEW_CHAT_BODY = {
    "message": "text, 1 to 100,000 characters: your message",
    "conversation_id": "optional: the conversation to go on with; a new one when absent",
}


@call(
    "POST",
    "/v1/agents/{project_id}/preview/messages",
    "preview_chat",
    "build",
    body=PREVIEW_CHAT_BODY,
)
async def preview_chat(ctx: Ctx, project_id: str) -> dict[str, Any]:
    """Send the agent's test preview a chat message."""
    body = await json_body(ctx.request, BAD_CHAT)
    return await preview_chat_view(
        ctx, project_id, body.get("message"), body.get("conversation_id")
    )


async def preview_chat_view(
    ctx: Ctx, project_id: str, message: Any, conversation_id: Any = None
) -> dict[str, Any]:
    try:
        body = preview.MessageBody(message=message)
    except ValidationError:
        raise OutsideRefused(422, BAD_CHAT) from None
    if conversation_id is not None and not _id_ok(conversation_id):
        raise OutsideRefused(422, BAD_CONVERSATION)
    project = (await _session(ctx, project_id)).project
    if conversation_id is None:
        started = _data(await preview.preview_conversation(ctx.request, None, project))
        conversation_id = started.get("conversation_id") if isinstance(started, dict) else None
        if not _id_ok(conversation_id):  # the agent's text: never put in a path
            raise OutsideRefused(502, AGENT_FAILED)
    reply = _data(
        await preview.preview_message(
            conversation_id,
            ctx.request,
            None,
            project,
            body,  # type: ignore[arg-type]
        )
    )
    return {"conversation_id": conversation_id, "reply": views.untrusted(reply)}
