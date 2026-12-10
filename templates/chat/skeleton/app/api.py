"""The REST API: conversations, single runs, and the run history."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from . import feedback, memory
from .caller import INVALID_USER, current_user, valid_user_id
from .runs import ConversationNotFound, Run, Runner
from .store import ALL_USERS, InvalidInput

Message = Annotated[str, Field(strict=True)]  # length and blank checks: Runner.run

router = APIRouter()
router.include_router(feedback.router)


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Message
    conversation_id: str | None = None


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Message


def _reader(all_users: bool) -> Any:
    """Whose runs a read covers: the caller's own, or (key holder's `?allUsers=true`, only
    when no user header is sent) everyone's."""
    user = current_user()
    return ALL_USERS if all_users and user is None else user


def _runner(request: Request) -> Runner:
    return request.app.state.runner


def _result(run: Run) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "status": run.status,
        "output": run.output,
        "error": run.error,
        "conversation_id": run.conversation_id,
        "tool_calls": run.tool_calls or [],
    }


async def _run(request: Request, message: str, conversation_id: str | None) -> dict[str, Any]:
    try:
        return _result(await _runner(request).run(message, conversation_id))
    except InvalidInput as e:
        raise HTTPException(422, str(e)) from None
    except ConversationNotFound:
        raise HTTPException(404, "No conversation with that id.") from None


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/v1/runs")
async def create_run(body: RunIn, request: Request) -> dict[str, Any]:
    return await _run(request, body.input, body.conversation_id)


@router.post("/v1/conversations", status_code=201)
async def create_conversation(request: Request) -> dict[str, Any]:
    conv = await _runner(request).new_conversation()
    return {"conversation_id": conv.id, "created_at": conv.created_at.isoformat()}


@router.post("/v1/conversations/{conversation_id}/messages")
async def send_message(conversation_id: str, body: MessageIn, request: Request) -> dict[str, Any]:
    return await _run(request, body.message, conversation_id)


@router.get("/v1/runs/{run_id}")
async def get_run(run_id: str, request: Request, allUsers: bool = False) -> dict[str, Any]:
    run = await _runner(request).get(run_id, _reader(allUsers))
    if run is None:
        raise HTTPException(404, "No run with that id.")
    return run.to_dict()


@router.get("/v1/runs")
async def list_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
    allUsers: bool = False,
) -> dict[str, Any]:
    if cursor is not None and not (cursor.isascii() and cursor.isdigit() and len(cursor) <= 18):
        raise HTTPException(400, "That cursor isn't valid; use next_cursor from the last page.")
    runs, next_seq = await _runner(request).page(
        limit, int(cursor) if cursor else None, _reader(allUsers)
    )
    return {
        "runs": [r.to_dict(listed=True) for r in runs],
        "next_cursor": str(next_seq) if next_seq is not None else None,
    }


@router.delete("/v1/users/{user_id}", status_code=204)
async def delete_user(user_id: str, request: Request) -> Response:
    """Erase everything the agent holds for one user."""
    if not valid_user_id(user_id):
        raise HTTPException(400, INVALID_USER)
    deleted = await _runner(request).delete_user(user_id)
    return Response(status_code=204, headers={"X-Deleted": str(deleted)})


@router.get("/v1/users/{user_id}/memory")
async def list_memory(user_id: str, request: Request) -> dict[str, Any]:
    """The active facts the agent remembers about one user."""
    if not valid_user_id(user_id):
        raise HTTPException(400, INVALID_USER)
    runner = _runner(request)
    days = runner.memory.retention_days if runner.memory else None
    return {"memories": await memory.listing(runner.sessions, user_id, days)}


class MemoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Message


@router.post("/v1/users/{user_id}/memory", status_code=201)
async def add_memory(user_id: str, body: MemoryIn, request: Request) -> dict[str, Any]:
    """Add one fact about a user (the key holder's, e.g. a preference the owner accepted)."""
    if not valid_user_id(user_id):
        raise HTTPException(400, INVALID_USER)
    runner = _runner(request)
    if runner.memory is None:
        raise HTTPException(409, "This agent doesn't remember its users.")
    result = await memory.remember(runner.sessions, user_id, body.text)
    if not result["ok"]:
        raise HTTPException(409, result["error"])
    return {"id": result["id"]}


@router.delete("/v1/users/{user_id}/memory/{memory_id}", status_code=204)
async def delete_memory(user_id: str, memory_id: str, request: Request) -> Response:
    if not valid_user_id(user_id):
        raise HTTPException(400, INVALID_USER)
    if not await memory.delete_one(_runner(request).sessions, user_id, memory_id):
        raise HTTPException(404, memory.NO_SUCH)
    return Response(status_code=204)
