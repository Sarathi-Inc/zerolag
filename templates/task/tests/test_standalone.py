"""The standalone package: docker-compose.yml, README.md and .env.example of a rendered
task agent. `test_docker_build_and_task` builds and runs it for real and is opt-in:
`ZEROLAG_DOCKER=1 uv run pytest templates/task/tests/test_standalone.py -q`."""

import copy
import importlib
import importlib.util
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path

import httpx2
import pytest
import yaml

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _load("templates_conftest_standalone", HERE.parents[1] / "conftest.py")
S = _load("task_durability_scenarios_standalone", HERE / "durability" / "scenarios.py")


def build(tmp_path, tools=None):
    return C.render(
        "task", copy.deepcopy(C.TASK_PRD), {"prompt.md": C.PROMPT}, tmp_path, tools=tools
    )


def test_compose_has_volume_and_grace(tmp_path):
    compose = yaml.safe_load((build(tmp_path) / "docker-compose.yml").read_text())
    agent = compose["services"]["agent"]
    assert "agent-data:/agent/data" in agent["volumes"]
    assert "agent-data" in compose["volumes"]
    assert agent["stop_grace_period"] == "30s"
    assert agent["env_file"] == ".env"
    assert any(p.startswith("127.0.0.1:8000:") for p in agent["ports"])
    assert "searxng" in compose["services"]


def test_compose_comment_names_what_the_volume_holds(tmp_path):
    text = (build(tmp_path) / "docker-compose.yml").read_text()
    assert "tasks.db" in text and "dbos.sqlite" in text
    assert "runs.db" not in text


def test_readme_mentions_every_endpoint(tmp_path):
    readme = (build(tmp_path) / "README.md").read_text()
    for needle in (
        "POST /v1/tasks",
        "GET /v1/tasks/{task_id}",
        "GET /v1/tasks/{task_id}/items",
        "GET /v1/tasks/{task_id}/events",
        "POST /v1/tasks/{task_id}/cancel",
        "GET /v1/tasks",
        "/health",
        "Idempotency-Key",
        "Last-Event-ID",
        "/mcp",
        "start_task",
        "get_task",
        "cancel_task",
        "/.well-known/agent-card.json",
        "/a2a",
        "message/send",
        "webhook-id",
        "webhook-timestamp",
        "webhook-signature",
        "WEBHOOK_SECRET",
        "PUBLIC_URL",
        "result_url",
        "tasks.db",
        "dbos.sqlite",
        "stop_grace_period",
    ):
        assert needle in readme, needle
    # the notes carried from reviews
    assert "relative" in readme
    assert "push" in readme.lower() and "token" in readme.lower()
    assert "plan it started with" in readme
    assert "Refund helper" in readme


def test_readme_verify_snippet_works(tmp_path):
    """The README's Python snippet verifies a message the agent signed."""
    readme = (build(tmp_path) / "README.md").read_text()
    code = re.search(r"```python\n(.*?)```", readme, re.DOTALL).group(1)
    assert code.count("\n") <= 14
    import base64
    import time as _t

    webhooks = importlib.import_module(f"{_pkg(tmp_path)}.webhooks")
    body = b'{"type":"task.succeeded"}'
    stamp = int(_t.time())
    padded = "whsec_" + base64.b64encode(b"s" * 24).decode()
    unpadded = "whsec_" + base64.b64encode(b"s" * 25).decode().rstrip("=")  # the agent takes it
    env: dict = {}
    exec(code, env)  # noqa: S102 - the README's own snippet, checked here
    for secret in (padded, unpadded):
        headers = {
            "webhook-id": "msg_1",
            "webhook-timestamp": str(stamp),
            "webhook-signature": webhooks.sign(secret, "msg_1", stamp, body),
        }
        assert env["verify"](secret, headers, body) is True
        assert env["verify"](secret, headers, body + b" ") is False


