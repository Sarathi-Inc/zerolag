"""Fail if any installed Python package has a licence outside the policy (ADR 0006).

    uv run python scripts/check_licenses.py [--policy licenses.toml]

Licences are read from package metadata, in order of reliability:
1. `License-Expression` (an SPDX expression, PEP 639)
2. `License ::` trove classifiers
3. the free-text `License` field, if it is a recognisable licence name

A package whose licence can't be determined fails the check until it gets an
entry in `[overrides]`, with the licence verified from its LICENSE file.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import Distribution, distributions
from pathlib import Path

CLASSIFIER_TO_SPDX = {
    "MIT License": "MIT",
    "MIT No Attribution License (MIT-0)": "MIT-0",
    "BSD License": "BSD-3-Clause",  # the classifier doesn't say which; both are allowed
    "Apache Software License": "Apache-2.0",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "GNU Affero General Public License v3": "AGPL-3.0-only",
}

FREE_TEXT_TO_SPDX = {
    "mit": "MIT",
    "mit license": "MIT",
    "bsd": "BSD-3-Clause",
    "bsd license": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "new bsd": "BSD-3-Clause",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "isc": "ISC",
    "psf": "PSF-2.0",
    "mpl-2.0": "MPL-2.0",
}


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    license: str | None
    source: str
    ok: bool
    reason: str = ""


def expression_allowed(expression: str, allowed: set[str]) -> bool:
    """Evaluate an SPDX expression: OR needs one allowed side, AND needs both."""
    tokens = re.findall(r"\(|\)|[^\s()]+", expression)
    pos = 0

    def parse_or() -> bool:
        nonlocal pos
        result = parse_and()
        while pos < len(tokens) and tokens[pos].upper() == "OR":
            pos += 1
            right = parse_and()
            result = result or right
        return result

    def parse_and() -> bool:
        nonlocal pos
        result = parse_atom()
        while pos < len(tokens) and tokens[pos].upper() == "AND":
            pos += 1
            right = parse_atom()
            result = result and right
        return result

    def parse_atom() -> bool:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError(f"incomplete licence expression: {expression!r}")
        tok = tokens[pos]
        pos += 1
        if tok == "(":
            value = parse_or()
            if pos >= len(tokens) or tokens[pos] != ")":
                raise ValueError(f"unbalanced parentheses: {expression!r}")
            pos += 1
            return value
        if pos < len(tokens) and tokens[pos].upper() == "WITH":
            pos += 2  # an exception only ever relaxes the base licence
        return tok.removesuffix("+") in allowed

    value = parse_or()
    if pos != len(tokens):
        raise ValueError(f"unexpected token {tokens[pos]!r} in {expression!r}")
    return value


def detect(dist: Distribution) -> tuple[str | None, str]:
    meta = dist.metadata
    if expr := meta.get("License-Expression"):
        return expr.strip(), "License-Expression"
    classifiers = [
        c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::")
    ]
    mapped = [CLASSIFIER_TO_SPDX[c] for c in classifiers if c in CLASSIFIER_TO_SPDX]
    if mapped:
        # Several classifiers mean a choice of licences (dual licensing).
        return " OR ".join(dict.fromkeys(mapped)), "classifiers"
    text = (meta.get("License") or "").strip()
    if text and "\n" not in text and text.lower() in FREE_TEXT_TO_SPDX:
        return FREE_TEXT_TO_SPDX[text.lower()], "License field"
    return None, "unknown"


def check(policy: dict, dists: list[Distribution]) -> list[Finding]:
    allowed = set(policy.get("allowed", []))
    overrides = policy.get("overrides", {})
    exceptions = policy.get("exceptions", {})
    findings: list[Finding] = []
    for dist in sorted(dists, key=lambda d: d.metadata["Name"].lower()):
        name = dist.metadata["Name"]
        key = re.sub(r"[-_.]+", "-", name).lower()
        version = dist.version
        if key in exceptions:
            findings.append(Finding(name, version, None, "exception", True, exceptions[key]["adr"]))
            continue
        if key in overrides:
            license, source = overrides[key]["license"], "override"
        else:
            license, source = detect(dist)
        if license is None:
            findings.append(
                Finding(name, version, None, source, False, "licence unknown; add an override")
            )
            continue
        try:
            ok = expression_allowed(license, allowed)
        except ValueError as exc:
            findings.append(Finding(name, version, license, source, False, str(exc)))
            continue
        reason = "" if ok else "not in the allowed list (ADR 0006)"
        findings.append(Finding(name, version, license, source, ok, reason))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check dependency licences (ADR 0006)")
    parser.add_argument("--policy", default="licenses.toml", type=Path)
    parser.add_argument("--verbose", action="store_true", help="list every package")
    args = parser.parse_args(argv)
    policy = tomllib.loads(args.policy.read_text(encoding="utf-8"))
    findings = check(policy, list(distributions()))
    bad = [f for f in findings if not f.ok]
    for f in findings if args.verbose else bad:
        mark = "ok  " if f.ok else "FAIL"
        line = f"{mark} {f.package} {f.version}: {f.license or '?'} ({f.source}) {f.reason}"
        print(line.rstrip())
    print(f"{len(findings)} packages checked, {len(bad)} violation(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
