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


def render(*values: str, external: bool = True, sets: tuple[str, ...] = ()) -> list[dict]:
    args = ["helm", "template", "ab", str(CHART)]
    for v in values:
        args += ["-f", str(CHART / "profiles" / f"{v}.yaml")]
    if external:
        args += ["-f", str(CHART / "ci" / "external.yaml")]
    for s in sets:
        args += [
            "--set-string" if s.startswith("sandbox.launcher.packagePublicKey") else "--set",
            s,
        ]
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout  # noqa: S603
    valid = subprocess.run(
        # KEDA's ScaledObject is a CRD kubeconform has no schema for: checked below instead.
        ["kubeconform", "-strict", "-summary", "-kubernetes-version", "1.33.0",  # noqa: S607
         "-skip", "ScaledObject", "-"],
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
    assert set(deployments) == {"ab-gateway", "ab-worker-runs", "ab-worker-system",
                                "ab-worker-ingestion", "ab-ui", "ab-model-proxy",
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
    worker = by_kind(render("multi-tenant"), "Deployment")["ab-worker-runs"]
    env = {
        e["name"]: e.get("value")
        for e in worker["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["PIECE_RUNTIME_URL"] == "none"


def test_evaluation_brings_its_own_state():
    tools()
    docs = render("single-tenant", "evaluation", external=False)
    for so in by_kind(docs, "ScaledObject").values():  # reachable from KEDA's namespace
        assert all(t["metadata"]["endpoint"] == "ab-temporal.default.svc:7233"
                   for t in so["spec"]["triggers"])  # fmt: skip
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


def env_of(deployment):
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value") for e in container["env"]}


def test_workers_split_by_queue_and_scale_on_their_backlog():
    """ADR 0017 §4, #230: each group polls its own queues; KEDA scales it on them."""
    tools()
    docs = render("multi-tenant")
    deployments, scaled = by_kind(docs, "Deployment"), by_kind(docs, "ScaledObject")
    work = {name: env_of(d)["WORKER_QUEUES"] for name, d in deployments.items()
            if name.startswith("ab-worker-")}  # fmt: skip
    assert work == {"ab-worker-runs": "runs", "ab-worker-system": "connections,maintenance",
                    "ab-worker-ingestion": "ingestion"}  # fmt: skip
    queues = {name: sorted(t["metadata"]["taskQueue"] for t in so["spec"]["triggers"])
              for name, so in scaled.items()}  # fmt: skip
    assert queues == {"ab-worker-runs": ["agents-standard"],
                      "ab-worker-system": ["connections", "platform-maintenance"],
                      "ab-worker-ingestion": ["knowledge-ingestion"]}  # fmt: skip
    for name, so in scaled.items():
        assert so["spec"]["scaleTargetRef"]["name"] == name
        assert "replicas" not in deployments[name]["spec"]  # KEDA owns the count
        for t in so["spec"]["triggers"]:
            assert t["type"] == "temporal"
            assert t["metadata"]["endpoint"] == "temporal-frontend.temporal:7233"
            assert t["metadata"]["namespace"] == "agent-builder"
            assert t["metadata"]["queueTypes"] == "workflow,activity"
    mins = {name: so["spec"]["minReplicaCount"] for name, so in scaled.items()}
    assert mins == {"ab-worker-runs": 1, "ab-worker-system": 1, "ab-worker-ingestion": 0}
    # The queue KEDA watches is the one the gateway starts runs on, and workers poll.
    for name in ("ab-gateway", "ab-worker-runs"):
        assert env_of(deployments[name])["AGENT_TASK_QUEUE"] == "agents-standard"
    ha = {n: so["spec"]["minReplicaCount"] for n, so in
          by_kind(render("multi-tenant", "ha"), "ScaledObject").items()}  # fmt: skip
    assert ha == {"ab-worker-runs": 2, "ab-worker-system": 2, "ab-worker-ingestion": 1}


def test_without_keda_every_group_runs_at_least_one():
    tools()
    out = subprocess.run(  # noqa: S603
        ["helm", "template", "ab", str(CHART), "-f", str(CHART / "ci" / "external.yaml"),  # noqa: S607
         "--set", "keda.enabled=false"], capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    docs = [d for d in yaml.safe_load_all(out) if d]
    assert not by_kind(docs, "ScaledObject")
    replicas = {n: d["spec"]["replicas"] for n, d in by_kind(docs, "Deployment").items()
                if n.startswith("ab-worker-")}  # fmt: skip
    assert replicas == {"ab-worker-runs": 1, "ab-worker-system": 1, "ab-worker-ingestion": 1}


def test_each_service_logs_in_to_openbao_as_its_own_role():
    """ADR 0017 §5, #231: no shared token; a short-lived projected ServiceAccount token,
    for OpenBao's audience only, and the role that carries just that service's policies."""
    tools()
    deployments = by_kind(render("multi-tenant"), "Deployment")
    roles = {
        "ab-gateway": "agent-builder-gateway",
        "ab-worker-runs": "agent-builder-worker",
        "ab-worker-system": "agent-builder-worker",
        "ab-worker-ingestion": "agent-builder-worker",
        "ab-model-proxy": "agent-builder-model-proxy",
    }
    for name, role in roles.items():
        pod = deployments[name]["spec"]["template"]["spec"]
        env = env_of(deployments[name])
        assert env["OPENBAO_K8S_ROLE"] == role, name
        assert "OPENBAO_TOKEN" not in env, name
        assert pod["serviceAccountName"] == name.replace("-runs", "").replace(
            "-system", "").replace("-ingestion", ""), name  # fmt: skip
        assert pod["automountServiceAccountToken"] is False  # only the projected one
        [projected] = [v["projected"] for v in pod["volumes"] if v["name"] == "openbao-token"]
        [source] = projected["sources"]
        assert source["serviceAccountToken"]["audience"] == "openbao"
        assert source["serviceAccountToken"]["expirationSeconds"] == 3600
    for name in ("ab-ui", "ab-tika", "ab-clamav"):  # they never talk to OpenBao
        volumes = deployments[name]["spec"]["template"]["spec"]["volumes"]
        assert not any(v["name"] == "openbao-token" for v in volumes), name


def test_a_shared_token_is_still_possible():
    tools()
    out = subprocess.run(  # noqa: S603
        ["helm", "template", "ab", str(CHART), "-f", str(CHART / "ci" / "external.yaml"),  # noqa: S607
         "--set", "openbao.auth=token", "--set", "openbao.existingSecret=bao"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    gateway = by_kind([d for d in yaml.safe_load_all(out) if d], "Deployment")["ab-gateway"]
    [container] = gateway["spec"]["template"]["spec"]["containers"]
    names = {e["name"] for e in container["env"]}
    assert "OPENBAO_TOKEN" in names and "OPENBAO_K8S_ROLE" not in names


def test_evaluation_openbao_creates_a_role_per_service():
    tools()
    docs = render("single-tenant", "evaluation", external=False)
    [binding] = by_kind(docs, "ClusterRoleBinding").values()
    assert binding["roleRef"]["name"] == "system:auth-delegator"
    setup = next(c for c in by_kind(docs, "Deployment")["ab-openbao"]["spec"]["template"]["spec"]
                 ["containers"] if c["name"] == "setup")  # fmt: skip
    script = setup["args"][0]
    roles = {line.split()[1]: line.split()[2] for line in script.splitlines()
             if line.strip().startswith("role ") and len(line.split()) == 3}  # fmt: skip
    assert roles == {
        "gateway": "connections-gateway,webhooks-gateway,payload-codec",
        "worker": "connections-worker,webhooks-worker,payload-codec",
        "model-proxy": "model-providers-read",
    }


SANDBOXES = ("sandbox.launcher.enabled=true",
             "sandbox.launcher.packagePublicKey=-----BEGIN PUBLIC KEY-----")  # fmt: skip


def env_refs(deployment):
    return {e["name"]: e.get("value", e.get("valueFrom"))
            for e in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}  # fmt: skip


def test_sandboxes_are_off_by_default_and_need_the_package_key():
    tools()
    names = {(d["kind"], d["metadata"]["name"]) for d in render("multi-tenant")}
    assert ("Deployment", "ab-launcher") not in names
    answer = subprocess.run(  # noqa: S603
        ["helm", "template", "ab", str(CHART), "-f", str(CHART / "ci" / "external.yaml"),  # noqa: S607
         "--set", "sandbox.launcher.enabled=true"], capture_output=True, text=True,
    )  # fmt: skip
    assert answer.returncode != 0 and "packagePublicKey is required" in answer.stderr


def test_sandboxes_run_in_their_own_locked_namespace():
    tools()
    docs = render("multi-tenant", sets=SANDBOXES)
    [ns] = [d for d in docs if d["kind"] == "Namespace"]
    assert ns["metadata"]["name"] == "agent-sandboxes"
    assert ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    deny = by_kind(docs, "NetworkPolicy")["default-deny"]
    assert deny["metadata"]["namespace"] == "agent-sandboxes"
    assert deny["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}


def test_the_launcher_may_touch_only_the_sandboxes_namespace():
    tools()
    docs = render("multi-tenant", sets=SANDBOXES)
    roles = by_kind(docs, "Role")
    assert roles["ab-launcher"]["metadata"]["namespace"] == "agent-sandboxes"
    rules = {(r["apiGroups"][0], r["resources"][0]): set(r["verbs"])
             for r in roles["ab-launcher"]["rules"]}  # fmt: skip
    assert rules == {
        ("agents.x-k8s.io", "sandboxes"): {"get", "list", "create", "delete"},
        ("", "pods"): {"get", "list", "create", "delete"},
        ("", "pods/log"): {"get"},
        ("networking.k8s.io", "networkpolicies"): {"get", "list", "create", "delete"},
    }  # no secrets, no exec, no updates
    assert roles["ab-sandbox-gateway"]["rules"] == [
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}
    ]
    [cluster] = by_kind(docs, "ClusterRole").values()
    assert cluster["rules"] == [
        {"apiGroups": ["node.k8s.io"], "resources": ["runtimeclasses"], "verbs": ["get"]}
    ]


def test_the_launcher_runs_gvisor_and_self_tests_in_multi_tenant_mode():
    tools()
    deployments = by_kind(render("multi-tenant", sets=SANDBOXES), "Deployment")
    env = env_refs(deployments["ab-launcher"])
    assert env["SANDBOX_BACKEND"] == "kubernetes"
    assert env["SANDBOX_RUNTIME_CLASS"] == "gvisor"
    assert env["SANDBOX_SELF_TEST"] == "1" and env["SANDBOX_MULTI_TENANT"] == "1"
    assert env["SANDBOX_INSECURE_REGISTRIES"] == ""  # never by default
    assert env["SANDBOX_GATEWAY_SELECTOR"] == (
        "app.kubernetes.io/instance=ab,app.kubernetes.io/component=sandbox-gateway"
    )
    gateway = deployments["ab-sandbox-gateway"]
    labels = gateway["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/instance"] == "ab"  # the selector the policies use
    assert labels["app.kubernetes.io/component"] == "sandbox-gateway"
    assert env_refs(gateway)["GATEWAY_RESOLVE"] == "kubernetes"
    no_test = render("multi-tenant", sets=(*SANDBOXES, "sandbox.launcher.selfTest=false"))
    off = env_refs(by_kind(no_test, "Deployment")["ab-launcher"])
    assert off["SANDBOX_SELF_TEST"] == "1"  # multi-tenant: not optional


def test_workers_call_the_launcher_when_sandboxes_are_on():
    tools()
    env = env_refs(by_kind(render("multi-tenant", sets=SANDBOXES), "Deployment")["ab-worker-runs"])
    assert env["SANDBOX_LAUNCHER_URL"] == "http://ab-launcher:8485"
    assert env["LAUNCHER_TOKEN"] == {"secretKeyRef": {"name": "ab-launcher", "key": "token"}}
    assert "PIECE_RUNTIME_URL" not in env
