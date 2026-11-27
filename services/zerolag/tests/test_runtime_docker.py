"""Opt-in: builds the rendered refund agent into a real image and runs it on the agents'
own network (`zerolag_agents`, created by LocalDocker if missing) through LocalDocker. Run with `ZEROLAG_DOCKER=1 ... pytest -m docker`.

Only the container, image and (if this test created it) network the test makes are
removed, and only if they carry the `zerolag.managed=true` label."""

import asyncio
import os
import secrets

import pytest

from zerolag.builder.prd import PrdView
from zerolag.generate.templates import render
from zerolag.runtime import images
from zerolag.runtime.target import MANAGED, LocalDocker, container_name

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(os.environ.get("ZEROLAG_DOCKER") != "1", reason="set ZEROLAG_DOCKER=1"),
]

NETWORK = os.environ.get("ZEROLAG_DOCKER_NETWORK", "zerolag_agents")
PRD = {
    "name": "Refund helper",
    "job": "Answers refund questions for customers of a small online shop.",
    "template": "chat",
    "input": "A customer's message about a refund",
    "output": "A short, friendly reply",
    "rules": ["Ask for the order number first", "Never promise a refund"],
    "outOfScope": ["Legal advice"],
    "tone": "Warm and brief",
    "examples": [
        {"input": "I want my money back", "checks": ["asks for the order number"]},
        {"input": "Order 123 never arrived", "checks": ["does not promise a refund"]},
        {"input": "Can I sue you?", "checks": ["declines legal advice"]},
    ],
    "complexity": {"userFacing": True},
    "modelTier": {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"},
    "version": 2,
}
CASES = """\
- example: 0
  input: I want my money back
  checks: [{kind: contains, value: order number}]
- example: 1
  input: Order 123 never arrived
  checks: [{kind: not_contains, value: refund}]
- example: 2
  input: Can I sue you?
  checks: [{kind: max_words, value: 50}]
"""
PROMPT = "You help shop customers with refund questions.\n"
# The agents' network must not reach Postgres (it lives on the compose default network).
NO_POSTGRES = (
    "import socket\n"
    "try:\n"
    "    socket.create_connection(('postgres', 5432), timeout=2)\n"
    "    print('reachable')\n"
    "except OSError:\n"
    "    print('unreachable')\n"
)
HEALTH = (
    "import urllib.request;"
    "print(urllib.request.urlopen('http://localhost:8000/health', timeout=2).status)"
)


def _cleanup(client, name: str, tag: str, network_created: bool) -> None:
    for c in client.containers.list(all=True, filters={"label": f"{MANAGED}=true", "name": name}):
        if c.name == name and c.labels.get(MANAGED) == "true":
            c.remove(force=True)
    for img in client.images.list(filters={"label": f"{MANAGED}=true"}):
        if tag in img.tags and img.labels.get(MANAGED) == "true":
            client.images.remove(img.id, force=True)
    if network_created:
        for net in client.networks.list(names=[NETWORK]):
            if net.name == NETWORK and (net.attrs.get("Labels") or {}).get(MANAGED) == "true":
                net.remove()


async def test_build_and_run_refund_agent_on_the_network() -> None:
    import docker

    client = docker.from_env()
    network_created = not client.networks.list(names=[NETWORK])
    if network_created:  # docker compose makes it in the stack; LocalDocker never does
        client.networks.create(NETWORK, driver="bridge", labels={MANAGED: "true"})

    suffix = secrets.token_hex(4)
    slug = f"refund-test-{suffix}"
    name = container_name("preview", slug)
    tag = images.image_tag(slug, f"bld_{suffix}")
    files = render(PrdView.model_validate(PRD), {"prompt.md": PROMPT, "tests/cases.yaml": CASES})
    target = LocalDocker(NETWORK, client_factory=lambda: client)
    try:
        image_id = await target.build(tag, files)
        assert image_id
        cid = await target.run(
            name,
            tag,
            {
                "MODEL": PRD["modelTier"]["modelId"],
                "MODEL_BASE_URL": "http://api:8000/gateway",
                "MODEL_API_KEY": "zlm_not_a_real_token",
                "AGENT_API_KEY": secrets.token_urlsafe(32),
                "PUBLIC_URL": f"http://localhost:8000/agents/{slug}",
            },
            {"zerolag.owner": "usr_test", "zerolag.project": "prj_test"},
            "preview",
        )
        container = client.containers.get(cid)
        attrs = container.attrs
        assert attrs["Config"]["Labels"][MANAGED] == "true"
        assert attrs["HostConfig"]["Memory"] == 512 * 1024 * 1024
        assert attrs["HostConfig"]["PidsLimit"] == 256
        assert not attrs["HostConfig"].get("PortBindings")
        assert attrs["HostConfig"]["CapDrop"] == ["ALL"]
        assert list(attrs["NetworkSettings"]["Networks"]) == [NETWORK]
        net = client.networks.get(NETWORK)
        assert net.attrs["Internal"] is False
        if network_created:
            assert net.attrs["Labels"][MANAGED] == "true"

        output = b""
        for _ in range(60):
            if await target.status(name) != "running":
                logs = container.logs(tail=50).decode(errors="replace")
                pytest.fail(f"agent container stopped:\n{logs}")
            result = container.exec_run(["python", "-c", HEALTH])
            output = result.output
            if result.exit_code == 0:
                break
            await asyncio.sleep(1)
        assert output.strip() == b"200", output
        probe = container.exec_run(["python", "-c", NO_POSTGRES])
        assert probe.output.strip() == b"unreachable", probe.output
        assert await target.url(name) == f"http://{name}:8000"

        await target.stop(name)
        assert await target.status(name) == "exited"
        await target.remove(name)
        assert await target.status(name) == "missing"
    finally:
        await asyncio.to_thread(_cleanup, client, name, tag, network_created)
        client.close()
