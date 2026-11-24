"""The Helm chart (ADR 0017, #222): every profile renders, and validates against the
Kubernetes schemas; the chart's copies of the OpenBao policies and the Keycloak realm
match the originals. Skipped without helm and kubeconform, unless AGENT_BUILDER_REQUIRE_HELM."""

import filecmp
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy" / "helm" / "agent-builder"
PROFILES = {
    "multi-tenant": ["multi-tenant"],
    "single-tenant": ["single-tenant"],
    "multi-tenant ha": ["multi-tenant", "ha"],
    "single-tenant ha": ["single-tenant", "ha"],
}


def tools():
    missing = [t for t in ("helm", "kubeconform") if shutil.which(t) is None]
    if missing:
        if os.environ.get("AGENT_BUILDER_REQUIRE_HELM") == "1":
            pytest.fail(f"missing {missing}")
        pytest.skip(f"install {missing} to test the chart")


def render(*values: str, external: bool = True) -> list[dict]:
    args = ["helm", "template", "ab", str(CHART)]
    for v in values:
        args += ["-f", str(CHART / "profiles" / f"{v}.yaml")]
    if external:
        args += ["-f", str(CHART / "ci" / "external.yaml")]
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout  # noqa: S603
    valid = subprocess.run(
        ["kubeconform", "-strict", "-summary", "-kubernetes-version", "1.33.0", "-"],  # noqa: S607
        input=out, capture_output=True, text=True,
    )  # fmt: skip
    assert valid.returncode == 0, valid.stdout + valid.stderr
    return [d for d in yaml.safe_load_all(out) if d]


def by_kind(docs, kind):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == kind}


@pytest.mark.parametrize("profile", PROFILES)
def test_every_production_profile_renders_valid_kubernetes(profile):
    tools()
    docs = render(*PROFILES[profile])
    deployments = by_kind(docs, "Deployment")
    assert set(deployments) == {"ab-gateway", "ab-worker", "ab-ui", "ab-model-proxy",
                                "ab-tika", "ab-clamav"}  # fmt: skip
    assert "ab-piece-runtime" not in deployments  # development only
    assert not any(d["metadata"]["name"].endswith(("-postgres", "-temporal", "-openbao"))
                   for d in docs)  # fmt: skip
    pdbs = by_kind(docs, "PodDisruptionBudget")
    assert bool(pdbs) == ("ha" in profile)
    if "ha" in profile:
        assert deployments["ab-gateway"]["spec"]["replicas"] == 3


def test_every_platform_pod_runs_hardened():
    tools()
    for d in by_kind(render("multi-tenant"), "Deployment").values():
        pod = d["spec"]["template"]["spec"]
        assert pod["securityContext"]["runAsNonRoot"] is True, d["metadata"]["name"]
        assert pod.get("automountServiceAccountToken") is False, d["metadata"]["name"]
        for c in pod["containers"] + pod.get("initContainers", []):
            s = c["securityContext"]
            assert s["readOnlyRootFilesystem"] and not s["allowPrivilegeEscalation"], c["name"]
            assert s["capabilities"]["drop"] == ["ALL"], c["name"]
            assert "resources" in c, c["name"]


def test_only_the_migrations_job_sees_the_owner_dsn():
    tools()
    docs = render("multi-tenant")
    for d in docs:
        if d["kind"] not in ("Deployment", "Job"):
            continue
        spec = d["spec"]["template"]["spec"]
        for c in spec["containers"] + spec.get("initContainers", []):
            keys = [e["valueFrom"]["secretKeyRef"]["key"] for e in c.get("env", [])
                    if "valueFrom" in e]  # fmt: skip
            if d["kind"] == "Job":
                assert keys == ["migrationUrl"]
            else:
                assert "migrationUrl" not in keys, (d["metadata"]["name"], c["name"])


def test_pieces_are_off_until_the_launcher_comes():
    tools()
    worker = by_kind(render("multi-tenant"), "Deployment")["ab-worker"]
    env = {
        e["name"]: e.get("value")
        for e in worker["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["PIECE_RUNTIME_URL"] == "none"


def test_evaluation_brings_its_own_state():
    tools()
    docs = render("single-tenant", "evaluation", external=False)
    names = set(by_kind(docs, "Deployment"))
    assert {"ab-postgres", "ab-temporal", "ab-openbao", "ab-seaweedfs", "ab-keycloak",
            "ab-piece-runtime"} <= names  # fmt: skip


def test_a_bare_install_says_what_it_needs():
    tools()
    answer = subprocess.run(["helm", "template", "ab", str(CHART)], capture_output=True,  # noqa: S603, S607
                            text=True)  # fmt: skip
    assert answer.returncode != 0 and "existingSecret is required" in answer.stderr


def test_the_charts_copies_match_their_originals():
    for name in os.listdir(ROOT / "deploy" / "openbao"):
        assert filecmp.cmp(ROOT / "deploy" / "openbao" / name,
                           CHART / "files" / "openbao" / name, shallow=False), name  # fmt: skip
    assert sorted(os.listdir(CHART / "files" / "openbao")) == sorted(
        os.listdir(ROOT / "deploy" / "openbao")
    )
    realm = "agent-builder-realm.json"
    original, copy = ROOT / "deploy" / "keycloak" / realm, CHART / "files" / "keycloak" / realm
    assert filecmp.cmp(original, copy, shallow=False)
