"""scripts/catalog_draft.py against real sources (#217): the example MCP server, and the
built pieces (skipped without node and the bundles, unless AGENT_BUILDER_REQUIRE_PIECES)."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import catalog_draft

from agent_spec.catalog import CatalogEntry, load_catalog

ROOT = Path(__file__).resolve().parents[1]


def test_drafting_from_the_example_mcp_server(tmp_path, capsys):
    assert catalog_draft.main([
        "--out", str(tmp_path), "mcp", "--id", "notes", "--title", "Notes",
        "--command", f"{sys.executable} connectors/mcp/notes/server.py",
    ]) == 0  # fmt: skip
    path = tmp_path / "notes" / "1.0.0.yaml"
    assert "2 actions" in capsys.readouterr().out
    entry = CatalogEntry.model_validate(yaml.safe_load(path.read_text()))
    reviewed = load_catalog(ROOT / "connectors" / "catalog").latest("notes")
    # The tools the reviewed entry binds, drafted the safe way (no readOnlyHint: writes).
    assert {a.binding for a in entry.actions.values()} == {
        a.binding for a in reviewed.actions.values()
    }
    assert all(a.writes and a.requires_approval for a in entry.actions.values())
    assert path.read_text().startswith("# DRAFT")
    # Once there, it isn't replaced without --force; it never goes into the catalog.
    again = ["--out", str(tmp_path), "mcp", "--id", "notes", "--title", "Notes",
             "--command", f"{sys.executable} connectors/mcp/notes/server.py"]  # fmt: skip
    assert catalog_draft.main(again) == 1
    into_catalog = ["--out", str(ROOT / "connectors" / "catalog"), *again[2:]]
    assert catalog_draft.main(into_catalog) == 1
    assert "never go into connectors/catalog" in capsys.readouterr().err


def built(name):
    lock = json.loads((ROOT / "connectors" / "pieces.lock").read_text())["pieces"]
    bundle = ROOT / "runtime" / "piece-runtime" / "pieces" / lock[name]["bundle"]
    if shutil.which("node") and bundle.exists():
        return
    if os.environ.get("AGENT_BUILDER_REQUIRE_PIECES") == "1":
        pytest.fail(f"{name} isn't built")
    pytest.skip("build the pieces first (scripts/build_pieces.py)")


@pytest.mark.parametrize(
    "piece",
    ["resend", "gmail", "slack", "github", "google_calendar", "google_sheets", "notion", "linear"],
)
def test_drafting_from_each_adopted_piece(tmp_path, piece):
    built(piece)
    assert catalog_draft.main(["--out", str(tmp_path), "piece", piece]) == 0
    data = yaml.safe_load((tmp_path / piece / "1.0.0.yaml").read_text())
    assert data["egress"] == []  # unusable until a person lists the hosts
    reviewed = load_catalog(ROOT / "connectors" / "catalog").latest(piece)
    drafted = {a["binding"]: a for a in data["actions"].values()}
    for action in reviewed.actions.values():
        mine = drafted[action.binding]  # every reviewed action is in the draft...
        # ...at least as careful (a reviewed write is a drafted write), and offering every
        # input the review kept (a review narrows a draft; it doesn't need to add to it).
        assert mine["writes"] or not action.writes, action.name
        kept = set(action.input_schema.get("properties", {}))
        assert kept <= set(mine["input_schema"]["properties"]), action.name
    if reviewed.auth.value == "oauth2":
        # (Scopes aren't compared: a review picks narrower ones than the piece asks for.)
        assert data["oauth2"]["token_url"] == reviewed.oauth2.token_url
