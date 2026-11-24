"""Agent packages (ADR 0010 §1-2, #112, acceptance #36).

The layer and manifest tests need nothing. The registry tests need an OCI registry
(AGENT_BUILDER_REGISTRY, e.g. 127.0.0.1:5050 from deploy/compose) and the built
pieces. The signing tests also need OpenBao (AGENT_BUILDER_OPENBAO_ADDR and _TOKEN)
and cosign (`uv run agent-package tools fetch`).
"""

import copy
import io
import json
import os
import tarfile
import urllib.request
import uuid
from pathlib import Path

import pytest
import yaml

from agent_packaging import (
    Cosign,
    ImageRef,
    OpenBaoKey,
    PackagingError,
    Registry,
    RegistryError,
    SignatureError,
    build,
    oci,
    open_package,
    push,
    tools,
)
from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[3]
REGISTRY = os.environ.get("AGENT_BUILDER_REGISTRY")
OPENBAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR")
OPENBAO_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN")
REQUIRED = os.environ.get("AGENT_BUILDER_REQUIRE_PIECES") == "1"
CATALOG = load_catalog(ROOT / "connectors" / "catalog")
LOCK = ROOT / "connectors" / "pieces.lock"
DIST = ROOT / "runtime" / "piece-runtime" / "pieces"
SPEC = yaml.safe_load((ROOT / "examples" / "issue-escalation.yaml").read_text())
needs_registry = pytest.mark.skipif(not REGISTRY, reason="set AGENT_BUILDER_REGISTRY")


# --- the layer and the image, without a registry -----------------------------------------


def test_the_same_files_always_make_the_same_layer():
    files = {"agent/b.json": b"2", "agent/a/c.txt": b"3", "agent/spec.json": b"1"}
    reordered = dict(reversed(list(files.items())))
    assert oci.layer(files).data == oci.layer(reordered).data
    with tarfile.open(fileobj=io.BytesIO(oci.layer(files).data)) as tar:
        members = tar.getmembers()
    assert [m.name for m in members] == [
        "agent",
        "agent/a",
        "agent/a/c.txt",
        "agent/b.json",
        "agent/spec.json",
    ]
    for m in members:
        assert (m.mtime, m.uid, m.gid, m.uname, m.gname) == (0, 0, 0, "", "")
        assert m.mode == (0o555 if m.isdir() else 0o444)


@pytest.mark.parametrize("path", ["/etc/passwd", "agent/../etc/passwd", ""])
def test_unsafe_layer_paths_are_refused(path):
    with pytest.raises(ValueError):
        oci.layer({path: b"x"})


def test_the_config_gains_one_layer_and_the_agent_settings():
    base = {
        "architecture": "amd64",
        "os": "linux",
        "config": {"Env": ["PATH=/usr/bin", "PIECES_DIR=/app/pieces"], "Labels": {"a": "1"}},
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "0" * 64]},
        "history": [{"created_by": "base"}],
    }
    added = oci.layer({"agent/spec.json": b"{}"})
    config = json.loads(
        oci.extend_config(
            base, added, env={"PIECES_DIR": "/agent/pieces"}, labels={"b": "2"}, comment="x"
        ).data
    )
    assert config["config"]["Env"] == ["PATH=/usr/bin", "PIECES_DIR=/agent/pieces"]
    assert config["config"]["Labels"] == {"a": "1", "b": "2"}
    assert config["rootfs"]["diff_ids"] == ["sha256:" + "0" * 64, added.digest]
    assert base["config"]["Env"] == ["PATH=/usr/bin", "PIECES_DIR=/app/pieces"]  # untouched


def test_image_references_parse():
    ref = ImageRef.parse("127.0.0.1:5050/agents/issue-escalation:1.0.0@sha256:" + "a" * 64)
    assert (ref.host, ref.repository, ref.tag) == (
        "127.0.0.1:5050",
        "agents/issue-escalation",
        "1.0.0",
    )
    assert ref.reference == "sha256:" + "a" * 64
    for bad in ["issue-escalation", "UPPER/x", "host/repo@sha256:short"]:
        with pytest.raises(ValueError):
            ImageRef.parse(bad)


