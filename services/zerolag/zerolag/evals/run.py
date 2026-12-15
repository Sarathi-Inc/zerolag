"""Run the builder eval suite against a real model: `python -m zerolag.evals.run --help`.

Real model calls (about $1 a run). It uses its own database (ZEROLAG_EVAL_DATABASE_URL,
default `zerolag_eval`), drops and recreates its tables, and refuses the dev database.

Exit codes: 0 the run met the pass bar, 1 it didn't, 2 it stopped before running any case
(unknown or restricted model, unknown case id, or the dev database).
"""

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.app import create_app
from zerolag.config import Settings
from zerolag.db import Base, import_all_models
from zerolag.evals.cache import (
    case_key,
    failed_ids,
    load_passes,
    save_passes,
    slug,
    source_fingerprint,
)
from zerolag.evals.cases import EvalCase, load_cases
from zerolag.evals.driver import check_eval_url, run_case
from zerolag.evals.scoring import Outcome, score, summarize
from zerolag.generate.build import stop_builds
from zerolag.knowledge.models import KnowledgeServiceBase
from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.routing import resolve_model_name
from zerolag_knowledge.db import create_schema

SERVICE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = SERVICE_ROOT / "evals" / "builder_cases.yaml"
RESULTS_DIR = SERVICE_ROOT / "evals" / "results"
PASS_CACHE = RESULTS_DIR / "pass-cache.json"
DEFAULT_EVAL_URL = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_eval"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m zerolag.evals.run",
        description="Run the builder eval cases against a real model (costs money). "
        "Exit codes: 0 passed the bar, 1 below the bar, 2 stopped before any case ran "
        "(unknown or restricted model, unknown case id, or the dev database).",
    )
    p.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="case file (YAML)")
    p.add_argument("--only", default="", help="comma-separated case ids to run")
    p.add_argument("--model", default=None, help="builder model id (default: the configured one)")
    p.add_argument("--build", action="store_true", help="also build the cases marked build: true")
    p.add_argument("--concurrency", type=int, default=4, help="cases run at once (default 4)")
    p.add_argument(
        "--rerun-failed",
        action="store_true",
        help="run only the cases that failed in this model's latest results",
    )
    p.add_argument(
        "--no-cache",
        action="store_true",
        help="run every case, even ones that passed with unchanged inputs",
    )
    return p.parse_args(argv)


def updated_passes(
    passes: set[str],
    ran: list[EvalCase],
    failures: dict[str, list[str]],
    model: str,
    build: bool,
    fingerprint: str,
) -> set[str]:
    """The cache after a run: a case that passed is added, one that failed is removed, so a
    pass is reused only while it is the latest result for those inputs."""
    out = set(passes)
    for c in ran:
        key = case_key(c, model, build, fingerprint)
        if failures[c.id]:
            out.discard(key)
        else:
            out.add(key)
    return out


def split_cached(
    cases: list[EvalCase],
    model: str,
    build: bool,
    fingerprint: str,
    passes: set[str],
    use_cache: bool = True,
) -> tuple[list[EvalCase], list[EvalCase]]:
    """(cases to run, cases skipped because they passed with these exact inputs)."""
    if not use_cache:
        return list(cases), []
    to_run = [c for c in cases if case_key(c, model, build, fingerprint) not in passes]
    cached = [c for c in cases if case_key(c, model, build, fingerprint) in passes]
    return to_run, cached


def model_refusal(catalog: Catalog, name: str) -> str | None:
    """The catalog's own sentence for a model Zerolag won't run, or None if it's usable."""
    model = resolve_model_name(catalog, name)
    if model is None:
        return f"Model '{name}' is not available on Zerolag"
    if not model.enabled:
        return f"Model '{name}' is restricted on Zerolag"
    return None


class SetupError(Exception):
    """A refusal before any case runs (exit code 2)."""


def select_cases(cases: list[EvalCase], only: str) -> list[EvalCase]:
    wanted = [i.strip() for i in only.split(",") if i.strip()]
    if not wanted:
        return cases
    unknown = sorted(set(wanted) - {c.id for c in cases})
    if unknown:
        raise SetupError(f"unknown case id: {', '.join(unknown)}")
    return [c for c in cases if c.id in wanted]


