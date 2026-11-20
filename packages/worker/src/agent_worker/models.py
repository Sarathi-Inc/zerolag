"""Real models: the model activity's executor, through the model proxy (ADR 0011, #125).

Each model call goes to the proxy with the call's trusted context. The proxy holds the
provider credentials, enforces the deployment's model catalog and the spec's
fallbacks, and returns the parsed output and its usage. The interpreter applies the
spec's retry policy, as for every call.

A model call has no side effects, so an unknown outcome (a timeout) is a plain,
retryable failure here. What it may have cost is the ledger's business (#126-#128).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from agent_engine import ModelCall, NodeError, StepResult
from agent_spec import CanonicalError


class ProxyModels:
    def __init__(self, url: str, token: str, *, timeout: float = 600.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout  # the proxy's own provider timeouts are shorter

    def run(self, call: ModelCall) -> StepResult:
        body = {
            "provider": call.provider,
            "model_id": call.model_id,
            "fallbacks": list(call.fallbacks),
            "instructions": call.instructions,
            "input": dict(call.input),
            "output_schema": dict(call.output_schema),
            "max_output_tokens": call.max_output_tokens,
            "context": {
                "tenant_id": call.tenant_id,
                "principal_id": call.principal_id,
                "execution_id": call.execution_id,
                "node_id": call.node_id,
                "instance": call.instance,
                "attempt": call.attempt,
            },
        }
        result = self._post(body)
        if result.get("ok"):
            usage = result.get("usage") or {}
            tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            return StepResult(result["output"], tokens=tokens)
        error = result.get("error") or {}
        raise NodeError(
            _code(error.get("code")),
            str(error.get("message") or "the model call failed")[:500],
            retry_after=error.get("retry_after"),
        )

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - operator configuration
            f"{self.url}/v1/complete",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise NodeError(
                CanonicalError.INTERNAL_ERROR, f"the model proxy refused the call ({exc.code})"
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise NodeError(
                CanonicalError.MODEL_PROVIDER_ERROR,
                f"the model proxy is unreachable: {getattr(exc, 'reason', exc)}",
            ) from None


def _code(value: Any) -> CanonicalError:
    try:
        return CanonicalError(value)
    except ValueError:
        return CanonicalError.MODEL_PROVIDER_ERROR
