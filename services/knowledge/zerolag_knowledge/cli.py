"""`zk`: ingest, ask and eval from the command line."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.db import EvalDatabaseError, create_schema, make_engine
from zerolag_knowledge.models import Document, KnowledgeBase


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="zk")
    sub = p.add_subparsers(dest="cmd", required=True)
    ing = sub.add_parser(
        "ingest",
        help=(
            "ingest files into a knowledge base (the knowledge base is created under the "
            'account "eval" in the dev database)'
        ),
    )
    ing.add_argument("kb")
    ing.add_argument("files", nargs="+")
    ask = sub.add_parser("ask", help="ask a question")
    ask.add_argument("kb")
    ask.add_argument("question")
    ask.add_argument("--docs", default="", help="comma-separated document ids (default: all)")
    ask.add_argument("--model", default=None)
    ev = sub.add_parser("eval", help="run the evaluation harness")
    ev.add_argument("--corpus", choices=["corpus1", "corpus2", "corpus3"], default="corpus1")
    ev.add_argument("--mode", choices=["text", "graph"], default=KnowledgeSettings().retrieval_mode)
    ev.add_argument("--grader-model", default=None, help="grader model")
    ev.add_argument("--answer-model", default=None)
    ev.add_argument("--floor", type=float, default=None)
    ev.add_argument("--limit", type=int, default=None)
    ev.add_argument(
        "--compare",
        metavar="BASELINE_JSON",
        default=None,
        help="fail (exit 1) when a headline metric is more than 2 points worse than this results file",
    )
    return p


async def _ingest(args) -> None:
    from zerolag_knowledge.evals.harness import ensure_kb
    from zerolag_knowledge.ingest import FastEmbedder, ingest

    engine = make_engine()
    await create_schema(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    await ensure_kb(maker, args.kb, args.kb)
    embedder = FastEmbedder()
    async with maker() as s:
        for f in args.files:
            doc = await ingest(s, args.kb, f, embedder=embedder)
            print(f"{doc.filename}: {doc.status} {doc.error or ''}".rstrip())
    await engine.dispose()


async def _ask(args) -> None:
    from zerolag_knowledge.answer import answer, retrieve_context
    from zerolag_knowledge.evals.harness import ANSWER_MODEL, DEFAULT_FLOOR, load_token
    from zerolag_knowledge.ingest import FastEmbedder
    from zerolag_knowledge.llm import LLM
    from zerolag_knowledge.retrieve import FastReranker
    from zerolag_knowledge.retrieve.floor import effective_floor
    from zerolag_knowledge.scope import Scope

    engine = make_engine()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    llm = LLM(token=load_token())
    async with maker() as s:
        kb = await s.get(KnowledgeBase, args.kb)
        kb_floor = kb.relevance_floor if kb else None
        ids = [i for i in args.docs.split(",") if i]
        if not ids:
            ids = list(
                await s.scalars(
                    select(Document.id).where(
                        Document.kb_id == args.kb,
                        Document.status == "indexed",
                        Document.superseded_by.is_(None),
                    )
                )
            )
        ret = await retrieve_context(
            s,
            Scope.of(ids),
            args.question,
            embedder=FastEmbedder(),
            reranker=FastReranker(),
            budget_tokens=KnowledgeSettings().context_tokens,
            floor=effective_floor(kb_floor, DEFAULT_FLOOR),
            two_pass=KnowledgeSettings().two_pass,
        )
    ans = await answer(
        args.question,
        ret.context,
        llm=llm,
        model=args.model or ANSWER_MODEL,
        floor=DEFAULT_FLOOR,
        kb_floor=kb_floor,
        best_score=ret.best_score,
    )
    print(ans.text)
    for n in ans.citations:
        p = ret.context.passages[n - 1]
        print(f"  [{n}] {p.doc_title}" + (f", {p.unit_label}" if p.unit_label else ""))
    print(f"(retrieval {ret.latency_ms:.0f} ms, cost ${ans.cost_usd:.5f})")
    await llm.aclose()
    await engine.dispose()


async def _eval(args) -> int:
    from zerolag_knowledge.evals import harness

    kwargs = {}
    if args.answer_model:
        kwargs["answer_model"] = args.answer_model
    if args.grader_model:
        kwargs["grader_model"] = args.grader_model
    if args.floor is not None:
        kwargs["floor"] = args.floor
    try:
        report = await harness.run_eval(args.corpus, args.mode, limit=args.limit, **kwargs)
    except EvalDatabaseError as e:
        print(e, file=sys.stderr)
        return 1
    path = harness.write_results(report)
    print(harness.format_table(report))
    print(f"results: {path}")
    if args.compare:
        baseline = json.loads(Path(args.compare).read_text())
        rows = harness.compare_reports(report, baseline)
        print(harness.format_comparison(rows))
        if not all(r[4] for r in rows):
            print("A headline metric is more than 2 points worse than the baseline.")
            return 1
        print("No headline metric dropped more than 2 points.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    code = asyncio.run({"ingest": _ingest, "ask": _ask, "eval": _eval}[args.cmd](args))
    return code or 0


if __name__ == "__main__":
    sys.exit(main())
