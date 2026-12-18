"""Request bodies and created answers for `/v1` calls that take a JSON body."""

from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from zerolag.outside.keys import OutsideRefused
from zerolag.outside.routes import _headers


async def json_body(request: Request, sentence: str) -> dict[str, Any]:
    """The request's JSON object body (an empty one is `{}`); anything else is a 422 with
    `sentence`."""
    if not (await request.body()).strip():
        return {}
    try:
        body = await request.json()
    except ValueError:
        raise OutsideRefused(422, sentence) from None
    if not isinstance(body, dict):
        raise OutsideRefused(422, sentence)
    return body


def created(body: dict[str, Any], status: int) -> JSONResponse:
    """`body` answered with `status` (201 or 202) and the public headers."""
    return JSONResponse(jsonable_encoder(body), status_code=status, headers=_headers())
