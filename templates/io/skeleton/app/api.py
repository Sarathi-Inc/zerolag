"""The REST API: start a run, read one, page through the history."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from . import feedback
from .caller import INVALID_USER, current_user, valid_user_id
from .runs import Run, Runner
from .store import ALL_USERS, InvalidInput

router = APIRouter()
router.include_router(feedback.router)


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Annotated[str, Field(strict=True)]  # length and blank checks: Runner.run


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
        "tool_calls": run.tool_calls or [],
    }


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/v1/runs")
async def create_run(body: RunIn, request: Request) -> dict[str, Any]:
    try:
        return _result(await _runner(request).run(body.input))
    except InvalidInput as e:
        raise HTTPException(422, str(e)) from None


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
