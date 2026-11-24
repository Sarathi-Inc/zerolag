"""Building and verifying packages, from the gateway's settings (#235)."""

from pathlib import Path
from typing import ClassVar

import pytest

from agent_gateway.service import package_builder, package_verification

BASE = "registry.example/agent-builder/sandbox-runtime@sha256:" + "a" * 64
SIGNING = {"OPENBAO_ADDR": "http://openbao:8200", "OPENBAO_TOKEN": "s.signer"}


def test_nothing_is_built_without_a_registry():
    assert package_builder(catalog=[], env={}) is None
    assert package_verification({}) == (None, None, None)


def test_the_base_is_pinned_and_signing_needs_openbao():
    for base in ("", "registry.example/agent-builder/sandbox-runtime:0.1.0", "not a ref"):
        with pytest.raises(SystemExit, match="PACKAGE_BASE must be the runtime base by digest"):
            package_builder([], {"PACKAGE_REGISTRY": "registry.example", "PACKAGE_BASE": base,
                                 **SIGNING})  # fmt: skip
    with pytest.raises(SystemExit, match="needs OpenBao to sign with"):
        package_builder([], {"PACKAGE_REGISTRY": "registry.example", "PACKAGE_BASE": BASE})


def test_a_builder_from_the_settings():
    builder = package_builder(
        ["catalog"],
        {
            "PACKAGE_REGISTRY": "ab-registry.agent-builder.svc.cluster.local:5000",
            "PACKAGE_BASE": BASE,
            "PACKAGE_PLATFORM": "linux/arm64",
            "PACKAGE_INSECURE_REGISTRIES": "ab-registry.agent-builder.svc.cluster.local:5000, ",
            "AGENT_BUILDER_REGISTRY_USER": "publisher",
            "AGENT_BUILDER_REGISTRY_PASSWORD": "registry-local-only",
            **SIGNING,
        },
    )
    assert builder.registry_host == "ab-registry.agent-builder.svc.cluster.local:5000"
    assert builder.base == BASE and builder.platform == "linux/arm64"
    assert builder.insecure_registries == ("ab-registry.agent-builder.svc.cluster.local:5000",)
    assert (builder.registry_user, builder.registry_password) == (
        "publisher",
        "registry-local-only",
    )
    key = builder.signing_key
    assert key.name == "agent-packages" and key.address == "http://openbao:8200"
    assert key.token() == "s.signer"  # this gateway's own OpenBao login
    assert builder.pieces_dir == Path("/etc/agent-builder/pieces")
    assert builder.pieces_meta == Path("/etc/agent-builder/pieces-meta")
    assert builder.pieces_lock == Path("/etc/agent-builder/pieces.lock")


def test_runs_verify_against_the_same_registry(tmp_path, monkeypatch):
    from agent_packaging import tools

    monkeypatch.setattr(tools, "cosign", lambda **kw: "/usr/local/bin/cosign")
    (tmp_path / "package.pub").write_text("-----BEGIN PUBLIC KEY-----\nkey\n")
    key, registry, cosign = package_verification({
        "PACKAGE_PUBLIC_KEY": str(tmp_path / "package.pub"),
        "PACKAGE_REGISTRY": "ab-registry:5000",
        "PACKAGE_INSECURE_REGISTRIES": "ab-registry:5000",
    })  # fmt: skip
    assert key.startswith("-----BEGIN PUBLIC KEY-----")
    assert registry.base == "http://ab-registry:5000"  # named as insecure: plain HTTP
    assert cosign.insecure_registries == {"ab-registry:5000"}
    _, registry, cosign = package_verification({
        "PACKAGE_PUBLIC_KEY": str(tmp_path / "package.pub"),
        "PACKAGE_REGISTRY": "registry.example",
    })  # fmt: skip
    assert registry.base == "https://registry.example" and not cosign.insecure_registries


def test_the_registry_builds_when_the_deployment_has_one(monkeypatch):
    from agent_gateway.packages import PackageBuilder
    from agent_gateway.service import registry_from_env

    for name in ("GATEWAY_RATES", "GATEWAY_MODELS", "PACKAGE_REGISTRY"):
        monkeypatch.delenv(name, raising=False)
    assert registry_from_env(db=None).builder is None
    monkeypatch.setenv("PACKAGE_REGISTRY", "registry.example")
    monkeypatch.setenv("PACKAGE_BASE", BASE)
    for name, value in SIGNING.items():
        monkeypatch.setenv(name, value)
    assert isinstance(registry_from_env(db=None).builder, PackageBuilder)


def test_the_builder_reaches_its_registries_as_told(monkeypatch):
    import agent_packaging
    from agent_gateway.packages import PackageBuilder

    made, signed = [], []

    class Registry:
        def __init__(self, host, **kw):
            made.append((host, kw.get("insecure"), kw.get("username")))
            self.host = host

    class Cosign:
        def __init__(self, binary, *, insecure_registries=()):
            self.insecure = tuple(insecure_registries)

        def sign(self, ref, key):
            signed.append((str(ref), self.insecure))

        def attest_sbom(self, ref, key, sbom):
            pass

    class Built:
        sbom: ClassVar[dict] = {}

    def build(spec, **kw):
        assert kw["base_registry"] is not None and kw["base_registry"].host == "ghcr.example"
        return Built()

    monkeypatch.setattr(agent_packaging, "Registry", Registry)
    monkeypatch.setattr(agent_packaging, "Cosign", Cosign)
    monkeypatch.setattr(agent_packaging, "build", build)
    monkeypatch.setattr(agent_packaging, "push", lambda package, registry: "ab-registry:5000/x@sha")
    monkeypatch.setattr(agent_packaging.tools, "cosign", lambda **kw: "cosign")
    builder = PackageBuilder(
        catalog=[], registry_host="ab-registry:5000",
        base="ghcr.example/agent-builder/sandbox-runtime@sha256:" + "a" * 64,
        pieces_lock=Path("lock"), pieces_dir=Path("d"), pieces_meta=Path("m"),
        signing_key="key", registry_user="publisher", insecure_registries=("ab-registry:5000",),
    )  # fmt: skip
    assert builder._build("acme", {"id": "support-triage"}) == "ab-registry:5000/x@sha"
    assert made == [("ab-registry:5000", True, "publisher"), ("ghcr.example", False, None)]
    assert signed == [("ab-registry:5000/x@sha", ("ab-registry:5000",))]
