"""Build adopted Activepieces pieces from source at pinned commits (ADR 0009 §3, #100).

    uv run python scripts/build_pieces.py           # build every piece, verify against the lock
    uv run python scripts/build_pieces.py resend    # one piece
    uv run python scripts/build_pieces.py --update  # resolve dependencies again, rewrite the lock

Each adopted piece has `connectors/pieces/<piece>/piece.json`: the repository, the
commit, the piece's path, and the repository packages it uses. A build:

1. Checks out only those paths at the commit (sparse, no history), refuses any
   path under the repository's commercial `ee` directories, and checks the
   repository's LICENSE is the MIT licence with that `ee` exception.
2. Installs the third-party dependencies with `npm ci` from the committed
   lockfile, with install scripts disabled.
3. Bundles the piece with a pinned esbuild into one CommonJS file.
4. Writes a CycloneDX SBOM and a licence report of what the bundle actually
   contains (from esbuild's metafile), checked against `licenses.toml`.
5. Records the bundle's SHA-256 in `connectors/pieces.lock`. Without `--update`,
   a bundle whose hash differs from the lock fails the build: builds are
   reproducible, so a different hash means different code.

The piece runtime refuses any bundle whose hash isn't in the lock.

Needs git, Node 22 and npm. Network access to the repository and the npm registry.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import uuid
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_licenses import expression_allowed

ROOT = Path(__file__).resolve().parents[1]
PIECES = ROOT / "connectors" / "pieces"
LOCK = ROOT / "connectors" / "pieces.lock"
DIST = ROOT / "runtime" / "piece-runtime" / "pieces"
CACHE = ROOT / ".cache" / "pieces"
ESBUILD = "0.28.2"
TARGET = "node22"
# The repository's licence: MIT, except its commercial `ee` directories.
LICENSE_MARKERS = ("Permission is hereby granted, free of charge", "packages/ee")
_EE = re.compile(r"(^|/)ee(/|$)")


class BuildError(Exception):
    pass


@dataclass
class Piece:
    name: str
    repository: str
    commit: str
    path: str
    workspace: dict[str, str]

    @classmethod
    def load(cls, name: str) -> Piece:
        data = json.loads((PIECES / name / "piece.json").read_text())
        piece = cls(name=name, **data)
        if not re.fullmatch(r"[0-9a-f]{40}", piece.commit):
            raise BuildError(f"{name}: commit must be a full 40-character SHA")
        for path in [piece.path, *piece.workspace.values()]:
            if _EE.search(path) or path.startswith(("packages/server", "packages/web")):
                raise BuildError(f"{name}: '{path}' is outside the MIT-licensed pieces code")
        return piece

    @property
    def paths(self) -> list[str]:
        return [self.path, *self.workspace.values()]


def run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(  # noqa: S603 - fixed tools, arguments from reviewed piece.json
        cmd, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise BuildError(f"{' '.join(cmd[:3])} failed:\n{result.stderr[-4000:]}")
    return result.stdout


def checkout(piece: Piece, work: Path) -> Path:
    src = work / "src"
    if not (src / ".git").exists():
        src.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q"], src)
        run(["git", "remote", "add", "origin", piece.repository], src)
    run(["git", "sparse-checkout", "set", "--no-cone", "/LICENSE", *piece.paths], src)
    run(["git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", piece.commit], src)
    run(["git", "checkout", "-q", "--force", piece.commit], src)
    head = run(["git", "rev-parse", "HEAD"], src).strip()
    if head != piece.commit:
        raise BuildError(f"{piece.name}: checked out {head}, expected {piece.commit}")
    license_text = (src / "LICENSE").read_text()
    if not all(marker in license_text for marker in LICENSE_MARKERS):
        raise BuildError(f"{piece.name}: the repository LICENSE is not the expected MIT licence")
    return src


def package_json(src: Path, path: str) -> dict:
    return json.loads((src / path / "package.json").read_text())


def dependencies(piece: Piece, src: Path) -> dict[str, str]:
    """Third-party dependencies of the piece and the repository packages it uses."""
    found: dict[str, tuple[str, str]] = {}
    for path in piece.paths:
        meta = package_json(src, path)
        for dep, version in meta.get("dependencies", {}).items():
            if version.startswith("workspace:"):
                if dep not in piece.workspace:
                    raise BuildError(
                        f"{piece.name}: {meta['name']} needs {dep}; add it to workspace"
                    )
                continue
            if dep in found and found[dep][0] != version:
                raise BuildError(
                    f"{piece.name}: {dep} is {found[dep][0]} in {found[dep][1]} "
                    f"and {version} in {meta['name']}"
                )
            found[dep] = (version, meta["name"])
    return {dep: v for dep, (v, _) in sorted(found.items())}


def install(piece: Piece, work: Path, deps: dict[str, str], update: bool) -> Path:
    build = work / "build" / piece.name
    if build.exists():
        shutil.rmtree(build)
    build.mkdir(parents=True)
    manifest = {
        "name": f"agent-builder-piece-{piece.name}",
        "private": True,
        "description": f"Build dependencies of the {piece.name} piece (generated)",
        "dependencies": deps,
        "devDependencies": {"esbuild": ESBUILD},
    }
    (build / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")
    lockfile = PIECES / piece.name / "package-lock.json"
    flags = ["--ignore-scripts", "--no-audit", "--no-fund"]
    if lockfile.exists() and not update:
        committed = json.loads((PIECES / piece.name / "package.json").read_text())
        if committed != manifest:
            raise BuildError(
                f"{piece.name}: dependencies changed; run with --update to resolve them again"
            )
        shutil.copy(lockfile, build / "package-lock.json")
        run(["npm", "ci", *flags], build)
    else:
        run(["npm", "install", *flags], build)
    return build


def bundle(piece: Piece, work: Path, build: Path) -> tuple[Path, dict]:
    """esbuild runs from `work` with relative paths, so the output doesn't depend on
    where the checkout is."""
    meta = package_json(work / "src", piece.path)
    out = build / "out" / f"{piece.name}-{meta['version']}.cjs"
    aliases = [
        f"--alias:{name}=./src/{path}/src/index.ts"
        for name, path in sorted(piece.workspace.items())
    ]
    esbuild = build / "node_modules" / "esbuild" / "bin" / "esbuild"
    run(
        [
            "node",
            str(esbuild),
            f"src/{piece.path}/src/index.ts",
            "--bundle",
            "--platform=node",
            f"--target={TARGET}",
            "--format=cjs",
            "--log-level=error",
            "--log-limit=0",
            f"--outfile={out.relative_to(work)}",
            f"--metafile={(build / 'meta.json').relative_to(work)}",
            *aliases,
        ],
        work,
        env={"NODE_PATH": str((build / "node_modules").relative_to(work))},
    )
    return out, json.loads((build / "meta.json").read_text())


_MODULE = re.compile(r"node_modules/((?:@[^/]+/)?[^/]+)/")


def contents(piece: Piece, work: Path, build: Path, metafile: dict) -> list[dict]:
    """The packages whose code is in the bundle, with their licences."""
    lock = json.loads((build / "package-lock.json").read_text())["packages"]
    components: dict[str, dict] = {}
    used_workspace: set[str] = set()
    for inp in metafile["inputs"]:
        if "node_modules/" in inp:
            # The innermost node_modules: nested copies are separate packages.
            idx = inp.rindex("node_modules/")
            name = _MODULE.match(inp[idx:]).group(1)  # type: ignore[union-attr]
            key = inp[inp.index("node_modules/") : idx] + f"node_modules/{name}"
            key = key.removeprefix(f"build/{piece.name}/")
            if key not in lock:
                raise BuildError(f"{piece.name}: {key} is bundled but not in the lockfile")
            entry = lock[key]
            components[key] = {
                "name": name,
                "version": entry["version"],
                "license": entry.get("license"),
                "integrity": entry.get("integrity"),
                "source": "npm",
            }
        elif inp.startswith("src/"):
            for name, path in [
                (f"@activepieces/piece-{piece.name}", piece.path),
                *piece.workspace.items(),
            ]:
                if inp.startswith(f"src/{path}/"):
                    used_workspace.add(name)
    src = work / "src"
    for name, path in [(f"@activepieces/piece-{piece.name}", piece.path), *piece.workspace.items()]:
        if name in used_workspace:
            components[name] = {
                "name": package_json(src, path)["name"],
                "version": package_json(src, path)["version"],
                "license": "MIT",  # the repository LICENSE, checked in checkout()
                "integrity": None,
                "source": f"git+{piece.repository}@{piece.commit}#{path}",
            }
    return sorted(components.values(), key=lambda c: (c["name"], c["version"]))


def check_licences(piece: Piece, components: list[dict], policy: dict) -> list[dict]:
    allowed = set(policy.get("allowed", []))
    overrides = policy.get("npm-overrides", {})
    report, failures = [], []
    for c in components:
        override = overrides.get(f"{c['name']}@{c['version']}")
        license = override["license"] if override else c["license"]
        if isinstance(license, dict):  # the old {type, url} form
            license = license.get("type")
        try:
            ok = bool(license) and expression_allowed(license, allowed)
        except ValueError:
            ok = False
        report.append(
            {
                "name": c["name"],
                "version": c["version"],
                "license": license,
                "source": "override" if override else c["source"],
                "allowed": ok,
            }
        )
        if not ok:
            failures.append(f"{c['name']}@{c['version']} ({license or 'no licence'})")
    if failures:
        raise BuildError(f"{piece.name}: licences outside the policy: {', '.join(failures)}")
    return report


def purl(c: dict) -> str:
    if c["source"] == "npm":
        name = c["name"].replace("@", "%40", 1) if c["name"].startswith("@") else c["name"]
        return f"pkg:npm/{name}@{c['version']}"
    repo = c["source"].split("+", 1)[1].split("@", 1)[0].removeprefix("https://github.com/")
    commit, subpath = c["source"].rsplit("@", 1)[1].split("#")
    return f"pkg:github/{repo}@{commit}#{subpath}"


def sbom(piece: Piece, meta: dict, sha256: str, components: list[dict]) -> dict:
    """CycloneDX 1.6, deterministic: no timestamp, and a serial number from the hash."""

    def component(c: dict) -> dict:
        out = {
            "type": "library",
            "bom-ref": purl(c),
            "name": c["name"],
            "version": c["version"],
            "purl": purl(c),
            "licenses": [{"expression": c["license"]}] if c["license"] else [],
        }
        if c["integrity"] and c["integrity"].startswith("sha512-"):
            import base64

            digest = base64.b64decode(c["integrity"].removeprefix("sha512-")).hex()
            out["hashes"] = [{"alg": "SHA-512", "content": digest}]
        return out

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'sha256:' + sha256)}",
        "version": 1,
        "metadata": {
            "tools": {
                "components": [{"type": "application", "name": "esbuild", "version": ESBUILD}]
            },
            "component": {
                "type": "library",
                "bom-ref": "bundle",
                "name": meta["name"],
                "version": meta["version"],
                "hashes": [{"alg": "SHA-256", "content": sha256}],
                "licenses": [{"license": {"id": "MIT"}}],
                "externalReferences": [
                    {"type": "vcs", "url": f"{piece.repository}/tree/{piece.commit}/{piece.path}"}
                ],
            },
        },
        "components": [component(c) for c in components],
        "dependencies": [{"ref": "bundle", "dependsOn": [purl(c) for c in components]}],
    }


def build_piece(name: str, *, update: bool, policy: dict) -> dict:
    piece = Piece.load(name)
    work = CACHE / piece.commit[:12]
    src = checkout(piece, work)
    deps = dependencies(piece, src)
    build = install(piece, work, deps, update)
    out, metafile = bundle(piece, work, build)
    data = out.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    components = contents(piece, work, build, metafile)
    report = check_licences(piece, components, policy)
    meta = package_json(src, piece.path)

    lock = json.loads(LOCK.read_text()) if LOCK.exists() else {"pieces": {}}
    recorded = lock["pieces"].get(name)
    if recorded and recorded["sha256"] != sha256 and not update:
        raise BuildError(
            f"{name}: the bundle's SHA-256 is {sha256}, the lock says {recorded['sha256']}. "
            "The build isn't reproducing; don't update the lock to hide it."
        )
    DIST.mkdir(parents=True, exist_ok=True)
    shutil.copy(out, DIST / out.name)
    entry = {
        "package": meta["name"],
        "version": meta["version"],
        "repository": piece.repository,
        "commit": piece.commit,
        "path": piece.path,
        "bundle": out.name,
        "sha256": sha256,
        "size": len(data),
        "esbuild": ESBUILD,
        "target": TARGET,
        "components": len(components),
    }
    if update or recorded is None:
        folder = PIECES / name
        (folder / "package.json").write_text((build / "package.json").read_text())
        shutil.copy(build / "package-lock.json", folder / "package-lock.json")
        (folder / "sbom.cdx.json").write_text(
            json.dumps(sbom(piece, meta, sha256, components), indent=2) + "\n"
        )
        (folder / "licenses.json").write_text(json.dumps(report, indent=2) + "\n")
        lock["pieces"][name] = entry
        lock["pieces"] = dict(sorted(lock["pieces"].items()))
        LOCK.write_text(json.dumps(lock, indent=2) + "\n")
    elif recorded != entry:
        raise BuildError(f"{name}: the lock entry is out of date: {recorded} vs {entry}")
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pieces", nargs="*", help="pieces to build (default: all)")
    parser.add_argument("--update", action="store_true", help="re-resolve and rewrite the lock")
    args = parser.parse_args(argv)
    policy = tomllib.loads((ROOT / "licenses.toml").read_text())
    names = args.pieces or sorted(p.name for p in PIECES.iterdir() if (p / "piece.json").exists())
    try:
        for name in names:
            entry = build_piece(name, update=args.update, policy=policy)
            print(f"✓ {name} {entry['version']}: {entry['bundle']} sha256:{entry['sha256']}")
    except BuildError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
