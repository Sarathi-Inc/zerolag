"""Checks for corpus 2 (SEC 10-K PDFs) and corpus 3 (HotpotQA slice)."""

import json
from collections import Counter
from pathlib import Path

import pypdf
import pytest

EVALS = Path(__file__).resolve().parents[1] / "evals"
NO_ANSWER = "That isn't in the knowledge I have."
KEYS = {"id", "type", "question", "answer", "accept", "sources"}


def load(corpus):
    path = EVALS / corpus / "answers.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# unanswerable id -> (filing, terms that must appear on no page of it)
ABSENT = {
    "unanswerable-001": ("wingstop_fy2025/wingstop_10k_fy2025.pdf", ["Mexico"]),
    "unanswerable-002": ("wingstop_fy2025/wingstop_10k_fy2025.pdf", ["Super Bowl"]),
    "unanswerable-003": ("wingstop_fy2025/wingstop_10k_fy2025.pdf", ["Chief Marketing"]),
    "unanswerable-004": ("crocs_fy2025/crocs_10k_fy2025.pdf", ["Walmart"]),
    "unanswerable-005": ("crocs_fy2025/crocs_10k_fy2025.pdf", ["Super Bowl"]),
    "unanswerable-006": ("duolingo_fy2025/duolingo_10k_fy2025.pdf", ["OpenAI"]),
    "unanswerable-007": ("duolingo_fy2025/duolingo_10k_fy2025.pdf", ["Chief Marketing"]),
}


@pytest.fixture(scope="module")
def pages():
    cache = {}
    docs = EVALS / "corpus2" / "documents"
    for pdf in docs.glob("*/*.pdf"):
        reader = pypdf.PdfReader(str(pdf))
        cache[str(pdf.relative_to(docs))] = [p.extract_text() or "" for p in reader.pages]
    return cache


def check_schema(rows):
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids))
    for r in rows:
        assert set(r) == KEYS
        assert r["question"] and r["answer"] and r["accept"]
        assert all(isinstance(a, str) and a for a in r["accept"])
        for s in r["sources"]:
            assert set(s) == {"file", "unit_label"}


def test_corpus2_schema_and_counts():
    rows = load("corpus2")
    check_schema(rows)
    counts = Counter(r["type"] for r in rows)
    assert set(counts) == {"lookup", "table", "multihop", "unanswerable"}
    assert 38 <= len(rows) <= 45
    assert counts["lookup"] >= 14 and counts["table"] >= 9
    assert counts["multihop"] >= 7 and counts["unanswerable"] >= 6
    for r in rows:
        if r["type"] == "unanswerable":
            assert r["answer"] == NO_ANSWER and r["accept"] == [NO_ANSWER]
            assert r["sources"] == []
        else:
            assert r["sources"]
            assert any(a in r["answer"] for a in r["accept"])
        if r["type"] == "multihop":
            assert len({(s["file"], s["unit_label"]) for s in r["sources"]}) >= 2


def test_corpus2_size_and_sources_doc():
    docs = EVALS / "corpus2" / "documents"
    pdfs = list(docs.glob("*/*.pdf"))
    assert 2 <= len(pdfs) <= 3
    assert sum(p.stat().st_size for p in pdfs) < 20 * 1024 * 1024
    text = (EVALS / "corpus2" / "SOURCES.md").read_text()
    for p in pdfs:
        assert p.name in text
    assert "sec.gov/Archives/edgar/data" in text and "public" in text.lower()


def test_corpus2_cited_pages_contain_the_answer(pages):
    for r in load("corpus2"):
        if r["type"] == "unanswerable":
            continue
        cited = []
        for s in r["sources"]:
            doc = pages[s["file"]]  # KeyError means a missing file
            n = int(s["unit_label"])
            assert 1 <= n <= len(doc), r["id"]
            cited.append(doc[n - 1])
        for a in r["accept"]:
            assert any(a in page for page in cited), (r["id"], a)


def test_corpus2_unanswerable_terms_absent(pages):
    rows = {r["id"]: r for r in load("corpus2") if r["type"] == "unanswerable"}
    assert set(rows) == set(ABSENT)
    for qid, (file, terms) in ABSENT.items():
        doc = "\n".join(pages[file]).lower()
        for t in terms:
            assert t.lower() not in doc, (qid, t)


def test_corpus3_schema_counts_and_files():
    rows = load("corpus3")
    check_schema(rows)
    assert len(rows) == 50
    assert {r["type"] for r in rows} <= {"lookup", "multihop", "unanswerable"}
    docs = EVALS / "corpus3" / "documents"
    total = sum(f.stat().st_size for f in (EVALS / "corpus3").rglob("*") if f.is_file())
    assert total < 5 * 1024 * 1024
    for r in rows:
        texts = []
        for s in r["sources"]:
            path = docs / s["file"]
            assert path.is_file(), s["file"]
            text = path.read_text()
            assert text.startswith(f"# {s['unit_label']}\n"), s["file"]
            texts.append(text)
        if r["type"] == "multihop":
            assert len(texts) >= 2
        assert any(a in t for a in r["accept"] for t in texts), r["id"]
    assert "CC BY-SA 4.0" in (EVALS / "corpus3" / "SOURCES.md").read_text()
