from email.message import Message

import pytest
from check_licenses import check, expression_allowed

ALLOWED = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause"}


@pytest.mark.parametrize(
    ("expr", "ok"),
    [
        ("MIT", True),
        ("Apache-2.0 OR BSD-2-Clause", True),
        ("GPL-3.0-only OR MIT", True),  # a choice: we take the allowed side
        ("MIT AND Apache-2.0", True),
        ("MIT AND GPL-3.0-only", False),  # both apply
        ("(MIT OR GPL-2.0-only) AND BSD-3-Clause", True),
        ("Apache-2.0 WITH LLVM-exception", True),
        ("BUSL-1.1", False),
        ("SSPL-1.0", False),
        ("Elastic-2.0", False),
        ("LicenseRef-Proprietary", False),
    ],
)
def test_expressions(expr, ok):
    assert expression_allowed(expr, ALLOWED) is ok


def test_malformed_expression():
    with pytest.raises(ValueError):
        expression_allowed("(MIT OR", ALLOWED)


class FakeDist:
    def __init__(self, name: str, version: str = "1.0", **headers: str | list[str]) -> None:
        self.metadata = Message()
        self.metadata["Name"] = name
        for key, value in headers.items():
            for v in value if isinstance(value, list) else [value]:
                self.metadata[key.replace("_", "-")] = v
        self.version = version


def run(*dists, **policy):
    return {f.package: f for f in check({"allowed": sorted(ALLOWED), **policy}, list(dists))}


def test_sources_are_read_in_order():
    found = run(
        FakeDist("a", License_Expression="MIT"),
        FakeDist("b", Classifier="License :: OSI Approved :: Apache Software License"),
        FakeDist("c", License="BSD"),
        FakeDist("e", License="3-Clause BSD License"),  # protobuf's spelling
        FakeDist("d", License="Some long custom licence text\nwith several lines"),
    )
    assert found["a"].ok and found["a"].source == "License-Expression"
    assert found["b"].ok and found["b"].license == "Apache-2.0"
    assert found["c"].ok and found["c"].source == "License field"
    assert found["e"].ok and found["e"].license == "BSD-3-Clause"
    assert not found["d"].ok and "unknown" in found["d"].reason


def test_dual_licence_classifiers_are_a_choice():
    found = run(
        FakeDist(
            "dual",
            Classifier=[
                "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
                "License :: OSI Approved :: MIT License",
            ],
        )
    )
    assert found["dual"].ok


def test_source_available_licence_fails():
    found = run(FakeDist("nango-like", License_Expression="Elastic-2.0"))
    assert not found["nango-like"].ok


def test_overrides_and_exceptions():
    found = run(
        FakeDist("unclear"),
        FakeDist("special", License_Expression="AGPL-3.0-only"),
        overrides={"unclear": {"license": "MIT", "source": "https://example.org", "verified": "x"}},
        exceptions={"special": {"adr": "ADR 9999"}},
    )
    assert found["unclear"].ok and found["unclear"].source == "override"
    assert found["special"].ok and found["special"].reason == "ADR 9999"
