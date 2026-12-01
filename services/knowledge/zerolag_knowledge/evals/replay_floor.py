"""Calibrates a corpus knowledge base's floor on an EXISTING eval database (no ingest), then
replays a saved results file under that floor with no model calls.

A question whose best rerank score is below the floor gets the refusal and no model call; every
other row keeps its saved answer. Retrieval does not depend on the floor, so this is exact up to
model noise on the unchanged questions.

    uv run python -m zerolag_knowledge.evals.replay_floor corpus2 evals/baseline-corpus2.json
"""

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from zerolag_knowledge.answer import REFUSAL
from zerolag_knowledge.db import eval_engine
from zerolag_knowledge.evals import metrics
from zerolag_knowledge.evals.harness import (
    EVALS_DIR,
    compare_reports,
    format_comparison,
    strict_scores,
)
from zerolag_knowledge.ingest import FastEmbedder
from zerolag_knowledge.models import Document
from zerolag_knowledge.retrieve import FastReranker, recalibrate
from zerolag_knowledge.scope import Scope


async def calibrate(corpus: str) -> float | None:
    engine = eval_engine()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    kb_id = f"eval-{corpus}"
    async with maker() as s:
        ids = list(
            await s.scalars(
                select(Document.id).where(
                    Document.kb_id == kb_id,
                    Document.status == "indexed",
                    Document.superseded_by.is_(None),
                )
            )
        )
        floor = await recalibrate(
            s, kb_id, Scope.of(ids), embedder=FastEmbedder(), reranker=FastReranker()
        )
    await engine.dispose()
    return floor


def replay(report: dict, floor: float) -> dict:
    qs = {
        q["id"]: q
        for q in (
            json.loads(ln)
            for ln in (EVALS_DIR / report["corpus"] / "answers.jsonl").read_text().splitlines()
        )
    }
    rows = []
    for r in report["results"]:
        if r["best_score"] is None or r["best_score"] >= floor:
            rows.append(r)
            continue
        q = qs[r["id"]]
        sources = [(s["file"], s["unit_label"]) for s in q["sources"]]
        strict = strict_scores([], [], sources, answered=False, qtype=q["type"])
        rows.append(
            {
                **r,
                "answer": REFUSAL,
                "citations": [],
                "cited_units": [],
                "grounded": False,
                "correct": float(
                    metrics.answer_correct(REFUSAL, q["accept"], q["type"], q.get("stale"))
                ),
                "citation_precision": (
                    metrics.citation_precision([], sources, answered=False)
                    if q["type"] != "unanswerable"
                    else None
                ),
                "citation_precision_strict": strict["citation_precision_strict"],
                "uncited": 0.0,
                "wrong_document": metrics.wrong_document([], sources, answered=False),
                "refusal_correct": float(metrics.refusal_correct(REFUSAL, q["type"])),
                "blocked_by_floor": True,
                "cost_usd": 0.0,
            }
        )
    return {**report, "floor": floor, "results": rows, "summary": metrics.summarise(rows)}


async def reanswer_unblocked(corpus: str, report: dict, floor: float) -> dict:
    """Rows the baseline's own floor refused (no model call) but the new floor lets through are
    retrieved and answered live, the way the harness does. Few questions; costs cents."""
    from zerolag_knowledge.answer import answer, retrieve_context
    from zerolag_knowledge.config import KnowledgeSettings
    from zerolag_knowledge.evals.harness import load_token
    from zerolag_knowledge.llm import LLM

    old = report["floor"]
    todo = [
        r
        for r in report["results"]
        if r["best_score"] is not None and floor <= r["best_score"] < old
    ]
    if not todo:
        return report
    qs = {
        q["id"]: q
        for q in (
            json.loads(ln) for ln in (EVALS_DIR / corpus / "answers.jsonl").read_text().splitlines()
        )
    }
    engine = eval_engine()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    llm = LLM(token=load_token())
    embedder, reranker = FastEmbedder(), FastReranker()
    new_rows = {}
    async with maker() as s:
        ids = list(
            await s.scalars(
                select(Document.id).where(
                    Document.kb_id == f"eval-{corpus}",
                    Document.status == "indexed",
                    Document.superseded_by.is_(None),
                )
            )
        )
        for r in todo:
            q = qs[r["id"]]
            ret = await retrieve_context(
                s, Scope.of(ids), q["question"], embedder=embedder, reranker=reranker
            )
            ans = await answer(
                q["question"],
                ret.context,
                llm=llm,
                model=KnowledgeSettings().answer_model,
                floor=floor,
                best_score=ret.best_score,
            )
            new_rows[r["id"]] = {
                **r,
                "answer": ans.text,
                "citations": ans.citations,
                "grounded": ans.grounded,
                "correct": float(
                    metrics.answer_correct(ans.text, q["accept"], q["type"], q.get("stale"))
                ),
                "refusal_correct": float(metrics.refusal_correct(ans.text, q["type"])),
                "cost_usd": ans.cost_usd,
                "reanswered_live": True,
            }
    await llm.aclose()
    await engine.dispose()
    rows = [new_rows.get(r["id"], r) for r in report["results"]]
    return {**report, "results": rows, "summary": metrics.summarise(rows)}


def main(corpus: str, baseline_path: str) -> None:
    baseline = json.loads(Path(baseline_path).read_text())
    floor = asyncio.run(calibrate(corpus))
    reanswered = asyncio.run(reanswer_unblocked(corpus, baseline, floor))
    now = replay(reanswered, floor)
    live = [r for r in now["results"] if r.get("reanswered_live")]
    blocked = [r for r in now["results"] if r.get("blocked_by_floor")]
    print(f"{corpus}: floor {floor:.3f}; {len(blocked)} of {len(now['results'])} blocked by it")
    for r in blocked:
        print(
            f"  blocked {r['type']:<13} best {r['best_score']:.2f}  was correct={baseline_correct(baseline, r)}"
        )
    for r in live:
        print(
            f"  unblocked {r['type']:<13} best {r['best_score']:.2f}  "
            f"correct now={r['correct']} (was {baseline_correct(baseline, r)})"
        )
    print(f"model cost this run: ${sum(r.get('cost_usd', 0) for r in live):.4f}")
    print(format_comparison(compare_reports(now, baseline)))


def baseline_correct(baseline: dict, row: dict) -> float:
    return next(b["correct"] for b in baseline["results"] if b["id"] == row["id"])


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