async def prepare_database(url: str) -> None:
    """Create the eval database if it's missing, then a clean schema. The schemas are dropped
    whole, not table by table: `drop_all` drops constraints by name, and an eval database made
    before a migration may not have them. Refuses any database not named `zerolag_eval…`."""
    check_eval_url(url)
    parsed = make_url(url)
    name = parsed.database
    admin = create_async_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            found = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
            )
            if not found:
                await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()
    import_all_models()
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS knowledge CASCADE"))
            await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))  # memory columns
            await conn.run_sync(Base.metadata.create_all)
        # the knowledge tables, empty (the builder's list_knowledge reads them)
        await create_schema(engine)
        async with engine.begin() as conn:
            await conn.run_sync(KnowledgeServiceBase.metadata.create_all)
    finally:
        await engine.dispose()


def _outcome_json(o: Outcome) -> dict[str, Any]:
    d = dataclasses.asdict(o)
    d["prd"] = o.prd.model_dump(mode="json") if o.prd else None
    d["cost_usd"] = str(o.cost_usd)
    return d


def report_line(case: EvalCase, fails: list[str]) -> str:
    return f"PASS {case.id}" if not fails else f"FAIL {case.id}: {'; '.join(fails)}"


async def run(args: argparse.Namespace) -> int:
    base = Settings()
    model = args.model or base.builder_model
    refusal = model_refusal(Catalog.load(base.models_config), model)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    try:
        cases = select_cases(load_cases(args.cases), args.only)
    except SetupError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.rerun_failed:
        try:
            failed = set(failed_ids(RESULTS_DIR, model))
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        cases = [c for c in cases if c.id in failed]
    fingerprint = source_fingerprint(args.build)
    passes = load_passes(PASS_CACHE)
    to_run, cached = split_cached(
        cases, model, args.build, fingerprint, passes, use_cache=not args.no_cache
    )
    url = os.environ.get("ZEROLAG_EVAL_DATABASE_URL", DEFAULT_EVAL_URL)
    try:
        check_eval_url(url)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    outcomes: list[Outcome] = []
    if to_run:
        await prepare_database(url)
        app = create_app(Settings(database_url=url, builder_model=model), upstream=None)
        gate = asyncio.Semaphore(max(1, args.concurrency))

        async def one(case: EvalCase) -> Outcome:
            async with gate:
                return await run_case(app, case, args.build)

        try:
            outcomes = list(await asyncio.gather(*(one(c) for c in to_run)))
        finally:
            await stop_builds()
            await app.state.engine.dispose()
            await app.state.upstream.aclose()

    ran = {c.id: (o, score(c, o, built=args.build)) for c, o in zip(to_run, outcomes, strict=True)}
    cached_ids = {c.id for c in cached}
    results = [(c, [] if c.id in cached_ids else ran[c.id][1]) for c in cases]
    for c, fails in results:
        print(report_line(c, fails) + (" (cached)" if c.id in cached_ids else ""))
    summary = summarize(results)
    cost = sum((o.cost_usd for o in outcomes), Decimal(0))
    print(
        f"passed {summary.passed}/{summary.total} ({summary.pass_rate:.0%}), "
        f"declines ok: {'yes' if summary.declines_ok else 'no'}, cost ${cost:.4f}, model {model}"
    )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"{stamp}-{slug(model)}.json"
    out.write_text(
        json.dumps(
            {
                "model": model,
                "build": args.build,
                "cost_usd": str(cost),
                "summary": dataclasses.asdict(summary),
                "cases": [
                    {
                        "case": c.model_dump(mode="json"),
                        "cached": c.id in cached_ids,
                        "outcome": None if c.id in cached_ids else _outcome_json(ran[c.id][0]),
                        "failures": fails,
                    }
                    for c, fails in results
                ],
            },
            indent=2,
        )
    )
    print(f"results: {out}")
    passes = updated_passes(
        passes, to_run, {i: f for i, (_, f) in ran.items()}, model, args.build, fingerprint
    )
    save_passes(PASS_CACHE, passes)
    return 0 if summary.ok else 1


def quiet_logs() -> None:
    """Keep the CLI output to the PASS/FAIL lines: httpx logs every request at INFO and a
    built agent's `agent*` loggers print one JSON line per run. Only this CLI is quieted."""
    for name in ("httpx", "httpcore", "agent"):
        logging.getLogger(name).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    quiet_logs()
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
