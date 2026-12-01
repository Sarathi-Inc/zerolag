"""Corpus 1: the synthetic company and its answer key. No database needed."""

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from zerolag_knowledge.evals.corpus1.build import generate
from zerolag_knowledge.evals.corpus1.questions import build_questions, forbidden_words, public_row
from zerolag_knowledge.evals.corpus1.readers import find_units, norm, read_units
from zerolag_knowledge.evals.corpus1.world import (
    CORPUS_DIR,
    DOCS_SUBDIR,
    NO_ANSWER,
    TRUTH_SUBDIR,
    load_world,
)

DOCS = CORPUS_DIR / DOCS_SUBDIR


@pytest.fixture(scope="module")
def world():
    return load_world()


@pytest.fixture(scope="module")
def rows() -> list[dict]:
    return [json.loads(line) for line in (CORPUS_DIR / "answers.jsonl").read_text().splitlines()]


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_render_is_deterministic(tmp_path):
    """Two renders are byte-identical (PDF, PNG, text, and DOCX/XLSX with fixed zip times)."""
    generate(tmp_path / "a")
    generate(tmp_path / "b")
    a, b = _files(tmp_path / "a"), _files(tmp_path / "b")
    assert a.keys() == b.keys()
    assert [k for k in a if a[k] != b[k]] == []


def test_committed_corpus_is_current(tmp_path):
    """The checked-in answers.jsonl is what the world produces from the checked-in documents."""
    w = load_world()
    fresh = [public_row(r) for r in build_questions(w, DOCS)]
    committed = [json.loads(x) for x in (CORPUS_DIR / "answers.jsonl").read_text().splitlines()]
    assert fresh == committed
    generate(tmp_path)
    assert (tmp_path / "answers.jsonl").read_text() == (CORPUS_DIR / "answers.jsonl").read_text()


def test_every_answer_source_exists_in_rendered_docs(world, rows):
    fresh = {r["id"]: r for r in build_questions(world, DOCS)}
    for row in rows:
        ev = fresh[row["id"]]["evidence"]
        assert len(ev) >= len(row["sources"])
        for src in row["sources"]:
            path = DOCS / src["file"]
            assert path.exists(), src
            labels = {u.label for u in read_units(path)}
            assert src["unit_label"] in labels, (row["id"], src)
        for e in ev:  # the text that carries the fact is inside the cited unit
            units = {u.label: u for u in read_units(DOCS / e["file"])}
            assert norm("".join(e["tokens"])) in norm(units[e["unit_label"]].text), (row["id"], e)
            assert {"file": e["file"], "unit_label": e["unit_label"]} in row["sources"]


def test_label_formats(rows):
    for row in rows:
        for s in row["sources"]:
            ext = Path(s["file"]).suffix
            lab = s["unit_label"]
            if ext in (".pdf", ".png"):
                assert re.fullmatch(r"\d+", lab)
            elif ext == ".xlsx":
                assert re.fullmatch(r".+!r\d+", lab)
            else:
                assert lab  # heading path joined with " › "


def test_question_type_counts(rows):
    counts = Counter(r["type"] for r in rows)
    assert len(rows) >= 95
    for t in ("lookup", "multihop", "table", "superseded"):
        assert counts[t] >= 15, counts
    assert counts["contradiction"] >= 5
    assert counts["unanswerable"] >= 15
    assert set(counts) == {
        "lookup",
        "multihop",
        "table",
        "superseded",
        "contradiction",
        "unanswerable",
    }
    assert len({r["id"] for r in rows}) == len(rows)
    assert len({r["question"] for r in rows}) == len(rows)
    for r in rows:
        assert set(r) - {"stale"} == {"id", "type", "question", "answer", "accept", "sources"}
        assert ("stale" in r) == (r["type"] == "superseded" and "lakh" in r["accept"][0])
        assert r["accept"] and r["answer"]


def test_near_name_pair_present(world, rows):
    by_name: dict[str, list[dict]] = {}
    for p in world.projects.values():
        by_name.setdefault(p["name"], []).append(p)
    pairs = {n: ps for n, ps in by_name.items() if len(ps) == 2}
    assert len(pairs) == 2
    for name, (a, b) in pairs.items():
        assert a["city"] != b["city"]
        assert a["entity"] != b["entity"]
        assert a["possession"] != b["possession"]
        assert {a["rera"], b["rera"]} and a["rera"] != b["rera"]
        # both brochures exist and the answer key asks about each by city
        for p in (a, b):
            key = next(k for k, v in world.projects.items() if v is p)
            assert (DOCS / world.brochure_file(key)).exists()
        asked = {
            p["city"]
            for p in (a, b)
            if any(name in r["question"] and p["city"] in r["question"] for r in rows)
        }
        assert asked == {a["city"], b["city"]}