# --- against a registry -------------------------------------------------------------------


def pieces_built():
    lock = json.loads(LOCK.read_text())["pieces"]
    if not all((DIST / lock[p]["bundle"]).exists() for p in ("github", "slack")):
        if REQUIRED:
            pytest.fail("build the pieces first (scripts/build_pieces.py)")
        pytest.skip("build the pieces first (scripts/build_pieces.py)")


@pytest.fixture
def registry():
    return Registry(REGISTRY)


@pytest.fixture
def scope():
    """A repository prefix of this test's own."""
    return f"test-{uuid.uuid4().hex[:10]}"


def push_base(registry, scope, *, arches=("amd64",)):
    """A tiny base image (or an index of several), standing in for the sandbox runtime."""
    repo = f"{scope}/base"
    manifests = []
    for arch in arches:
        base_layer = oci.layer({f"app/{arch}.txt": arch.encode()})
        config = oci.Blob(
            oci.OCI_CONFIG,
            oci.canonical(
                {
                    "architecture": arch,
                    "os": "linux",
                    "config": {"Env": ["PATH=/usr/bin"], "Cmd": ["node", "src/server.js"]},
                    "rootfs": {"type": "layers", "diff_ids": [base_layer.digest]},
                }
            ),
        )
        manifest = oci.Blob(
            oci.OCI_MANIFEST,
            oci.canonical(
                {
                    "schemaVersion": 2,
                    "mediaType": oci.OCI_MANIFEST,
                    "config": config.descriptor(),
                    "layers": [base_layer.descriptor()],
                }
            ),
        )
        for blob in (base_layer, config):
            registry.put_blob(repo, blob)
        registry.put_manifest(repo, manifest.digest, manifest)
        manifests.append(manifest.descriptor(platform={"os": "linux", "architecture": arch}))
    if len(manifests) == 1:
        return ImageRef(registry.host, repo, None, manifests[0]["digest"])
    index = oci.Blob(
        oci.OCI_INDEX,
        oci.canonical({"schemaVersion": 2, "mediaType": oci.OCI_INDEX, "manifests": manifests}),
    )
    registry.put_manifest(repo, index.digest, index)
    return ImageRef(registry.host, repo, None, index.digest)


def package(registry, scope, base, spec=None, name="issue-escalation", **kw):
    return build(
        spec or SPEC,
        catalog=CATALOG,
        pieces_lock=LOCK,
        pieces_dir=DIST,
        pieces_meta=ROOT / "connectors" / "pieces",
        base=base,
        target=ImageRef(registry.host, f"{scope}/{name}"),
        registry=registry,
        **kw,
    )


@needs_registry
def test_a_package_holds_exactly_what_the_agent_uses(registry, scope):
    pieces_built()
    built = package(registry, scope, push_base(registry, scope))
    lock = json.loads(LOCK.read_text())["pieces"]
    assert sorted(built.files) == sorted(
        [
            "agent/catalog/github/1.0.0.json",
            "agent/catalog/slack/1.0.0.json",
            "agent/package.json",
            f"agent/pieces/{lock['github']['bundle']}",
            f"agent/pieces/{lock['slack']['bundle']}",
            "agent/pieces.lock",
            "agent/sbom.cdx.json",
            "agent/spec.json",
        ]
    )  # not gmail's or resend's bundles
    assert set(json.loads(built.files["agent/pieces.lock"])["pieces"]) == {"github", "slack"}
    names = {c["name"] for c in built.sbom["components"]}
    assert {"@activepieces/piece-github", "@activepieces/piece-slack", "axios"} <= names
    config = json.loads(built.config.data)["config"]
    assert "PIECES_LOCK=/agent/pieces.lock" in config["Env"]


