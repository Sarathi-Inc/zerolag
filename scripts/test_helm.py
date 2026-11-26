"""The Helm chart (ADR 0017, #222): every profile renders, and validates against the
Kubernetes schemas; the chart's copies of the OpenBao policies and the Keycloak realm
match the originals. Skipped without helm and kubeconform, unless AGENT_BUILDER_REQUIRE_HELM."""

import base64
import filecmp
import json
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
                                "ab-tika", "ab-clamav", "ab-triggers", "ab-renderer"}  # fmt: skip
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
    docs = render("multi-tenant", sets=("oauthClients.existingSecret=oauth",))
    assert any("-oauth-clients-" in d["metadata"]["name"] for d in docs)  # checked too
    for d in docs:
        if d["kind"] not in ("Deployment", "Job"):
            continue
        spec = d["spec"]["template"]["spec"]
        for c in spec["containers"] + spec.get("initContainers", []):
            keys = [e["valueFrom"]["secretKeyRef"]["key"] for e in c.get("env", [])
                    if "valueFrom" in e]  # fmt: skip
            if d["kind"] == "Job" and "-migrate-" in d["metadata"]["name"]:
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
    themes, chart_themes = ROOT / "deploy" / "keycloak-themes", CHART / "files" / "keycloak-themes"
    originals = sorted(p.relative_to(themes) for p in themes.rglob("*") if p.is_file())
    assert originals == sorted(p.relative_to(chart_themes) for p in chart_themes.rglob("*")
                               if p.is_file())  # fmt: skip
    for rel in originals:
        assert filecmp.cmp(themes / rel, chart_themes / rel, shallow=False), rel


def test_evaluation_keycloak_signs_in_with_the_studio_theme():
    """The evaluation Keycloak serves the login theme's every file, fonts included, unchanged."""
    tools()
    docs = render("single-tenant", "evaluation", external=False)
    theme = by_kind(docs, "ConfigMap")["ab-keycloak-theme"]
    keycloak = by_kind(docs, "Deployment")["ab-keycloak"]["spec"]["template"]["spec"]
    [volume] = [v for v in keycloak["volumes"] if v["name"] == "theme"]
    [mount] = [m for m in keycloak["containers"][0]["volumeMounts"] if m["name"] == "theme"]
    assert mount == {"name": "theme", "mountPath": "/opt/keycloak/themes/studio", "readOnly": True}
    assert volume["configMap"]["name"] == "ab-keycloak-theme"
    source = ROOT / "deploy" / "keycloak-themes" / "studio"
    paths = {item["path"]: item["key"] for item in volume["configMap"]["items"]}
    assert sorted(paths) == sorted(str(p.relative_to(source)) for p in source.rglob("*")
                                   if p.is_file())  # fmt: skip
    for path, key in paths.items():
        original = (source / path).read_bytes()
        if path.endswith(".woff2"):
            assert base64.b64decode(theme["binaryData"][key]) == original, path
        else:
            assert theme["data"][key] == original.decode(), path
    realm_map = by_kind(docs, "ConfigMap")["ab-keycloak-realm"]
    realm = json.loads(realm_map["data"]["agent-builder-realm.json"])
    assert realm["loginTheme"] == "studio"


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
                      "ab-worker-ingestion": ["knowledge-ingestion"],
                      "ab-triggers": ["triggers"]}  # fmt: skip
    for name, so in scaled.items():
        assert so["spec"]["scaleTargetRef"]["name"] == name
        assert "replicas" not in deployments[name]["spec"]  # KEDA owns the count
        for t in so["spec"]["triggers"]:
            assert t["type"] == "temporal"
            assert t["metadata"]["endpoint"] == "temporal-frontend.temporal:7233"
            assert t["metadata"]["namespace"] == "agent-builder"
            assert t["metadata"]["queueTypes"] == "workflow,activity"
    mins = {name: so["spec"]["minReplicaCount"] for name, so in scaled.items()}
    assert mins == {"ab-worker-runs": 1, "ab-worker-system": 1, "ab-worker-ingestion": 0,
                    "ab-triggers": 0}  # fmt: skip
    # The queue KEDA watches is the one the gateway starts runs on, and workers poll.
    for name in ("ab-gateway", "ab-worker-runs"):
        assert env_of(deployments[name])["AGENT_TASK_QUEUE"] == "agents-standard"
    ha = {n: so["spec"]["minReplicaCount"] for n, so in
          by_kind(render("multi-tenant", "ha"), "ScaledObject").items()}  # fmt: skip
    assert ha == {"ab-worker-runs": 2, "ab-worker-system": 2, "ab-worker-ingestion": 1,
                  "ab-triggers": 2}  # fmt: skip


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
        "ab-triggers": "agent-builder-triggers",  # ADR 0018: payload-codec only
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
    for name in ("ab-ui", "ab-tika", "ab-clamav", "ab-renderer"):  # they never talk to OpenBao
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
        "triggers": "payload-codec",  # ADR 0018: nothing else without sandboxes
    }


