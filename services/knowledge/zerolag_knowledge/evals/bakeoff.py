"""Model bake-off: answer models on a fixed retrieval, extraction models against world.yaml.

Run with `ZEROLAG_LIVE`-style care: every command spends money through the gateway.
  uv run python -m zerolag_knowledge.evals.bakeoff answers
  uv run python -m zerolag_knowledge.evals.bakeoff extraction
"""

import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

import yaml

from zerolag_knowledge.evals import harness

ANSWER_MODELS = [
    "anthropic/claude-haiku-5-5",
    "anthropic/claude-sonnet-5-5",
    "openai/gpt-6-luna",
    "openai/gpt-6.1-terra",
    "openai/gpt-6.2-sol",
]
RESULTS = harness.EVALS_DIR / "results"


def _p50(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def row_for(report: dict) -> dict:
    s = report["summary"]
    allr = s["all"]
    res = report["results"]
    called = [r["answer_ms"] for r in res if r.get("answer_ms") and r.get("cost_usd", 0) > 0]
    n = len(res)
    return {
        "model": report["answer_model"],
        "accuracy": allr["accuracy"],
        "by_type": {t: g["accuracy"] for t, g in s.items() if t not in ("latency_ms", "all")},
        "citation_strict": allr["citation_precision_strict"],
        "refusal": allr["refusal_correct"],
        "wrong_doc": allr["wrong_doc_rate"],
        "uncited": allr["uncited"],
        "errors": allr["errors"],
        "cost_total": report["total_cost_usd"],
        "cost_per_q": report["total_cost_usd"] / n,
        "answer_p50_ms": _p50(called),
        "retrieval_p50_ms": s["latency_ms"]["p50"],
    }


async def answers(corpus: str = "corpus1", models: list[str] | None = None) -> None:
    cache: list = []
    rows = []
    for model in models or ANSWER_MODELS:
        rep = await harness.run_eval(
            corpus, "text", answer_model=model, retrieval_cache=cache, progress=lambda *_: None
        )
        path = RESULTS / f"bakeoff-answers-{model.split('/')[1]}.json"
        path.write_text(json.dumps(rep, indent=2, default=str))
        r = row_for(rep)
        rows.append(r)
        print(json.dumps(r), flush=True)
    (RESULTS / "bakeoff-answers.json").write_text(json.dumps(rows, indent=2))
    print("total", sum(r["cost_total"] for r in rows))


# ---------------------------------------------------------------------------- extraction


def score_extractions(outputs: list[dict], ontology, world: dict) -> dict:
    """`outputs`: raw reply texts. Entity recall/precision against world.yaml by qualified name."""
    from zerolag_knowledge.evals.resolution import truth_names
    from zerolag_knowledge.graph.extract import UNKNOWN_SHARE, _json_object, _validate
    from zerolag_knowledge.graph.resolve import normalise

    truth = truth_names(world)
    true_ids = {t for table in truth.values() for t in table.values()}
    found: set[str] = set()
    names: dict[str, set[str]] = {t: set() for t in truth}
    invalid = 0
    dates: list[tuple[str, str, str, str]] = []
    n_facts = 0
    for text in outputs:
        data = _json_object(text)
        checked = _validate(data, ontology) if data is not None else None
        if checked is None or checked[1] > UNKNOWN_SHARE:
            invalid += 1
        if checked is None:
            continue
        ext = checked[0]
        n_facts += len(ext.facts)
        for m in ext.mentions:
            if m.type in truth:
                n = normalise(m.name)
                names[m.type].add(n)
                if n in truth[m.type]:
                    found.add(truth[m.type][n])
        for f in ext.facts:
            if f.effective_date:
                dates.append((f.relation, f.source_name, f.target_name, f.effective_date))
    all_names = {(t, n) for t, ns in names.items() for n in ns}
    good = {(t, n) for t, n in all_names if n in truth[t]}
    return {
        "entity_recall": len(found) / len(true_ids),
        "true_found": len(found),
        "truth_total": len(true_ids),
        "entity_precision": len(good) / len(all_names) if all_names else None,
        "distinct_names": len(all_names),
        "outputs": len(outputs),
        "invalid_or_escalated": invalid,
        "facts": n_facts,
        "dated_facts": len(dates),
        "dates": sorted({d[3] for d in dates}),
        "dated_fact_rows": dates,
    }


async def extraction() -> None:
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from zerolag_knowledge.db import eval_engine
    from zerolag_knowledge.graph.extract import extract
    from zerolag_knowledge.models import Chunk, Document
    from zerolag_ontology import load_yaml

    base = harness.EVALS_DIR / "corpus1"
    ontology, _ = load_yaml((base / "ontology.yaml").read_text())
    world = yaml.safe_load((Path(harness.__file__).parent / "corpus1" / "world.yaml").read_text())
    cache = [
        json.loads(line)
        for line in (RESULTS / "extractions-corpus1.jsonl").read_text().splitlines()
    ]
    haiku = [c for c in cache if c["model"] == "anthropic/claude-haiku-5-5"]
    out = {
        "anthropic/claude-haiku-5-5": {
            **score_extractions([c["text"] for c in haiku], ontology, world),
            "cost_usd": sum(c["cost_usd"] for c in cache),
            "source": "cached run",
        }
    }
    llm = harness.LLM(token=harness.load_token())
    guard = harness.SpendGuard(llm, 0.25)
    engine = eval_engine()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        rows = (
            await s.execute(
                select(Chunk, Document.title)
                .join(Document, Document.id == Chunk.document_id)
                .where(Document.kb_id == "eval-corpus1", Document.superseded_by.is_(None))
                .order_by(Document.filename, Chunk.ordinal)
            )
        ).all()
    await engine.dispose()
    sem = asyncio.Semaphore(4)
    texts: list[str] = []
    stats = {"escalated": 0, "failed": 0, "cost": 0.0}
    started = time.perf_counter()

    async def one(chunk, title):
        async with sem:
            e = await extract(
                chunk, ontology, llm=guard, model="openai/gpt-6-luna", doc_title=title
            )
        stats["cost"] += e.cost_usd
        stats["escalated"] += e.escalated
        stats["failed"] += e.failed
        return e

    exts = await asyncio.gather(*(one(c, t) for c, t in rows))
    # Re-score from the structured result: rebuild a reply text the scorer can parse.
    for e in exts:
        texts.append(
            json.dumps(
                {
                    "mentions": [
                        {"type": m.type, "name": m.name, "attributes": m.attributes, "span": m.span}
                        for m in e.mentions
                    ],
                    "facts": [
                        {
                            "relation": f.relation,
                            "source": f.source_name,
                            "target": f.target_name,
                            "effective_date": f.effective_date,
                        }
                        for f in e.facts
                    ],
                }
            )
        )
    sc = score_extractions(texts, ontology, world)
    sc.update(
        cost_usd=stats["cost"],
        chunks=len(rows),
        escalated=stats["escalated"],
        failed=stats["failed"],
        seconds=round(time.perf_counter() - started, 1),
        source="this run",
    )
    out["openai/gpt-6-luna"] = sc
    await llm.aclose()
    (RESULTS / "bakeoff-extraction.json").write_text(json.dumps(out, indent=2, default=str))
    for m, v in out.items():
        print(m, {k: v[k] for k in v if k != "dated_fact_rows"})


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "answers":
        asyncio.run(answers(*(sys.argv[2:3])))
    elif what == "extraction":
        asyncio.run(extraction())