@needs_registry
def test_packages_are_reproducible(registry, scope):
    pieces_built()
    base = push_base(registry, scope)
    first, second = package(registry, scope, base), package(registry, scope, base)
    assert first.digest == second.digest and first.layer.data == second.layer.data
    reordered = dict(reversed(list(SPEC.items())))  # key order in the source doesn't matter
    assert package(registry, scope, base, reordered).digest == first.digest
    changed = copy.deepcopy(SPEC)
    changed["metadata"]["description"] = "Changed."
    assert package(registry, scope, base, changed).digest != first.digest


@needs_registry
def test_a_pushed_package_opens_and_checks_out(registry, scope):
    pieces_built()
    built = package(registry, scope, push_base(registry, scope))
    ref = push(built, registry)
    assert ref.digest == built.digest
    _, _, tagged = registry.get_manifest(built.target)
    assert tagged == built.digest  # the version tag points at it
    opened = open_package(registry, ref)
    assert (opened.agent_id, opened.version) == ("issue-escalation", "1.0.0")
    assert opened.spec == json.loads(oci.canonical(SPEC))
    assert push(built, registry) == ref  # pushing the same package again is fine


@needs_registry
def test_a_published_version_never_changes(registry, scope):
    pieces_built()
    base = push_base(registry, scope)
    push(package(registry, scope, base), registry)
    changed = copy.deepcopy(SPEC)
    changed["metadata"]["description"] = "Changed, same version."
    with pytest.raises(PackagingError, match="already published"):
        push(package(registry, scope, base, changed), registry)


@needs_registry
def test_what_cant_be_packaged(registry, scope):
    pieces_built()
    base = push_base(registry, scope)
    tag_only = ImageRef(base.host, base.repository, "latest")
    with pytest.raises(PackagingError, match="pinned by digest"):
        package(registry, scope, tag_only)
    warned = copy.deepcopy(SPEC)  # a retried write without idempotency: a warning
    next(n for n in warned["workflow"]["nodes"] if n["id"] == "post")["retry_policy"] = "throttled"
    with pytest.raises(PackagingError, match="retried_write_not_idempotent"):
        package(registry, scope, base, warned)
    broken = copy.deepcopy(SPEC)
    broken["connectors"]["slack"]["version"] = "9.9.9"
    with pytest.raises(PackagingError, match="unknown_catalog_version"):
        package(registry, scope, base, broken)


@needs_registry
def test_the_base_is_chosen_for_the_platform(registry, scope):
    pieces_built()
    index = push_base(registry, scope, arches=("amd64", "arm64"))
    amd, arm = (package(registry, scope, index, platform=p) for p in ("linux/amd64", "linux/arm64"))
    assert amd.base.digest != arm.base.digest and amd.digest != arm.digest
    with pytest.raises(PackagingError, match="no linux/s390x image"):
        package(registry, scope, index, platform="linux/s390x")


@needs_registry
def test_a_tampered_package_doesnt_open(registry, scope):
    """The index catches a changed file; the manifest's spec digest catches a spec swapped
    together with its index entry."""
    pieces_built()
    built = package(registry, scope, push_base(registry, scope))
    repo = built.target.repository

    def republish(files):
        layer = oci.layer(files)
        config = oci.extend_config(
            json.loads(built.config.data), layer, env={}, labels={}, comment="tampered"
        )
        manifest = json.loads(built.manifest.data)
        manifest["layers"][-1] = layer.descriptor()
        manifest["config"] = config.descriptor()
        blob = oci.Blob(oci.OCI_MANIFEST, oci.canonical(manifest))
        for b in (layer, config):
            registry.put_blob(repo, b)
        for d in built.base_layers:
            registry.mount_blob(repo, d["digest"], built.base.repository)
        registry.put_manifest(repo, blob.digest, blob)
        return built.target.at(blob.digest)

    swapped = dict(built.files)
    swapped["agent/spec.json"] = oci.canonical({**SPEC, "id": "something-else"})
    with pytest.raises(PackagingError, match="doesn't match its index"):
        open_package(registry, republish(swapped))
    index = json.loads(built.files["agent/package.json"])
    index["files"]["agent/spec.json"] = oci.sha256(swapped["agent/spec.json"])
    index["spec_digest"] = index["files"]["agent/spec.json"]
    swapped["agent/package.json"] = oci.canonical(index)
    with pytest.raises(PackagingError, match="spec digest"):
        open_package(registry, republish(swapped))
    extra = {**built.files, "agent/extra.js": b"evil()"}
    with pytest.raises(PackagingError, match="doesn't match its index"):
        open_package(registry, republish(extra))


