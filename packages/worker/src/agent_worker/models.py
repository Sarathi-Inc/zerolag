"""Real models: the model activity's executor, through the model proxy (ADR 0011, #125).

Each model call goes to the proxy with the call's trusted context. The proxy holds the
provider credentials, enforces the deployment's model catalog and the spec's
fallbacks, and returns the parsed output and its usage. The interpreter applies the
spec's retry policy, as for every call.

A model call has no side effects, so an unknown outcome (a timeout) is a plain,
retryable failure here. What it may have cost is the ledger's: an answer is priced
from the call's pinned rates (#127), and a failure says whether the provider may have
charged (`ModelCallFailed.charged`), so the activity settles, releases or keeps the
hold pending.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from agent_engine import ModelCall, NodeError, StepResult
from agent_spec import CanonicalError
from agent_telemetry import inject


class ModelCallFailed(NodeError):
    """A failed model call, and whether the provider may have charged for it."""

    def __init__(self, code, message, *, charged="no", usage=None, retry_after=None):  # type: ignore[no-untyped-def]
        super().__init__(code, message, retry_after=retry_after)
        self.charged = charged  # "no" | "yes" | "unknown"
        self.usage = usage or {}


class ProxyModels:
    def __init__(
        self, url: str, token: str, *, timeout: float = 600.0, notifier: Any = None
    ) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout  # the proxy's own provider timeouts are shorter
        # chat_stream.StreamNotifier: a chat reply's text, relayed as it comes (#251)
        self.notifier = notifier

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
        if call.stream and self.notifier is not None:
            body["stream"] = True
            result = self._post_streamed(body, call)
        else:
            result = self._post(body)
        if result.get("ok"):
            usage = dict(result.get("usage") or {})
            usage.update(provider=call.provider, model_id=result.get("model_id"))
            tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            return StepResult(
                result["output"],
                cost_credits=_cost(call, usage),
                tokens=tokens,
                event_id=result.get("event_id") or None,
                usage=usage,
            )
        error = result.get("error") or {}
        raise ModelCallFailed(
            _code(error.get("code")),
            str(error.get("message") or "the model call failed")[:500],
            charged=str(error.get("charged") or "unknown"),
            usage=result.get("usage"),
            retry_after=error.get("retry_after"),
        )

    def _post_streamed(self, body: dict[str, Any], call: ModelCall) -> dict[str, Any]:
        """The proxy's answer a line at a time: the reply's text as it grows, relayed on
        the conversation's channel, then the result, as `_post` would return it."""

        def lines(response: Any) -> dict[str, Any]:
            for raw in response:
                event = json.loads(raw)
                if "result" in event:
                    self.notifier.send(call.stream, {"run": call.execution_id, "end": True})
                    return event["result"]
                if "delta" in event:
                    self.notifier.send(call.stream, {"run": call.execution_id,
                                                     "text": event["delta"]})  # fmt: skip
                elif event.get("restart"):  # a fallback model starts the answer again
                    self.notifier.send(call.stream, {"run": call.execution_id,
                                                     "restart": True})  # fmt: skip
            ended = "the model proxy's answer ended early"
            raise ModelCallFailed(CanonicalError.MODEL_PROVIDER_ERROR, ended, charged="unknown")

        return self._post(body, read=lines)

    def _post(self, body: dict[str, Any], read: Any = None) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - operator configuration
            f"{self.url}/v1/complete",
            data=json.dumps(body).encode(),
            # The trace continues in the service called (#38).
            headers=inject(
                {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
            ),
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                return read(response) if read else json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise NodeError(
                CanonicalError.INTERNAL_ERROR, f"the model proxy refused the call ({exc.code})"
            ) from None
        except TimeoutError:
            raise ModelCallFailed(
                CanonicalError.MODEL_PROVIDER_ERROR,
                "the model proxy didn't answer in time",
                charged="unknown",  # it may have reached the provider
            ) from None
        except (urllib.error.URLError, OSError) as exc:
            raise ModelCallFailed(
                CanonicalError.MODEL_PROVIDER_ERROR,
                f"the model proxy is unreachable: {getattr(exc, 'reason', exc)}",
                charged="no",
            ) from None


def _cost(call: ModelCall, usage: dict[str, Any]) -> float:
    """What the answer cost, at the prices pinned on the call (0 without a rate card)."""
    if not call.billing:
        return 0.0
    from agent_engine.rates import model_cost

    return model_cost(
        dict(call.billing),
        int(usage.get("input_tokens") or 0),
        int(usage.get("output_tokens") or 0),
    )


def _code(value: Any) -> CanonicalError:
    try:
        return CanonicalError(value)
    except ValueError:
        return CanonicalError.MODEL_PROVIDER_ERROR
