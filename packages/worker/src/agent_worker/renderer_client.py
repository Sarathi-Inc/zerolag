"""The workers' side of the renderer (#246): stdlib only, so workers need no
WeasyPrint. The renderer itself is the `agent-renderer` package."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


class RendererError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


@dataclass
class RenderedPdf:
    pdf: bytes
    pages: int


class RendererClient:
    def __init__(self, url: str, token: str, *, timeout: float = 45.0) -> None:
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    async def render(self, template: str, data: dict[str, Any], *, max_pages: int) -> RenderedPdf:
        return await asyncio.to_thread(self._render, template, data, max_pages)

    def _render(self, template: str, data: dict[str, Any], max_pages: int) -> RenderedPdf:
        body = json.dumps({"template": template, "data": data, "max_pages": max_pages},
                          default=str).encode()  # fmt: skip
        request = urllib.request.Request(  # noqa: S310 - operator configuration
            f"{self.url}/render", data=body, method="POST",
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json"},
        )  # fmt: skip
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                pdf = response.read()
                return RenderedPdf(pdf, int(response.headers.get("X-Pages") or 0))
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read())["error"]
            except Exception:
                error = {"code": "internal_error", "message": f"the renderer answered {exc.code}",
                         "retryable": exc.code >= 500}  # fmt: skip
            raise RendererError(error["code"], error["message"],
                                retryable=bool(error.get("retryable"))) from None  # fmt: skip
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RendererError("unavailable", f"the renderer is unreachable: {exc}",
                                retryable=True) from None  # fmt: skip