# --- signing ------------------------------------------------------------------------------


def bao(method, path, body=None):
    request = urllib.request.Request(
        f"{OPENBAO}/v1/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"X-Vault-Token": OPENBAO_TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


@pytest.fixture
def signing(scope):
    """A transit key of this test's own, and a token that may only sign with it, under
    the same policy as deploy/openbao/agent-packages-signer.hcl."""
    if not (REGISTRY and OPENBAO and OPENBAO_TOKEN):
        pytest.skip("set AGENT_BUILDER_REGISTRY and AGENT_BUILDER_OPENBAO_ADDR / _TOKEN")
    try:
        binary = tools.cosign()
    except tools.ToolError as exc:
        pytest.skip(str(exc))
    mounts = bao("GET", "sys/mounts")
    if "transit/" not in mounts.get("data", mounts):
        bao("POST", "sys/mounts/transit", {"type": "transit"})
    name = f"agent-packages-{scope}"
    bao("POST", f"transit/keys/{name}", {"type": "ecdsa-p256", "exportable": False})
    policy = (ROOT / "deploy" / "openbao" / "agent-packages-signer.hcl").read_text()
    bao("PUT", f"sys/policies/acl/{name}", {"policy": policy.replace("agent-packages", name)})
    token = bao(
        "POST", "auth/token/create", {"policies": [name], "no_default_policy": True, "ttl": "10m"}
    )
    key = OpenBaoKey(name, OPENBAO, token["auth"]["client_token"])
    cosign = Cosign(binary)
    return cosign, key, cosign.public_key(key)


@needs_registry
def test_a_signed_package_verifies_and_nothing_else_does(registry, scope, signing):
    """Acceptance #36: a package runs only if its exact digest is signed by our key."""
    pieces_built()
    cosign, key, public = signing
    base = push_base(registry, scope)
    built = package(registry, scope, base)
    ref = push(built, registry)
    cosign.sign(ref, key)
    cosign.attest_sbom(ref, key, built.sbom)
    cosign.verify(ref, public)
    cosign.verify_sbom(ref, public)

    # Another version, pushed but never signed.
    other = copy.deepcopy(SPEC)
    other["version"] = "1.0.1"
    unsigned = push(package(registry, scope, base, other), registry)
    with pytest.raises(SignatureError):
        cosign.verify(unsigned, public)
    # Signed, but by a different key.
    stranger = OpenBaoKey(key.name + "-other", key.address, OPENBAO_TOKEN)
    bao("POST", f"transit/keys/{stranger.name}", {"type": "ecdsa-p256"})
    with pytest.raises(SignatureError):
        cosign.verify(ref, cosign.public_key(stranger))
    # Never by tag.
    with pytest.raises(SignatureError, match="by digest"):
        cosign.verify(built.target, public)


def test_the_signer_can_use_only_its_key(signing):
    cosign, key, _ = signing
    with pytest.raises(SignatureError, match="permission denied"):
        cosign.public_key(OpenBaoKey("payload-codec", key.address, key.token))


NOTES = yaml.safe_load((ROOT / "examples" / "notes-search.yaml").read_text())


@needs_registry
def test_a_package_pins_its_stdio_mcp_servers(registry, scope):
    """A stdio MCP server runs in the run's sandbox from the image the package pins (#115)."""
    base = push_base(registry, scope)
    server = ImageRef.parse(f"{registry.host}/{scope}/mcp-notes@sha256:" + "c" * 64)
    built = package(registry, scope, base, NOTES, name="notes-search", mcp_images={"notes": server})
    index = json.loads(built.files["agent/package.json"])
    assert index["mcp_servers"] == {"notes": str(server)}
    opened = open_package(registry, push(built, registry))
    assert opened.mcp_servers == {"notes": str(server)}
    # Without it, the notes server is an HTTP one the deployment reaches: nothing pinned.
    plain = package(registry, scope, base, NOTES, name="notes-plain")
    assert "mcp_servers" not in json.loads(plain.files["agent/package.json"])
    tag = ImageRef(server.host, server.repository, "1.0.0")
    with pytest.raises(PackagingError, match="by digest"):
        package(registry, scope, base, NOTES, name="notes-tag", mcp_images={"notes": tag})
    with pytest.raises(PackagingError, match="doesn't use"):
        package(registry, scope, base, NOTES, name="notes-x", mcp_images={"other": server})


@needs_registry
def test_no_secret_in_the_environment_reaches_a_package_image(registry, scope, monkeypatch):
    """Acceptance #23: building reads no secrets, so none can land in an image. Every
    secret a deployment's environment holds is a canary here, and every byte of the
    package (its layer, config, manifest, files and SBOM) is searched for them."""
    pieces_built()
    canaries = {
        name: f"canary-{name.lower()}-{uuid.uuid4().hex}"
        for name in (
            "OPENBAO_TOKEN",
            "BAO_TOKEN",
            "MODEL_PROXY_TOKEN",
            "PIECE_RUNTIME_TOKEN",
            "LAUNCHER_TOKEN",
            "AGENT_BUILDER_REGISTRY_PASSWORD",
            "S3_SECRET_KEY",
            "OPENBAO_WEBHOOKS_TOKEN",
        )
    }
    for name, value in canaries.items():
        monkeypatch.setenv(name, value)
    built = package(registry, scope, push_base(registry, scope))
    everything = b"".join(
        [
            built.layer.data,
            built.config.data,
            built.manifest.data,
            *built.files.values(),
            json.dumps(built.sbom).encode(),
        ]
    )
    found = [name for name, value in canaries.items() if value.encode() in everything]
    assert found == []


def test_cosign_uses_plain_http_only_for_loopback_and_named_registries(monkeypatch):
    """An in-cluster registry without TLS (#232) is named; nothing else is reached over HTTP."""
    import subprocess

    from agent_packaging import Cosign, ImageRef

    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    digest = "@sha256:" + "a" * 64
    cosign = Cosign("cosign", insecure_registries=("10.0.0.9:30500",))
    for host in ("127.0.0.1:5050", "10.0.0.9:30500", "registry.example", "10.0.0.10:30500"):
        cosign._run(
            ["verify", f"{host}/acme/agent{digest}"],
            None,
            ref=ImageRef.parse(f"{host}/acme/agent{digest}"),
        )
    plain = ["--allow-http-registry" in argv for argv in seen]
    assert plain == [True, True, False, False]


class MemoryRegistry:
    """A registry in memory, under its own name: nothing shared with another."""

    def __init__(self, host):
        self.host, self.blobs, self.manifests, self.reads = host, {}, {}, []

    def has_blob(self, repository, digest):
        return (repository, digest) in self.blobs

    def get_blob(self, repository, digest):
        self.reads.append((repository, digest))
        try:
            return self.blobs[(repository, digest)]
        except KeyError:
            raise RegistryError(f"{self.host}: no blob {digest} in {repository}") from None

    def put_blob(self, repository, blob):
        self.blobs[(repository, blob.digest)] = blob.data

    def mount_blob(self, repository, digest, source):
        if (source, digest) not in self.blobs:
            return False
        self.blobs[(repository, digest)] = self.blobs[(source, digest)]
        return True

    def get_manifest(self, ref):
        try:
            data, media_type = self.manifests[(ref.repository, ref.reference)]
        except KeyError:
            raise RegistryError(f"{self.host}: GET {ref}: 404 not found") from None
        return data, media_type, oci.sha256(data)

    def put_manifest(self, repository, reference, blob):
        self.manifests[(repository, reference)] = (blob.data, blob.media_type)
        return blob.digest


def test_the_base_can_live_in_another_registry():
    """A published base (ghcr.io, say) and the deployment's own registry (#235)."""
    pieces_built()
    published, ours = MemoryRegistry("ghcr.example"), MemoryRegistry("registry.example")
    base = push_base(published, "runtime")
    built = package(ours, "agents/acme", base, name="issue-escalation", base_registry=published)
    ref = push(built, ours)
    for layer in json.loads(built.manifest.data)["layers"]:
        assert ours.has_blob("agents/acme/issue-escalation", layer["digest"])  # copied over
    assert published.reads  # read from where the base lives
    assert open_package(ours, ref).agent_id == "issue-escalation"
    with pytest.raises(PackagingError, match=r"base_registry is registry\.example"):
        package(ours, "agents/acme", base, name="wrong", base_registry=ours)
    import dataclasses

    other = package(ours, "agents/acme", base, name="other", base_registry=published)
    empty = dataclasses.replace(other, base_registry=MemoryRegistry("ghcr.example"))
    with pytest.raises(RegistryError, match="no blob"):  # read from the base's registry only
        push(empty, ours)


@needs_registry
def test_the_public_key_can_come_from_openbao(registry, scope, signing, tmp_path):
    """openbao://<key> (#235): under the verify policy, which can read the key but not
    sign with it; and the key it reads verifies what that key signed."""
    from agent_packaging import load_public_key

    pieces_built()
    cosign, key, public = signing
    policy = (ROOT / "deploy" / "openbao" / "agent-packages-verify.hcl").read_text()
    verify = f"{key.name}-verify"
    bao("PUT", f"sys/policies/acl/{verify}", {"policy": policy.replace("agent-packages", key.name)})
    grant = {"policies": [verify], "no_default_policy": True, "ttl": "5m"}
    reader = bao("POST", "auth/token/create", grant)
    token = reader["auth"]["client_token"]
    loaded = load_public_key(f"openbao://{key.name}", address=OPENBAO, token=token)
    ref = push(package(registry, scope, push_base(registry, scope)), registry)
    cosign.sign(ref, key)
    cosign.verify(ref, loaded)
    with pytest.raises(SignatureError):  # it can read, not sign
        cosign.sign(ref, OpenBaoKey(key.name, OPENBAO, token))
    with pytest.raises(SignatureError, match="can't read the public key"):
        load_public_key("openbao://agent-packages-nope", address=OPENBAO, token=token)
    with pytest.raises(SignatureError, match="needs a key name"):
        load_public_key("openbao://", address=OPENBAO, token=token)
    (tmp_path / "package.pub").write_text(public)
    assert load_public_key(str(tmp_path / "package.pub")) == public == load_public_key(public)
    # A rotated key: its latest version, which signs from then on.
    bao("POST", f"transit/keys/{key.name}/rotate", {})
    rotated = load_public_key(f"openbao://{key.name}", address=OPENBAO, token=token)
    assert rotated != loaded
    after = push(package(registry, scope, push_base(registry, scope), name="rotated"), registry)
    cosign.sign(after, key)
    cosign.verify(after, rotated)
    # A key that can't sign has no public half to read.
    symmetric = f"{key.name}-aes"
    bao("POST", f"transit/keys/{symmetric}", {"type": "aes256-gcm96"})
    with pytest.raises(SignatureError, match="has no public key"):
        load_public_key(f"openbao://{symmetric}", address=OPENBAO, token=OPENBAO_TOKEN)
