"""Adopted pieces: the lock, the catalog, and a conformance run per piece (ADR 0009 §2-3, #100).

The conformance run needs Node and the built bundles (`scripts/build_pieces.py`).
Without them these tests skip, unless AGENT_BUILDER_REQUIRE_PIECES=1 (CI), where
a missing bundle fails.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from agent_spec import CanonicalError
from agent_spec.catalog import ConnectorKind, load_catalog

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "connectors" / "pieces.lock"
PIECES = ROOT / "connectors" / "pieces"
DIST = ROOT / "runtime" / "piece-runtime" / "pieces"
RUNTIME = ROOT / "runtime" / "piece-runtime" / "src"
CATALOG = load_catalog(ROOT / "connectors" / "catalog")
REQUIRED = os.environ.get("AGENT_BUILDER_REQUIRE_PIECES") == "1"


def lock() -> dict:
    return json.loads(LOCK.read_text())["pieces"]


def piece_entries():
    return [e for e in CATALOG if e.kind is ConnectorKind.PIECE]


def piece_of(entry) -> str:
    for name, item in lock().items():
        if item["package"] == entry.source:
            return name
    raise AssertionError(f"{entry.connector_id}: {entry.source} is not in connectors/pieces.lock")


def node(jobs: list[dict]) -> list[dict]:
    missing = [j["piece"] for j in jobs if not (DIST / lock()[j["piece"]]["bundle"]).exists()]
    if missing or shutil.which("node") is None:
        reason = f"build the pieces first (scripts/build_pieces.py): {missing or 'no node'}"
        if REQUIRED:
            pytest.fail(reason)
        pytest.skip(reason)
    result = subprocess.run(  # noqa: S603 - our own runner script
        ["node", str(RUNTIME / "conformance.js")],  # noqa: S607
        input=json.dumps({"lock": str(LOCK), "dir": str(DIST), "jobs": jobs}),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return json.loads(result.stdout)


# --- the lock and the catalog agree -------------------------------------------------------


def test_every_locked_piece_has_its_build_records():
    for name, entry in lock().items():
        folder = PIECES / name
        assert (folder / "piece.json").exists(), name
        assert (folder / "package-lock.json").exists(), name
        assert (folder / "conformance.json").exists(), f"{name} needs conformance cases"
        sbom = json.loads((folder / "sbom.cdx.json").read_text())
        assert sbom["metadata"]["component"]["hashes"] == [
            {"alg": "SHA-256", "content": entry["sha256"]}
        ]
        assert len(sbom["components"]) == entry["components"]
        report = json.loads((folder / "licenses.json").read_text())
        assert report and all(r["allowed"] for r in report), name
        assert json.loads((folder / "piece.json").read_text())["commit"] == entry["commit"]


def test_every_piece_connector_is_built_and_conformance_tested():
    entries = piece_entries()
    assert entries, "expected at least one piece connector in the catalog"
    for entry in entries:
        piece = piece_of(entry)
        cases = json.loads((PIECES / piece / "conformance.json").read_text())["cases"]
        tested = {c["action"] for c in cases if c["expect"]["ok"]}
        assert tested == set(entry.actions), (
            f"{entry.connector_id}: untested {set(entry.actions) - tested}"
        )


# --- conformance ------------------------------------------------------------------------


@pytest.mark.parametrize("entry", piece_entries(), ids=lambda e: e.connector_id)
def test_catalog_bindings_exist_in_the_bundle(entry):
    piece = piece_of(entry)
    [described] = node([{"piece": piece, "mode": "describe"}])
    assert described["ok"], described
    actions = {a["name"]: a for a in described["description"]["actions"]}
    for name, action in entry.actions.items():
        assert action.binding in actions, f"{name}: no '{action.binding}' in {piece}"
        bound = actions[action.binding]
        # The piece's own classification must not contradict our review.
        if bound["classification"] in ("WRITE", "DESTRUCTIVE"):
            assert action.writes, f"{name}: the piece says {bound['classification']}"
        required = {k for k, p in bound["props"].items() if p["required"]}
        assert required <= set(action.input_schema.get("required", [])), (
            f"{name}: the piece requires {required - set(action.input_schema['required'])}"
        )
        assert set(action.input_schema.get("properties", {})) <= set(bound["props"]), (
            f"{name}: inputs the piece doesn't take"
        )


@pytest.mark.parametrize("entry", piece_entries(), ids=lambda e: e.connector_id)
def test_conformance_cases_pass(entry):
    piece = piece_of(entry)
    cases = json.loads((PIECES / piece / "conformance.json").read_text())["cases"]
    jobs = []
    for case in cases:
        action = entry.actions[case["action"]]
        errors = list(
            Draft202012Validator(action.input_schema, format_checker=FormatChecker()).iter_errors(
                case["input"]
            )
        )
        assert not errors, f"{case['name']}: input doesn't match the catalog: {errors[0].message}"
        jobs.append(
            {
                "piece": piece,
                "action": action.binding,
                "credential": case["credential"],
                "props": with_files(case["input"], case.get("files", {})),
                "writes": action.writes,
                "network": case["network"],
            }
        )
    for case, result in zip(cases, node(jobs), strict=True):
        expect, name = case["expect"], case["name"]
        secret = json.dumps(case["credential"])
        assert result["ok"] is expect["ok"], f"{name}: {result.get('error')}"
        assert result["unused"] == 0, f"{name}: scripted responses left unused"
        for value in case["credential"].values():
            if len(value) > 8:
                assert value not in json.dumps(result), f"{name}: the credential leaked"
        assert secret
        if expect["ok"]:
            output_schema = entry.actions[case["action"]].output_schema
            errors = list(Draft202012Validator(output_schema).iter_errors(result["output"]))
            assert not errors, f"{name}: output doesn't match the catalog: {errors[0].message}"
            for pointer, value in expect.get("output", {}).items():
                assert resolve(result["output"], pointer) == value, f"{name}: {pointer}"
        else:
            error = result["error"]
            # The code the worker reports: the runtime's, after the entry's overrides.
            code = entry.error_code(
                error.get("status"), error["message"], CanonicalError(error["code"])
            )
            assert code.value == expect["code"], f"{name}: {error}"
            assert error["retryable"] is expect["retryable"], name
            if "retry_after" in expect:
                assert error.get("retry_after") == expect["retry_after"], f"{name}: {error}"
        wanted_requests = expect.get("requests", [])
        assert len(result["requests"]) >= len(wanted_requests), f"{name}: {result['requests']}"
        for sent, wanted in zip(result["requests"], wanted_requests, strict=False):
            for key, value in wanted.items():
                if key == "headers":
                    for h, v in value.items():
                        assert sent["headers"].get(h) == v, f"{name}: header {h}"
                elif key == "mime":
                    check_mime(name, sent["body"]["raw"], value)
                else:
                    assert sent[key] == value, f"{name}: {key} is {sent[key]!r}"


def with_files(value, files: dict):
    """The input with each run file reference as the worker sends it to the piece
    (`RunFiles.inline`): a case's `files` give each one's name and bytes."""
    from agent_worker.run_files import MARK, is_ref

    if is_ref(value):
        f = files[value["file_id"]]
        name = f["name"]
        return {MARK: True, "filename": name,
                "extension": name.rsplit(".", 1)[-1] if "." in name else "",
                "base64": f["base64"]}  # fmt: skip
    if isinstance(value, dict):
        return {k: with_files(v, files) for k, v in value.items()}
    if isinstance(value, list):
        return [with_files(v, files) for v in value]
    return value


def resolve(document, pointer: str):
    """A JSON Pointer (RFC 6901) into the output, e.g. /results/messages/0/subject."""
    for token in pointer.lstrip("/").split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        document = document[int(token)] if isinstance(document, list) else document[token]
    return document


def check_mime(name: str, raw: str, wanted: dict) -> None:
    """An RFC 822 message sent base64url-encoded (Gmail's `raw`): its headers and text."""
    import base64
    import email
    from email import policy

    message = email.message_from_bytes(
        base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=policy.default
    )
    for header, value in wanted.get("headers", {}).items():
        assert str(message[header]) == value, f"{name}: {header} is {message[header]!r}"
    for header in wanted.get("absent", []):
        assert message[header] is None, f"{name}: {header} is set"
    if "text" in wanted:
        part = message.get_body(("plain",))
        assert part is not None and part.get_content().strip() == wanted["text"], name
    if "html" in wanted:
        part = message.get_body(("html",))
        assert part is not None and part.get_content().strip() == wanted["html"], name
    if "attachments" in wanted:  # each: its name, type and bytes, in order
        got = [
            {"filename": a.get_filename(), "content_type": a.get_content_type(),
             "base64": base64.b64encode(a.get_payload(decode=True)).decode()}
            for a in message.iter_attachments()
        ]  # fmt: skip
        assert got == wanted["attachments"], f"{name}: attachments are {got}"


def test_a_tampered_bundle_is_refused(tmp_path):
    name, entry = next(iter(lock().items()))
    bundle = DIST / entry["bundle"]
    if not bundle.exists():
        if REQUIRED:
            pytest.fail("build the pieces first")
        pytest.skip("build the pieces first (scripts/build_pieces.py)")
    (tmp_path / entry["bundle"]).write_bytes(bundle.read_bytes() + b"\n// changed")
    result = subprocess.run(  # noqa: S603 - our own runner script
        ["node", str(RUNTIME / "conformance.js")],  # noqa: S607
        input=json.dumps(
            {"lock": str(LOCK), "dir": str(tmp_path), "jobs": [{"piece": name, "mode": "describe"}]}
        ),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    [refused] = json.loads(result.stdout)
    assert refused["error"]["code"] == "bundle_refused"
    assert "does not match the lock" in refused["error"]["message"]


# --- the build script's refusals (no network) --------------------------------------------

import build_pieces  # noqa: E402


def write_piece(tmp_path, monkeypatch, **changes):
    data = json.loads((PIECES / "resend" / "piece.json").read_text()) | changes
    folder = tmp_path / "pieces" / "probe"
    folder.mkdir(parents=True)
    (folder / "piece.json").write_text(json.dumps(data))
    monkeypatch.setattr(build_pieces, "PIECES", tmp_path / "pieces")
    return build_pieces.Piece.load("probe")


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"commit": "main"}, "full 40-character SHA"),
        ({"path": "packages/ee/connections"}, "outside the MIT-licensed"),
        ({"workspace": {"x": "packages/server/api/src/app/ee/x"}}, "outside the MIT-licensed"),
        ({"workspace": {"x": "packages/server/shared"}}, "outside the MIT-licensed"),
    ],
)
def test_pieces_outside_the_mit_code_or_unpinned_are_refused(
    tmp_path, monkeypatch, changes, message
):
    with pytest.raises(build_pieces.BuildError, match=message):
        write_piece(tmp_path, monkeypatch, **changes)