BASE = "registry.example/agent-builder/sandbox-runtime@sha256:" + "a" * 64
SANDBOXES = (
    "sandbox.launcher.enabled=true",
    "sandbox.launcher.packagePublicKey=-----BEGIN PUBLIC KEY-----",
    "packages.registry=registry.example",
    f"packages.base={BASE}",
)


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


def test_sandboxes_need_a_registry_and_a_pinned_base():
    tools()
    for sets, needs in (
        (SANDBOXES[:2], "packages.registry is required"),
        (SANDBOXES[:3], "packages.base is required"),
    ):
        args = ["helm", "template", "ab", str(CHART), "-f", str(CHART / "ci" / "external.yaml")]
        for item in sets:
            flag = "--set-string" if "PublicKey" in item else "--set"
            args += [flag, item]
        answer = subprocess.run(args, capture_output=True, text=True)  # noqa: S603
        assert answer.returncode != 0 and needs in answer.stderr, answer.stderr


def test_the_gateway_builds_and_verifies_packages():
    tools()
    docs = render("multi-tenant", sets=(*SANDBOXES, "packages.existingSecret=registry"))
    deployments = by_kind(docs, "Deployment")
    env = env_refs(deployments["ab-gateway"])
    assert env["PACKAGE_REGISTRY"] == "registry.example"
    assert env["PACKAGE_BASE"] == BASE and env["PACKAGE_SIGNING_KEY"] == "agent-packages"
    assert env["PACKAGE_INSECURE_REGISTRIES"] == ""  # TLS unless said otherwise
    assert env["PACKAGE_PUBLIC_KEY"] == "/etc/agent-builder/package.pub"
    assert env["AGENT_BUILDER_REGISTRY_USER"] == {
        "secretKeyRef": {"name": "registry", "key": "username"}
    }
    mounts = deployments["ab-gateway"]["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]
    assert {"name": "package-key", "mountPath": "/etc/agent-builder/package.pub",
            "subPath": "package.pub", "readOnly": True} in mounts  # fmt: skip
    launcher = env_refs(deployments["ab-launcher"])
    assert launcher["SANDBOX_INSECURE_REGISTRIES"] == ""
    assert "AGENT_BUILDER_REGISTRY_PASSWORD" in launcher
    off = env_refs(by_kind(render("multi-tenant"), "Deployment")["ab-gateway"])
    assert "PACKAGE_REGISTRY" not in off and "PACKAGE_PUBLIC_KEY" not in off


def test_the_public_key_can_come_from_openbao():
    tools()
    sets = (SANDBOXES[0], "sandbox.launcher.packagePublicKey=openbao", *SANDBOXES[2:])
    docs = render("multi-tenant", sets=sets)
    assert "ab-package-key" not in by_kind(docs, "ConfigMap")
    deployments = by_kind(docs, "Deployment")
    launcher = env_refs(deployments["ab-launcher"])
    assert launcher["SANDBOX_PUBLIC_KEY"] == "openbao://agent-packages"
    assert launcher["OPENBAO_K8S_ROLE"] == "agent-builder-launcher"  # its own, read-only
    assert env_refs(deployments["ab-gateway"])["PACKAGE_PUBLIC_KEY"] == "openbao://agent-packages"
    volumes = deployments["ab-launcher"]["spec"]["template"]["spec"]["volumes"]
    assert [v["name"] for v in volumes] == ["tmp", "openbao-token"]


def test_evaluation_brings_a_registry_for_packages():
    tools()
    sets = (SANDBOXES[0], "sandbox.launcher.packagePublicKey=openbao", f"packages.base={BASE}")
    docs = render("single-tenant", "evaluation", external=False, sets=sets)
    name = "ab-registry.default.svc.cluster.local:5000"
    deployments = by_kind(docs, "Deployment")
    gateway, launcher = env_refs(deployments["ab-gateway"]), env_refs(deployments["ab-launcher"])
    assert gateway["PACKAGE_REGISTRY"] == name and gateway["PACKAGE_INSECURE_REGISTRIES"] == name
    assert launcher["SANDBOX_INSECURE_REGISTRIES"] == name
    registry = deployments["ab-registry"]["spec"]["template"]["spec"]
    assert registry["securityContext"]["runAsUser"] == 1000  # not zot's default root
    [service] = [
        d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "ab-registry"
    ]
    assert (
        service["spec"]["type"] == "NodePort" and service["spec"]["ports"][0]["nodePort"] == 30500
    )
    setup = next(c for c in deployments["ab-openbao"]["spec"]["template"]["spec"]["containers"]
                 if c["name"] != "openbao")["args"][0]  # fmt: skip
    gateway_role = "connections-gateway,webhooks-gateway,payload-codec,agent-packages-signer"
    assert f"role gateway {gateway_role},agent-packages-verify" in setup
    assert "role launcher agent-packages-verify" in setup
    plain = by_kind(render("single-tenant", "evaluation", external=False), "Deployment")
    assert "ab-registry" not in plain  # only with sandboxes


def test_each_dedicated_pool_runs_only_its_own_queue():
    tools()
    docs = render("multi-tenant", sets=("workerPools.acme.maxReplicas=3",
                                        "workerPools.eu-1.minReplicas=0"))  # fmt: skip
    deployments = by_kind(docs, "Deployment")
    for pool, low in (("acme", 1), ("eu-1", 0)):
        worker = deployments[f"ab-worker-pool-{pool}"]
        env = env_of(worker)
        assert env["AGENT_TASK_QUEUE"] == f"agents-standard.{pool}"  # never the shared one
        assert env["WORKER_QUEUES"] == "runs"
        labels = worker["spec"]["template"]["metadata"]["labels"]
        assert labels["agent-builder.dev/worker-pool"] == pool
        scaled = by_kind(docs, "ScaledObject")[f"ab-worker-pool-{pool}"]
        assert [t["metadata"]["taskQueue"] for t in scaled["spec"]["triggers"]] == [
            f"agents-standard.{pool}"
        ]
        assert scaled["spec"]["minReplicaCount"] == low
    assert by_kind(docs, "ScaledObject")["ab-worker-pool-acme"]["spec"]["maxReplicaCount"] == 3
    shared = env_of(deployments["ab-worker-runs"])
    assert shared["AGENT_TASK_QUEUE"] == "agents-standard"  # the shared workers are unchanged
    triggers = by_kind(docs, "ScaledObject")["ab-worker-runs"]["spec"]["triggers"]
    assert [t["metadata"]["taskQueue"] for t in triggers] == ["agents-standard"]
    assert env_of(deployments["ab-gateway"])["AGENT_TASK_QUEUE"] == "agents-standard"


def test_a_pool_needs_a_dns_label_name():
    tools()
    answer = subprocess.run(  # noqa: S603
        ["helm", "template", "ab", str(CHART), "-f", str(CHART / "ci" / "external.yaml"),  # noqa: S607
         "--set", "workerPools.Acme_EU.maxReplicas=2"], capture_output=True, text=True,
    )  # fmt: skip
    assert answer.returncode != 0 and "isn't a pool name" in answer.stderr


def test_the_triggers_worker_polls_its_queue_and_scales_to_zero():
    tools()
    docs = render("multi-tenant")
    worker = by_kind(docs, "Deployment")["ab-triggers"]
    assert worker["spec"]["template"]["spec"]["containers"][0]["command"] == ["agent-triggers"]
    scaled = by_kind(docs, "ScaledObject")["ab-triggers"]
    assert [t["metadata"]["taskQueue"] for t in scaled["spec"]["triggers"]] == ["triggers"]
    assert scaled["spec"]["minReplicaCount"] == 0
    off = by_kind(render("multi-tenant", sets=("triggers.enabled=false",)), "Deployment")
    assert "ab-triggers" not in off
    evaluation = render("single-tenant", "evaluation", external=False)
    setup = next(c for c in by_kind(evaluation, "Deployment")["ab-openbao"]["spec"]["template"]
                 ["spec"]["containers"] if c["name"] != "openbao")["args"][0]  # fmt: skip
    [line] = [x for x in setup.splitlines() if x.strip().startswith("role triggers")]
    assert line.split() == ["role", "triggers", "payload-codec"]  # no sandboxes: no package rights


def test_the_renderer_reaches_nothing_and_only_workers_reach_it():
    """#246: no egress at all, not even DNS; in, only from the workers, on its port."""
    tools()
    docs = render(*PROFILES["multi-tenant"])
    policy = by_kind(docs, "NetworkPolicy")["ab-renderer"]["spec"]
    assert policy["policyTypes"] == ["Ingress", "Egress"] and policy["egress"] == []
    [rule] = policy["ingress"]
    [peer] = rule["from"]
    assert peer["podSelector"]["matchLabels"]["agent-builder.dev/renders"] == "true"
    assert rule["ports"] == [{"port": 8090, "protocol": "TCP"}]
    deployments = by_kind(docs, "Deployment")
    for name, d in deployments.items():
        labels = d["spec"]["template"]["metadata"]["labels"]
        env = {e["name"] for c in d["spec"]["template"]["spec"]["containers"]
               for e in c.get("env", [])}  # fmt: skip
        is_worker = name.startswith("ab-worker-")
        assert (labels.get("agent-builder.dev/renders") == "true") == is_worker, name
        assert ("RENDERER_URL" in env) == is_worker, name
    renderer = deployments["ab-renderer"]["spec"]["template"]["spec"]
    assert renderer["automountServiceAccountToken"] is False
    [c] = renderer["containers"]
    assert c["securityContext"]["readOnlyRootFilesystem"] is True


def oauth_job(docs):
    [job] = [d for d in by_kind(docs, "Job").values() if "-oauth-clients-" in d["metadata"]["name"]]
    return job


def test_no_oauth_clients_secret_no_job():
    tools()
    docs = render("multi-tenant")
    assert not [d for d in docs if "oauth-clients" in d["metadata"]["name"]]


def test_oauth_clients_are_stored_from_the_secret_on_every_revision():
    """#278: the Secret is mounted as files for this Job alone, never in the environment;
    the Job logs in as its own role, whose policy may only write connections/apps/*."""
    tools()
    docs = render("multi-tenant", sets=("oauthClients.existingSecret=oauth",))
    job = oauth_job(docs)
    assert job["metadata"]["name"] == "ab-oauth-clients-1"  # a new Job per revision
    pod = job["spec"]["template"]["spec"]
    [c] = pod["containers"]
    assert c["command"] == ["agent-connections", "oauth-apps", "--from",
                            "/etc/agent-builder/oauth-clients"]  # fmt: skip
    env = {e["name"]: e.get("value", e.get("valueFrom")) for e in c["env"]}
    assert env["OPENBAO_K8S_ROLE"] == "agent-builder-oauth-clients" and "OPENBAO_TOKEN" not in env
    assert pod["serviceAccountName"] == "ab-oauth-clients"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert c["securityContext"]["readOnlyRootFilesystem"] is True
    [secret] = [v["secret"] for v in pod["volumes"] if v["name"] == "oauth-clients"]
    assert secret == {"secretName": "oauth", "defaultMode": 0o440}
    assert pod["securityContext"]["fsGroup"] == 10001  # the image user's, so it can read them
    mounted = {m["name"]: m for m in c["volumeMounts"]}
    assert mounted["oauth-clients"]["readOnly"] is True and "openbao-token" in mounted
    # Nothing else mounts the Secret.
    for d in docs:
        if d is job or d["kind"] not in ("Deployment", "Job"):
            continue
        volumes = d["spec"]["template"]["spec"].get("volumes", [])
        assert not any(v.get("secret", {}).get("secretName") == "oauth" for v in volumes)
    sa = by_kind(docs, "ServiceAccount")["ab-oauth-clients"]
    assert sa["automountServiceAccountToken"] is False
    policy = (ROOT / "deploy" / "openbao" / "connections-apps-writer.hcl").read_text()
    assert 'path "connections/data/apps/*"' in policy and '"read"' not in policy


def test_oauth_clients_with_a_shared_token():
    tools()
    docs = render("multi-tenant", sets=("oauthClients.existingSecret=oauth", "openbao.auth=token"))
    [c] = oauth_job(docs)["spec"]["template"]["spec"]["containers"]
    env = {e["name"] for e in c["env"]}
    assert "OPENBAO_TOKEN" in env and "OPENBAO_K8S_ROLE" not in env
    assert all(m["name"] != "openbao-token" for m in c["volumeMounts"])


def test_evaluation_openbao_creates_the_oauth_clients_role_when_asked():
    tools()
    for asked in (False, True):
        sets = ("oauthClients.existingSecret=oauth",) if asked else ()
        docs = render("single-tenant", "evaluation", external=False, sets=sets)
        setup = next(c for c in by_kind(docs, "Deployment")["ab-openbao"]["spec"]["template"]
                     ["spec"]["containers"] if c["name"] == "setup")  # fmt: skip
        lines = [ln.split() for ln in setup["args"][0].splitlines()]
        has = ["role", "oauth-clients", "connections-apps-writer"] in lines
        assert has is asked
        if asked:
            [c] = oauth_job(docs)["spec"]["template"]["spec"]["containers"]
            env = {e["name"]: e.get("value") for e in c["env"]}
            assert env["OPENBAO_K8S_ROLE"] == "ab-oauth-clients"
            assert env["OPENBAO_ADDR"] == "http://ab-openbao:8200"