def test_superseded_rule(world, rows):
    sup = [r for r in rows if r["type"] == "superseded"]
    price_rows = [r for r in sup if "lakh" in r["accept"][0]]
    assert len(price_rows) == 2 * len(world.d["amendment"]["changes"])
    for r in price_rows:
        files = {s["file"] for s in r["sources"]}
        assert files == {world.amendment_file, "price_list_2026.xlsx"}
        ch = next(
            c
            for c in world.d["amendment"]["changes"]
            if f"{c['type']} at {world.projects[c['project']]['name']} in "
            f"{world.projects[c['project']]['city']}" in r["question"]
        )
        old = f"{world.unit(ch['project'], ch['type'])['price']:g} lakh"
        assert old in r["answer"]
        assert not any(old == a for a in r["accept"])
        assert any(a in r["answer"] for a in r["accept"])


def test_contradiction_rule(world, rows):
    con = [r for r in rows if r["type"] == "contradiction"]
    assert len(con) == len(world.d["contradiction"]["fields"])
    for r in con:
        assert {s["file"] for s in r["sources"]} == {
            world.brochure_file(world.disputed_project),
            world.flyer_file,
        }
        assert all(a in r["answer"] for a in r["accept"]) and len(r["accept"]) == 2


def test_unanswerable_rows_and_absence(world, rows):
    for r in rows:
        if r["type"] == "unanswerable":
            assert r["answer"] == NO_ANSWER and r["accept"] == [NO_ANSWER] and r["sources"] == []
        else:
            assert r["sources"]
    texts = [norm(u.text) for f in sorted(DOCS.iterdir()) for u in read_units(f)]
    for word in forbidden_words(world):
        assert not any(norm(word) in t for t in texts), word


def test_multihop_joins_two_documents(rows):
    for r in rows:
        if r["type"] == "multihop":
            assert len({s["file"] for s in r["sources"]}) == 2, r["id"]


def test_table_split_across_pages_and_size(world):
    split = 0
    for key in world.projects:
        pages = set()
        for u in world.projects[key]["units"]:
            toks = (u["type"], str(u["area"]), f"{u['price']:g}", str(u["available"]))
            hits = find_units(read_units(DOCS / world.brochure_file(key)), toks)
            assert len(hits) == 1
            pages.add(hits[0].label)
        split += len(pages) > 1
    assert split == len(world.projects)
    assert sum(p.stat().st_size for p in CORPUS_DIR.rglob("*") if p.is_file()) < 10_000_000


def test_document_formats_and_scan_sidecar():
    names = sorted(p.name for p in DOCS.iterdir())
    assert len(names) == 20
    assert {Path(n).suffix for n in names} == {".pdf", ".xlsx", ".docx", ".md", ".html", ".png"}
    assert (CORPUS_DIR / TRUTH_SUBDIR / "scanned_handover_circular.png.txt").exists()


def test_render_is_independent_of_the_clock(tmp_path, monkeypatch):
    """XLSX and DOCX bytes do not change when the wall clock does."""
    import datetime as dt
    import time

    real_dt = dt.datetime

    def frozen(at):
        class Meta(type):
            def __instancecheck__(cls, obj):
                return isinstance(obj, real_dt)

        class Frozen(real_dt, metaclass=Meta):
            @classmethod
            def now(cls, tz=None):
                return at if tz is None else at.replace(tzinfo=tz)

            @classmethod
            def utcnow(cls):
                return at

        return Frozen

    outs = []
    for i, at in enumerate((real_dt(2031, 1, 2, 3, 4, 5), real_dt(2040, 7, 8, 9, 10, 11))):
        with monkeypatch.context() as m:
            m.setattr(dt, "datetime", frozen(at))
            m.setattr(time, "time", lambda at=at: at.timestamp())
            generate(tmp_path / str(i))
        outs.append(_files(tmp_path / str(i)))
    assert [k for k in outs[0] if outs[0][k] != outs[1][k]] == []
