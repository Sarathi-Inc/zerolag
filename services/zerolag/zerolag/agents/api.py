"""The REST API (ported from the chat and io skeletons' app/api.py): single runs and the run
history for both; conversations for chat. Memory and feedback routes live in memory.py and feedback.py."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from zerolag.agents.caller import INVALID_USER, current_user, valid_user_id
from zerolag.agents.models import NativeRun
from zerolag.agents.runs import Runner
from zerolag.agents.store import ALL_USERS, ConversationNotFound, InvalidInput, run_dict

Message = Annotated[str, Field(strict=True)]  # length and blank checks: Runner.run


class ChatRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Message
    conversation_id: str | None = None


class IoRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Message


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


def _result(run: NativeRun, chat: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "run_id": run.id,
        "status": run.status,
        "output": run.output,
        "error": run.error,
    }
    if chat:
        result["conversation_id"] = run.conversation_id
    result["tool_calls"] = run_dict(run)["tool_calls"]
    return result


async def _run(request: Request, message: str, conversation_id: str | None) -> dict[str, Any]:
    runner = _runner(request)
    try:
        return _result(await runner.run(message, conversation_id), runner.chat)
    except InvalidInput as e:
        raise HTTPException(422, str(e)) from None
    except ConversationNotFound:
        raise HTTPException(404, "No conversation with that id.") from None


def _common() -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/v1/runs/{run_id}")
    async def get_run(run_id: str, request: Request, allUsers: bool = False) -> dict[str, Any]:
        run = await _runner(request).get(run_id, _reader(allUsers))
        if run is None:
            raise HTTPException(404, "No run with that id.")
        return run_dict(run)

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
            "runs": [run_dict(r, listed=True) for r in runs],
            "next_cursor": str(next_seq) if next_seq is not None else None,
        }

    @router.delete("/v1/users/{user_id}", status_code=204)
    async def delete_user(user_id: str, request: Request) -> Response:
        """Erase everything the agent holds for one user."""
        if not valid_user_id(user_id):
            raise HTTPException(400, INVALID_USER)
        deleted = await _runner(request).delete_user(user_id)
        return Response(status_code=204, headers={"X-Deleted": str(deleted)})

    return router


def chat_router() -> APIRouter:
    router = _common()

    @router.post("/v1/runs")
    async def create_run(body: ChatRunIn, request: Request) -> dict[str, Any]:
        return await _run(request, body.input, body.conversation_id)

    @router.post("/v1/conversations", status_code=201)
    async def create_conversation(request: Request) -> dict[str, Any]:
        conv = await _runner(request).new_conversation()
        return {"conversation_id": conv.id, "created_at": conv.created_at.isoformat()}

    @router.post("/v1/conversations/{conversation_id}/messages")
    async def send_message(
        conversation_id: str, body: MessageIn, request: Request
    ) -> dict[str, Any]:
        return await _run(request, body.message, conversation_id)

    return router


def io_router() -> APIRouter:
    router = _common()

    @router.post("/v1/runs")
    async def create_run(body: IoRunIn, request: Request) -> dict[str, Any]:
        return await _run(request, body.input, None)

    return router


def router_for(template: str) -> APIRouter:
    return chat_router() if template == "chat" else io_router()