def _pkg(tmp_path):
    main = C.import_main(build(tmp_path / "imported"))
    return main.__name__.rpartition(".")[0]


def test_env_example_has_webhook_secret(tmp_path):
    text = (build(tmp_path) / ".env.example").read_text()
    assert re.search(r"^WEBHOOK_SECRET=$", text, re.MULTILINE)
    assert (
        "python -c \"import secrets,base64;print('whsec_'+base64.b64encode(secrets.token_bytes(24)).decode())\""
        in text
    )
    assert "docker-compose.yml" in text and "searxng" in text.lower()


# ---- the real thing

needs_docker = pytest.mark.skipif(
    os.environ.get("ZEROLAG_DOCKER") != "1", reason="ZEROLAG_DOCKER=1 builds and runs it in Docker"
)


def _compose(project, package, *args, check=True, timeout=600):
    return subprocess.run(
        ["docker", "compose", "-p", project, *args],
        cwd=package,
        check=check,
        timeout=timeout,
        capture_output=True,
        text=True,
    )


@needs_docker
def test_docker_build_and_task(tmp_path):
    """Build the rendered package, start a research task, restart the container in the
    middle of it, and the task still completes. Its own compose project, a random host
    port (never 8000), and the fake model on this machine. The test needs no web search,
    so it drops the searxng service (a slow pull) and the agent's dependency on it."""
    project = f"zl-tasktest-{secrets.token_hex(4)}"
    package = build(tmp_path / "pkg", tools=[])
    port = S.H.free_port()
    assert port != 8000
    compose_file = package / "docker-compose.yml"
    compose = yaml.safe_load(compose_file.read_text())
    del compose["services"]["searxng"]
    compose["services"]["agent"].pop("depends_on")
    compose["services"]["agent"]["ports"] = [f"127.0.0.1:{port}:8000"]
    compose["services"]["agent"]["extra_hosts"] = ["host.docker.internal:host-gateway"]
    compose_file.write_text(yaml.safe_dump(compose))
    script = {
        "0": S.C.wants(S.C.tool_use("write_note", {"text": "A note.", "sources": []}, id="t0"))
    }
    script["1"] = S.finish_report("# Report D\n\nDone after a restart.")
    services = S.Services(script, hold_model="1")
    key = "docker-test-key"
    try:
        with S.served(services, "0.0.0.0") as url:
            (package / ".env").write_text(
                f"MODEL_API_KEY=k\nAGENT_API_KEY={key}\n"
                f"MODEL_BASE_URL=http://host.docker.internal:{url.rsplit(':', 1)[1]}\n"
            )
            _compose(project, package, "up", "--build", "-d", "--no-deps", "agent")
            headers = {"Authorization": f"Bearer {key}"}
            base = f"http://127.0.0.1:{port}"
            S.wait_until(lambda: _up(base), timeout=120, what="the agent to answer /health")
            r = httpx2.post(
                f"{base}/v1/tasks", json={"input": "Research it."}, headers=headers, timeout=30
            )
            assert r.status_code == 202, r.text
            task_id = r.json()["id"]
            services.wait_held()  # the model call for turn 1 is in flight
            _compose(project, package, "restart", "agent")
            services.release()
            S.wait_until(lambda: _up(base), timeout=120, what="the agent after its restart")

            def done():
                t = httpx2.get(f"{base}/v1/tasks/{task_id}", headers=headers, timeout=10).json()
                return t if t["status"] in S.TERMINAL else None

            task = S.wait_until(done, timeout=120, what="the task to end")
        assert task["status"] == "succeeded", task
        assert "Done after a restart." in task["result"]
    finally:
        _compose(project, package, "down", "-v", "--remove-orphans", check=False)
        shutil.rmtree(tmp_path, ignore_errors=True)


def _up(base):
    try:
        return httpx2.get(f"{base}/health", timeout=2).status_code == 200
    except httpx2.HTTPError:
        return False
