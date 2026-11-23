"""The builder UI's licence check (ADR 0014, #167)."""

from check_ui_licenses import violations

POLICY = {
    "allowed": ["MIT", "Apache-2.0", "0BSD"],
    "npm-exceptions": {"caniuse-lite": {"license": "CC-BY-4.0", "adr": "0014"}},
}


def test_allowed_licences_and_named_exceptions_pass():
    listing = {
        "MIT": [{"name": "react", "versions": ["19.3.1"]}],
        "0BSD": [{"name": "tslib", "versions": ["2.8.1"]}],
        "CC-BY-4.0": [{"name": "caniuse-lite", "versions": ["1.0.3"]}],
    }
    assert violations(listing, POLICY) == []


def test_anything_else_fails_by_name_and_licence():
    listing = {
        "LGPL-3.0-or-later": [{"name": "@img/sharp-libvips-darwin-arm64", "versions": ["1.3.4"]}],
        "CC-BY-4.0": [{"name": "some-other-data", "versions": ["1.0.0"]}],
    }
    assert violations(listing, POLICY) == [
        "some-other-data@1.0.0: CC-BY-4.0",
        "@img/sharp-libvips-darwin-arm64@1.3.4: LGPL-3.0-or-later",
    ]


def test_an_exception_holds_only_for_its_licence():
    listing = {"GPL-3.0-only": [{"name": "caniuse-lite", "versions": ["2.0.0"]}]}
    assert violations(listing, POLICY) == ["caniuse-lite@2.0.0: GPL-3.0-only"]
