"""The local walkthrough (docs/walkthrough.md): sign in, publish, run on a real model,
approve, and see what it cost, through the gateway's public API only.

    uv run python scripts/walkthrough.py

Two people from the dev realm: sam (a member) runs the agent; alice (an owner, and a
support lead) approves its reply. Expects the local stack to be up and set up once
(the walkthrough's first steps).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx
import yaml

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8480")
KEYCLOAK = os.environ.get("KEYCLOAK_URL", "http://127.0.0.1:8180/realms/agent-builder")
SPEC = Path(__file__).resolve().parents[1] / "examples" / "reply-approval.yaml"
MESSAGE = "Hello, I was billed twice this month. Could you refund one of the charges?"


def step(text: str) -> None:
    print(f"\n▸ {text}")


def sign_in(user: str) -> dict[str, str]:
    response = httpx.post(
        f"{KEYCLOAK}/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "agent-builder",
            "username": user,
            "password": f"{user}-local-only",
            "scope": "openid",
        },
    )
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def main() -> int:
    client = httpx.Client(base_url=GATEWAY, timeout=60)

    step("Sign in as sam (a member) and alice (an owner and support lead)")
    sam, alice = sign_in("sam"), sign_in("alice")
    me = client.get("/v1/whoami", headers=sam)
    if me.status_code == 401:
        print(f"  {me.json()['error']['message']}: run the walkthrough's setup first")
        print("  (docs/walkthrough.md, 'Once: a tenant for the acme organisation').")
        return 1
    me.raise_for_status()
    print(f"  sam: tenant {me.json()['tenant_id']}, roles {me.json()['roles']}")

    step("Alice publishes examples/reply-approval.yaml")
    published = client.post(
        "/v1/agents", headers=alice, json={"spec": yaml.safe_load(SPEC.read_text())}
    )
    if published.status_code == 409:
        print("  already published: version 1.0.0")
    else:
        published.raise_for_status()
        print(f"  published {published.json()['version']}, {published.json()['spec_digest'][:19]}…")

    step("Sam runs it: a real model drafts the reply")
    made = client.post(
        "/v1/agents/reply-approval/runs", headers=sam, json={"input": {"message": MESSAGE}}
    )
    made.raise_for_status()
    run = made.json()
    print(f"  {made.status_code}: {run['status']} ({run['id'][:24]}…)")
    url = f"/v1/runs/{run['id']}"
    deadline = time.monotonic() + 300
    while run["status"] == "running":
        if time.monotonic() > deadline:
            print("  the model didn't answer within 5 minutes: is ollama up?")
            return 1
        time.sleep(2)
        run = client.get(url, headers=sam).json()
    if run["status"] != "waiting":
        print(f"  expected an approval, got {run['status']}: {run.get('error')}")
        return 1
    pending = run["pending"][0]
    print(f"  waiting for one of {pending['approver_roles']}, until {pending['expires_at']}")
    print(f"  draft: {pending['payload']['reply']}")

    decision = {"decision": "approved", "payload_hash": pending["payload_hash"]}
    approve = f"{url}/approvals/{pending['instance']}"

    step("Sam tries to approve it")
    refused = client.post(approve, headers=sam, json=decision)
    print(f"  {refused.status_code}: {refused.json()['error']['message']}")
    if refused.status_code != 403:
        return 1

    step("Alice approves the exact draft she was shown")
    done = client.post(approve, headers=alice, json=decision)
    done.raise_for_status()
    print(f"  {done.json()['status']}")

    step("Sam reads the result, and what it cost")
    result = client.get(f"{url}/result", headers=sam).json()
    final = client.get(url, headers=sam).json()
    print(f"  output: {result['output']}")
    print(f"  usage: {final['usage']['tokens']:.0f} tokens")
    charges = final.get("charges", {})
    print(f"  charged {charges.get('charged')} credits; at most {charges.get('at_most')}")
    return 0 if result["status"] == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