def test_conflicting_dependency_versions_are_refused(tmp_path, monkeypatch):
    piece = write_piece(tmp_path, monkeypatch, workspace={"@x/a": "a"})
    src = tmp_path / "src"
    for path, meta in [
        (piece.path, {"name": "p", "dependencies": {"zod": "4.3.6", "@x/a": "workspace:*"}}),
        ("a", {"name": "@x/a", "dependencies": {"zod": "4.0.0"}}),
    ]:
        (src / path).mkdir(parents=True)
        (src / path / "package.json").write_text(json.dumps(meta))
    with pytest.raises(build_pieces.BuildError, match=r"zod is 4\.3\.6"):
        build_pieces.dependencies(piece, src)
    (src / "a" / "package.json").write_text(
        json.dumps({"name": "@x/a", "dependencies": {"@x/b": "workspace:*"}})
    )
    with pytest.raises(build_pieces.BuildError, match="needs @x/b"):
        build_pieces.dependencies(piece, src)


def test_licences_outside_the_policy_fail_the_build():
    piece = build_pieces.Piece.load("resend")
    policy = {"allowed": ["MIT"], "npm-overrides": {"odd@1.0.0": {"license": "MIT"}}}
    ok = [
        {"name": "a", "version": "1", "license": "MIT", "source": "npm"},
        {"name": "odd", "version": "1.0.0", "license": None, "source": "npm"},
    ]
    assert [r["source"] for r in build_pieces.check_licences(piece, ok, policy)] == [
        "npm",
        "override",
    ]
    for bad in ["GPL-3.0-only", "SSPL-1.0", None, "MIT AND BUSL-1.1"]:
        with pytest.raises(build_pieces.BuildError, match="outside the policy"):
            build_pieces.check_licences(
                piece, [{"name": "b", "version": "1", "license": bad, "source": "npm"}], policy
            )


def test_package_urls():
    assert build_pieces.purl({"name": "@scope/x", "version": "1.0.0", "source": "npm"}) == (
        "pkg:npm/%40scope/x@1.0.0"
    )
    source = "git+https://github.com/activepieces/activepieces@abc#packages/pieces/framework"
    assert build_pieces.purl({"name": "f", "version": "1", "source": source}) == (
        "pkg:github/activepieces/activepieces@abc#packages/pieces/framework"
    )
