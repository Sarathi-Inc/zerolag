"""The model proxy: the only route to model providers (ADR 0011 §1, #125).

    POST /v1/complete   one model call -> {ok, output, usage, event_id, attempts}
                        or {ok: false, error: {code, message, retryable, charged}, attempts}
    GET  /healthz

The worker's model activity calls it, with `Authorization: Bearer $MODEL_PROXY_TOKEN`
and the call's trusted context (tenant, principal, execution, node, attempt). Agents
never reach it, and provider credentials never leave it.

* **Only the catalog's models** (`MODEL_CATALOG`, a models.yaml). An unknown provider
  or model ID is refused before anything is sent.
* **Failover only to the spec's listed targets**, in order, after a retryable error.
  Every attempt is in the answer, with whether it may have been charged.
* **Credentials from OpenBao** (`api_key_secret` in the catalog: a KV v2 path whose
  `api_key` field is the key), read when needed and cached briefly.
* **Logs hold IDs, outcomes and token counts**, never instructions, inputs or outputs.

Settings: MODEL_PROXY_TOKEN (required), MODEL_CATALOG, MODEL_PROXY_HOST/PORT
(127.0.0.1:8487), OPENBAO_ADDR and OPENBAO_TOKEN (for providers that need a key).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agent_openbao import TokenSource, current, renew, token_source

from .anthropic_messages import complete as anthropic_complete
from .catalog import ModelCatalog
from .openai_compatible import complete

log = logging.getLogger("agent_model_proxy")
MAX_BODY = 8 * 2**20


class Secrets:
    """Provider keys from OpenBao's KV v2 engine, cached for a few minutes."""

    def __init__(
        self, address: str | None, token: str | TokenSource | None, ttl: float = 300.0
    ) -> None:
        self.address = (address or "").rstrip("/")
        self.token = token
        self.ttl = ttl
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def api_key(self, path: str | None) -> str | None:
        if not path:
            return None
        with self._lock:
            hit = self._cache.get(path)
            if hit and time.monotonic() - hit[0] < self.ttl:
                return hit[1]
        if not self.address or not self.token:
            raise RuntimeError(f"{path} needs OpenBao (OPENBAO_ADDR, and a token or role)")
        key = self._read(path)
        with self._lock:
            self._cache[path] = (time.monotonic(), key)
        return key

    def _read(self, path: str, *, again: bool = True) -> str:
        mount, _, rest = path.partition("/")
        request = urllib.request.Request(  # noqa: S310 - the operator's OpenBao
            f"{self.address}/v1/{mount}/data/{rest}",
            headers={"X-Vault-Token": current(self.token)},  # type: ignore[arg-type]
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
                return json.loads(response.read())["data"]["data"]["api_key"]
        except urllib.error.HTTPError as exc:
            if exc.code == 403 and again and renew(self.token):  # type: ignore[arg-type]
                return self._read(path, again=False)  # expired early: log in again
            raise


def run_call(
    catalog: ModelCatalog,
    secrets: Secrets,
    body: dict[str, Any],
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """One model call, with the spec's fallbacks. The answer lists every attempt. With
    `on_event`, it streams (#251): `{"delta": text}` as the reply's text grows, and
    `{"restart": true}` when a fallback starts the answer again."""
    targets = [(str(body["provider"]), str(body["model_id"]))]
    for fallback in body.get("fallbacks") or []:
        provider, _, model_id = str(fallback).partition("/")
        targets.append((provider, model_id))
    attempts: list[dict[str, Any]] = []
    result: dict[str, Any] = {}
    for provider_name, model_id in targets:
        found = catalog.get(provider_name, model_id)
        if found is None:
            result = {
                "ok": False,
                "error": {
                    "code": "model_provider_error",
                    "message": f"{provider_name}/{model_id} isn't in this deployment's catalog",
                    "retryable": False,
                    "charged": "no",
                },
            }
        else:
            provider, model = found
            on_text = None
            if on_event is not None:
                from .streaming import ReplyText

                if attempts:
                    on_event({"restart": True})  # a fallback: the answer starts again
                reader = ReplyText()

                def on_text(piece: str, reader: ReplyText = reader) -> None:
                    text = reader.feed(piece)
                    if text:
                        on_event({"delta": text})

            try:
                adapter = anthropic_complete if provider.type == "anthropic" else complete
                result = adapter(
                    provider,
                    model,
                    instructions=str(body["instructions"]),
                    input=body.get("input") or {},
                    output_schema=dict(body["output_schema"]),
                    max_output_tokens=int(body["max_output_tokens"]),
                    api_key=lambda p=provider: secrets.api_key(p.api_key_secret),
                    on_text=on_text,
                )
            except RuntimeError as exc:  # a key the deployment can't read
                result = {
                    "ok": False,
                    "error": {
                        "code": "model_provider_error",
                        "message": str(exc),
                        "retryable": False,
                        "charged": "no",
                    },
                }
        attempt = {"provider": provider_name, "model_id": model_id, "ok": result["ok"]}
        if not result["ok"]:
            attempt.update(code=result["error"]["code"], charged=result["error"]["charged"])
        if "usage" in result:
            attempt["usage"] = result["usage"]
        attempts.append(attempt)
        if result["ok"] or not result["error"].get("retryable"):
            break  # done, or an answer another model wouldn't change
    return {**result, "attempts": attempts}


def make_handler(
    catalog: ModelCatalog, secrets: Secrets, token: str
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-builder-model-proxy"
        sys_version = ""

        def log_message(self, *args: object) -> None:  # never bodies
            return

        def do_GET(self) -> None:
            if self.path != "/healthz":
                return self._json(404, {"error": "not found"})
            self._json(200, {"ok": True, "models": len(catalog.models)})

        def do_POST(self) -> None:
            if self.path != "/v1/complete":
                return self._json(404, {"error": "not found"})
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return self._json(401, {"error": "unauthorised"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "request too large"})
            try:
                body = json.loads(self.rfile.read(length))
                for field in ("provider", "model_id", "instructions", "output_schema"):
                    if field not in body:
                        raise KeyError(field)
            except (ValueError, KeyError) as exc:
                return self._json(400, {"error": f"bad request: {exc}"})
            started = time.monotonic()
            context = body.get("context") or {}
            from opentelemetry.trace import SpanKind

            from agent_telemetry import annotate, extract, tracer

            # The worker's trace continues here (#38): the provider call, under the run's.
            with tracer("agent-model-proxy").start_as_current_span(
                "model.complete", context=extract(self.headers), kind=SpanKind.SERVER
            ):
                annotate(
                    tenant__id=context.get("tenant_id"),
                    execution__id=context.get("execution_id"),
                    node__id=context.get("node_id"),
                    node__instance=context.get("instance"),
                    model__provider=body["provider"],
                    model__id=body["model_id"],
                )
                if body.get("stream"):
                    self._stream_head()
                    result = run_call(catalog, secrets, body, self._line)
                else:
                    result = run_call(catalog, secrets, body)
                usage = result.get("usage") or {}
                annotate(
                    model__served=result.get("model"),
                    outcome="succeeded" if result["ok"] else "failed",
                    error__code=None if result["ok"] else result["error"]["code"],
                    charged=None if result["ok"] else result["error"].get("charged"),
                    model__input_tokens=usage.get("input_tokens"),
                    model__output_tokens=usage.get("output_tokens"),
                )
                self._log_call(context, result, usage, started)
            if body.get("stream"):
                self._line({"result": result})
            else:
                self._json(200, result)

        def _stream_head(self) -> None:
            """One JSON object a line: what the reply's text adds, then the result."""
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()  # HTTP/1.0: the answer ends when the connection closes

        def _line(self, event: dict[str, Any]) -> None:
            self.wfile.write(json.dumps(event).encode() + b"\n")
            self.wfile.flush()

        def _log_call(self, context, result, usage, started):  # type: ignore[no-untyped-def]
            """Inside the call's span, so the line carries its trace ID."""
            log.info(
                "call %s/%s node=%s tenant=%s -> %s in=%s out=%s %.0fms",
                context.get("execution_id"),
                context.get("instance"),
                context.get("node_id"),
                context.get("tenant_id"),
                "ok" if result["ok"] else result["error"]["code"],
                usage.get("input_tokens"),
                usage.get("output_tokens"),
                (time.monotonic() - started) * 1000,
            )

        def _json(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main() -> None:
    from agent_telemetry import setup

    setup("agent-model-proxy")  # spans to OTEL_EXPORTER_OTLP_ENDPOINT, when it's set (#38)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s trace=%(trace_id)s %(message)s"
    )
    token = os.environ["MODEL_PROXY_TOKEN"]
    if len(token) < 16:
        raise SystemExit("MODEL_PROXY_TOKEN must be at least 16 characters")
    catalog = ModelCatalog.load(os.environ.get("MODEL_CATALOG", "models.yaml"))
    # A static token in development; a Kubernetes login on a cluster (ADR 0017 §5, #231).
    secrets = Secrets(os.environ.get("OPENBAO_ADDR"), token_source())
    host = os.environ.get("MODEL_PROXY_HOST", "127.0.0.1")
    port = int(os.environ.get("MODEL_PROXY_PORT", "8487"))
    server = ThreadingHTTPServer((host, port), make_handler(catalog, secrets, token))
    log.info("model proxy on %s:%s with %d models", host, port, len(catalog.models))
    server.serve_forever()


if __name__ == "__main__":
    main()
