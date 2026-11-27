from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

_BODY_METHODS = {"POST", "PUT", "PATCH"}


async def require_json(request: Request) -> None:
    """CSRF guard (with SameSite=Lax): body-carrying requests must be application/json."""
    if request.method not in _BODY_METHODS:
        return
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="Content-Type must be application/json")


def anthropic_error(
    status: int, type_: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"type": "error", "error": {"type": type_, "message": message}},
        headers=headers,
    )
