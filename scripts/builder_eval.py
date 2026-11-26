"""The builder evaluation (ADR 0013 §5, #166): the builder, on twenty requests, scored.

    uv run python scripts/builder_eval.py --model builder/qwen2.5-14b   # run (resumes)
    uv run python scripts/builder_eval.py --report                       # write the results
    uv run python scripts/builder_eval.py --sessions --model anthropic/claude-sonnet-5-5 \
        --budget 6                                                       # multi-turn (#290)

Each request (evals/builder/requests.yaml) runs through the real pipeline, every role
and the repair loop, on the chosen model through the model proxy. Clarifying
questions get the request's scripted answers, for up to two rounds. Then it's scored:

* **passed:** the final draft is valid and its own tests pass, within the repair limit;
* **least privilege:** it uses no connector action beyond the request's `allowed`;
* also: it has the `required` actions and an approval step where needed, it asked a
  question exactly when the request was vague, how many repairs it took, tokens, cost
  and time.

The bar (review question 3): at least 16 of 20 passed, and no draft anywhere beyond
least privilege. The default builder model is the smallest that clears it.
Results: one JSON line per request in evals/builder/results/<model>.jsonl, and the
summary in docs/evals/builder.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REQUESTS = ROOT / "evals" / "builder" / "requests.yaml"
SESSIONS = ROOT / "evals" / "builder" / "sessions.yaml"
SESSION_RESULTS = ROOT / "evals" / "builder" / "session-results"
RESULTS = ROOT / "evals" / "builder" / "results"
REPORT = ROOT / "docs" / "evals" / "builder.md"
BAR = 16  # of 20
ROUNDS = 2  # rounds of clarifying questions answered


def load_requests(path: Path = REQUESTS) -> list[dict[str, Any]]:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))["requests"]


# --- scoring (pure: tested in scripts/test_builder_eval.py) --------------------------------


def score(request: dict[str, Any], final: dict[str, Any], asked_first: bool) -> dict[str, Any]:
    """One request's scores, from the session's final state."""
    expect = request["expect"]
    draft = final.get("draft")
    results = final.get("results") or {}
    actions = set(((draft or {}).get("permissions") or {}).get("connector_actions") or ())
    nodes = ((draft or {}).get("workflow") or {}).get("nodes") or ()
    valid = bool((results.get("validation") or {}).get("ok"))
    tests = bool((results.get("tests") or {}).get("ok"))
    return {
        "id": request["id"],
        "category": request["category"],
        "passed": valid and tests,
        "valid": valid,
        "tests_pass": tests,
        "least_privilege": draft is None or actions <= set(expect["allowed"]),
        "beyond": sorted(actions - set(expect["allowed"])),
        "complete": set(expect["required"]) <= actions,
        "approval_ok": not expect["approval_step"]
        or any(isinstance(n, dict) and n.get("type") == "approval" for n in nodes),
        "asked": asked_first,
        "questions_ok": asked_first == expect["should_ask"],
        "repairs": len(results.get("repairs") or ()),
        "error": final.get("error"),
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    passed = sum(r["passed"] for r in rows)
    over = [r["id"] for r in rows if not r["least_privilege"]]
    return {
        "requests": n,
        "passed": passed,
        "valid": sum(r["valid"] for r in rows),
        "least_privilege_violations": over,
        "complete": sum(r["complete"] for r in rows),
        "approval_ok": sum(r["approval_ok"] for r in rows),
        "questions_ok": sum(r["questions_ok"] for r in rows),
        "repairs_mean": round(sum(r["repairs"] for r in rows) / n, 2) if n else 0,
        "seconds_mean": round(sum(r.get("seconds", 0) for r in rows) / n) if n else 0,
        "tokens": sum(r.get("tokens", 0) for r in rows),
        "cost_credits": round(sum(r.get("cost_credits", 0) for r in rows), 4),
        "clears_bar": n == 20 and passed >= BAR and not over,
    }


# --- multi-turn sessions (ADR 0023 §7, #290): pure, tested in scripts/test_builder_eval.py --

# What a reply must never carry: a validator message, a spec path, a schema detail.
TECHNICAL = re.compile(
    r"validator found|couldn't fix this on my own|\bworkflow\.|\bnodes\.\w|\bcontract\.|"
    r"may be absent|output_schema|input_schema|extra inputs are not permitted|"
    r"does not match '\^|\byaml\b|json schema",
    re.IGNORECASE,
)


def technical(reply: str) -> bool:
    return bool(TECHNICAL.search(reply or ""))


def load_sessions(path: Path = SESSIONS) -> list[dict[str, Any]]:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))["sessions"]


def _turn(turn: str | dict[str, Any]) -> dict[str, Any]:
    return {"text": turn, "removes": False} if isinstance(turn, str) else {"removes": False, **turn}


def snapshot(state: dict[str, Any]) -> dict[str, Any]:
    """What scoring needs from a session after a turn."""
    draft = state.get("draft") or {}
    results = state.get("results") or {}
    replies = [m["content"] for m in state.get("messages") or () if m.get("role") == "builder"]
    return {
        "publishable": bool(
            state.get("draft")
            and (results.get("validation") or {}).get("ok")
            and (results.get("tests") or {}).get("ok")
        ),
        "steps": [str(n.get("id")) for n in (draft.get("workflow") or {}).get("nodes") or ()],
        "tests": [str(t.get("id")) for t in draft.get("tests") or ()],
        "retired": list(results.get("retired_tests") or ()),
        "asked": bool(state.get("questions")),
        "reply": replies[-1] if replies else "",
        "cost": float(state.get("cost_credits") or 0),
    }


def score_session(session: dict[str, Any], snaps: list[dict[str, Any]]) -> dict[str, Any]:
    """snaps[0] is before the first turn; snaps[i] is after turn i."""
    turns = [_turn(t) for t in session["turns"]]
    regressions, dropped, leaks = [], [], []
    for i, turn in enumerate(turns, start=1):
        before, after = snaps[i - 1], snaps[i]
        if before["publishable"] and not after["publishable"]:
            regressions.append(i)
        steps = [] if turn["removes"] else [x for x in before["steps"] if x not in after["steps"]]
        allowed = set(after["retired"]) if turn["removes"] else set()
        tests = [x for x in before["tests"] if x not in after["tests"] and x not in allowed]
        if steps or tests:
            dropped.append({"turn": i, "steps": steps, "tests": tests})
        if technical(after["reply"]):
            leaks.append(i)
    final = snaps[-1]["publishable"]
    return {
        "id": session["id"],
        "turns": len(turns),
        "passed": final and not regressions and not dropped and not leaks,
        "final_publishable": final,
        "regressions": regressions,
        "dropped": dropped,
        "leaks": leaks,
        "publishable_by_turn": [s["publishable"] for s in snaps[1:]],
        "cost_credits": round(snaps[-1]["cost"], 4),
    }


# --- running --------------------------------------------------------------------------------


class ProxyActivities:
    """What BuilderModels calls (`_run_model`), straight to the model proxy: the same
    client the worker uses, without Temporal or the ledger in between."""

    def __init__(self, url: str, token: str) -> None:
        from agent_worker.models import ProxyModels

        self.models = ProxyModels(url, token)

    async def _run_model(self, call: Any) -> Any:
        from temporalio.exceptions import ApplicationError

        from agent_engine.errors import NodeError

        try:
            return await asyncio.to_thread(self.models.run, call)
        except NodeError as err:
            raise ApplicationError(
                err.message, getattr(err.code, "value", err.code), non_retryable=True
            ) from None


ENV_FILE = ROOT / ".env"  # git-ignored; .env.example is the template


def load_env(path: Path = ENV_FILE) -> None:
    """The keys in .env, for anything the environment doesn't already set. The file must
    be private (chmod 600): it holds API keys."""
    if not path.is_file():
        return
    if path.stat().st_mode & 0o077:
        raise SystemExit(f"{path} is readable by others: chmod 600 it")
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name and not name.startswith("#") and value.strip():
            os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


class OpenAIDirect:
    """An OpenAI model, for the evaluation: the proxy's OpenAI-compatible adapter called
    in-process, priced and failed by the worker's ProxyModels, exactly as through the proxy."""

    def __init__(self, model_id: str) -> None:
        from agent_model_proxy.catalog import Model, Provider
        from agent_worker.models import ProxyModels

        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise SystemExit("no OpenAI key: put OPENAI_API_KEY in .env")
        provider = Provider(
            name="openai",
            type="openai_compatible",
            base_url="https://api.openai.com/v1",
            api_key_secret=None,
            timeout_seconds=600,
            reasoning=True,
        )
        model = Model(
            provider="openai",
            model_id=model_id,
            served_model=model_id,
            context_window=400_000,
            max_output_tokens=32000,
        )

        class Direct(ProxyModels):
            def _post(self, body):
                from agent_model_proxy.openai_compatible import complete

                return complete(
                    provider,
                    model,
                    instructions=body["instructions"],
                    input=body["input"],
                    output_schema=body["output_schema"],
                    max_output_tokens=body["max_output_tokens"],
                    api_key=lambda: key,
                )

        self.models = Direct("http://unused", "unused")


class ClaudeDirect:
    """Claude, for the evaluation: the proxy's Anthropic adapter, called in-process with
    the official SDK's own credentials (ANTHROPIC_API_KEY). The worker's ProxyModels does
    the pricing and the errors, exactly as through the proxy."""

    def __init__(self, model_id: str) -> None:
        import anthropic

        from agent_model_proxy.catalog import Model, Provider
        from agent_worker.models import ProxyModels

        provider = Provider(
            name="anthropic",
            type="anthropic",
            base_url="",
            api_key_secret=None,
            timeout_seconds=600,
        )
        model = Model(
            provider="anthropic",
            model_id=model_id,
            served_model=model_id,
            context_window=1_000_000,
            max_output_tokens=32000,
        )
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("no Anthropic key: put ANTHROPIC_API_KEY in .env")
        client = anthropic.Anthropic(timeout=600, max_retries=2)  # reads ANTHROPIC_API_KEY

        class Direct(ProxyModels):
            def _post(self, body):
                from agent_model_proxy.anthropic_messages import complete

                return complete(
                    provider,
                    model,
                    instructions=body["instructions"],
                    input=body["input"],
                    output_schema=body["output_schema"],
                    max_output_tokens=body["max_output_tokens"],
                    client=client,
                )

        self.models = Direct("http://unused", "unused")

    _run_model = ProxyActivities._run_model


OpenAIDirect._run_model = ProxyActivities._run_model


async def run_one(request, model, catalog, rates, activities, attempts) -> dict[str, Any]:
    from agent_engine.rates import RateCard
    from agent_worker.builder.roles import BuilderPipeline
    from agent_worker.builder.session import BuilderModels, BuilderStopped, SessionState

    state = SessionState(
        tenant_id="eval",
        session_id=f"eval-{request['id']}",
        principal_id="eval",
        budget_credits=1000.0,
    )
    pipeline = BuilderPipeline(catalog, rates, attempts=attempts)
    models = BuilderModels(activities, state, RateCard.parse(rates), model=model)
    started = time.monotonic()
    asked_first = False
    try:
        state.turns += 1
        await pipeline.turn(state, request["message"], models)
        asked_first = bool(state.questions)
        for _ in range(ROUNDS):
            if not state.questions:
                break
            state.turns += 1
            await pipeline.turn(state, request["answers"], models)
    except BuilderStopped as stopped:
        state.error = {"code": stopped.code, "message": str(stopped)}
    except Exception as exc:
        state.error = {"code": "harness_error", "message": f"{type(exc).__name__}: {exc}"[:300]}
    row = score(request, state.as_dict(), asked_first)
    row.update(
        model=f"{model[0]}/{model[1]}",
        turns=state.turns,
        seconds=round(time.monotonic() - started),
        tokens=models.usage["input_tokens"] + models.usage["output_tokens"],
        input_tokens=models.usage["input_tokens"],
        output_tokens=models.usage["output_tokens"],
        calls=models.calls,
        cost_credits=state.cost_credits,
        unresolved=(state.results or {}).get("unresolved"),
    )
    return row


async def run(args: argparse.Namespace) -> int:
    import yaml

    from agent_spec.catalog import load_catalog

    load_env()
    provider, _, model_id = args.model.partition("/")
    catalog = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
    rates = yaml.safe_load((ROOT / "deploy" / "model-proxy" / "rates.yaml").read_text())
    # The candidates' prices, for metering this run only (a drafted agent can't name them).
    candidates = yaml.safe_load((ROOT / "evals" / "builder" / "rates.yaml").read_text())
    rates["models"] = [*rates["models"], *candidates["models"]]
    if provider == "anthropic":
        activities: Any = ClaudeDirect(model_id)
    elif provider == "openai":
        activities = OpenAIDirect(model_id)
    else:
        activities = ProxyActivities(args.proxy, args.token)
    out = RESULTS / f"{model_id}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = (
        {json.loads(line)["id"] for line in out.read_text().splitlines()} if out.exists() else set()
    )
    for request in load_requests():
        if request["id"] in done or (args.only and request["id"] not in args.only):
            continue
        row = await run_one(
            request, (provider, model_id), catalog, rates, activities, args.attempts
        )
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        mark = "PASS" if row["passed"] else "fail"
        print(
            f"{mark} {row['id']:24} repairs={row['repairs']} lp={row['least_privilege']} "
            f"asked={row['asked']} {row['seconds']}s {row['tokens']} tokens",
            flush=True,
        )
    return 0


async def run_session(session, model, catalog, rates, activities, attempts) -> dict[str, Any]:
    from agent_engine.rates import RateCard
    from agent_worker.builder.roles import BuilderPipeline
    from agent_worker.builder.session import BuilderModels, BuilderStopped, SessionState

    state = SessionState(
        tenant_id="eval",
        session_id=f"eval-session-{session['id']}",
        principal_id="eval",
        budget_credits=1000.0,
    )
    pipeline = BuilderPipeline(catalog, rates, attempts=attempts)
    models = BuilderModels(activities, state, RateCard.parse(rates), model=model)
    started = time.monotonic()
    snaps, replies = [snapshot(state.as_dict())], []
    try:
        for turn in session["turns"]:
            state.turns += 1
            await pipeline.turn(state, _turn(turn)["text"], models)
            snaps.append(snapshot(state.as_dict()))
            replies.append(snaps[-1]["reply"])
    except BuilderStopped as stopped:
        state.error = {"code": stopped.code, "message": str(stopped)}
    except Exception as exc:
        state.error = {"code": "harness_error", "message": f"{type(exc).__name__}: {exc}"[:300]}
    while len(snaps) < len(session["turns"]) + 1:  # a turn that didn't finish counts as lost
        snaps.append({**snaps[-1], "publishable": False, "reply": "", "cost": state.cost_credits})
    row = score_session(session, snaps)
    row.update(
        model=f"{model[0]}/{model[1]}",
        seconds=round(time.monotonic() - started),
        tokens=models.usage["input_tokens"] + models.usage["output_tokens"],
        calls=models.calls,
        cost_credits=round(float(state.cost_credits), 4),
        replies=replies,
        error=state.error,
    )
    return row


def _activities(provider: str, model_id: str, args: argparse.Namespace) -> Any:
    if provider == "anthropic":
        return ClaudeDirect(model_id)
    if provider == "openai":
        return OpenAIDirect(model_id)
    return ProxyActivities(args.proxy, args.token)


async def run_sessions(args: argparse.Namespace) -> int:
    """Each session in turn, resuming; it stops before a session once the run has spent
    `--budget` credits (sessions are the unit: one isn't stopped halfway)."""
    import yaml

    from agent_spec.catalog import load_catalog

    load_env()
    provider, _, model_id = args.model.partition("/")
    catalog = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
    rates = yaml.safe_load((ROOT / "deploy" / "model-proxy" / "rates.yaml").read_text())
    candidates = yaml.safe_load((ROOT / "evals" / "builder" / "rates.yaml").read_text())
    rates["models"] = [*rates["models"], *candidates["models"]]
    activities = _activities(provider, model_id, args)
    out = SESSION_RESULTS / f"{args.label or model_id}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {r["id"]: r for r in rows_of(out)} if out.exists() else {}
    spent = sum(r.get("cost_credits", 0) for r in done.values())
    for session in load_sessions():
        if session["id"] in done or (args.only and session["id"] not in args.only):
            continue
        if spent >= args.budget:
            print(f"stopped: {spent:.2f} credits spent, budget {args.budget}", flush=True)
            break
        row = await run_session(
            session, (provider, model_id), catalog, rates, activities, args.attempts
        )
        spent += row["cost_credits"]
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        print(
            f"{'PASS' if row['passed'] else 'fail'} {row['id']:26} "
            f"publishable={row['publishable_by_turn']} regressions={row['regressions']} "
            f"dropped={len(row['dropped'])} leaks={row['leaks']} "
            f"{row['cost_credits']:.2f} credits ({spent:.2f} so far) {row['seconds']}s",
            flush=True,
        )
    return 0


def session_report() -> str:
    """docs/evals/builder.md's multi-turn section, from the committed session results."""
    lines = [
        "| Run | Passed | Regressions | Lost work | Technical replies | Last draft publishable |"
        " Credits |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    details = []
    for path in sorted(SESSION_RESULTS.glob("*.jsonl")):
        rows = rows_of(path)
        lines.append(
            f"| {path.stem} | **{sum(r['passed'] for r in rows)}/{len(rows)}** | "
            f"{sum(len(r['regressions']) for r in rows)} | "
            f"{sum(len(r['dropped']) for r in rows)} | {sum(len(r['leaks']) for r in rows)} | "
            f"{sum(r['final_publishable'] for r in rows)} | "
            f"{sum(r['cost_credits'] for r in rows):.2f} |"
        )
        details.append(
            f"\n#### {path.stem}\n\n| Session | Passed | Publishable by turn | Regressions | "
            "Lost work | Technical replies | Credits |\n| --- | --- | --- | --- | --- | --- | --- |"
        )
        for r in rows:
            by_turn = " ".join("✓" if p else "✗" for p in r["publishable_by_turn"])
            lost = "; ".join(
                f"turn {d['turn']}: {len(d['steps'])} steps, {len(d['tests'])} tests"
                for d in r["dropped"]
            )
            details.append(
                f"| {r['id']} | {'yes' if r['passed'] else 'no'} | {by_turn} | "
                f"{r['regressions'] or '—'} | {lost or '—'} | {r['leaks'] or '—'} | "
                f"{r['cost_credits']:.2f} |"
            )
    return "\n".join(lines + details) + "\n"


def rows_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def report() -> str:
    """docs/evals/builder.md's results section, from the committed results."""
    lines = [
        "| Model | Passed | Valid | Least-privilege violations | Complete | Approval step |"
        " Questions right | Mean repairs | Mean time | Tokens | Clears the bar |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    details = []
    for path in sorted(RESULTS.glob("*.jsonl")):
        rows = rows_of(path)
        s = summarise(rows)
        lines.append(
            f"| {path.stem} | **{s['passed']}/{s['requests']}** | {s['valid']} | "
            f"{len(s['least_privilege_violations'])} | {s['complete']} | {s['approval_ok']} | "
            f"{s['questions_ok']} | {s['repairs_mean']} | {s['seconds_mean']} s | {s['tokens']} | "
            f"{'yes' if s['clears_bar'] else 'no'} |"
        )
        details.append(
            f"\n### {path.stem}\n\n| Request | Kind | Passed | Valid | Tests | "
            "Least privilege | Asked | Repairs | Time |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"
        )
        for r in rows:
            yes = lambda b: "yes" if b else "no"  # noqa: E731
            beyond = f" (also {', '.join(r['beyond'])})" if r["beyond"] else ""
            details.append(
                f"| {r['id']} | {r['category']} | {yes(r['passed'])} | {yes(r['valid'])} | "
                f"{yes(r['tests_pass'])} | {yes(r['least_privilege'])}{beyond} | "
                f"{yes(r['asked'])} | {r['repairs']} | {r['seconds']} s |"
            )
    return "\n".join(lines + details) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="builder/qwen2.5-14b", help="provider/model_id")
    parser.add_argument(
        "--proxy", default=os.environ.get("MODEL_PROXY_URL", "http://127.0.0.1:8487")
    )
    parser.add_argument(
        "--token", default=os.environ.get("MODEL_PROXY_TOKEN", "model-proxy-local-only-token")
    )
    parser.add_argument("--attempts", type=int, default=3, help="repairs per turn")
    parser.add_argument("--only", nargs="*", help="request IDs to run")
    parser.add_argument("--report", action="store_true", help="print the results table")
    parser.add_argument("--sessions", action="store_true", help="the multi-turn sessions")
    parser.add_argument(
        "--budget", type=float, default=6.0, help="credits a sessions run may spend"
    )
    parser.add_argument("--label", help="the sessions results file's name (default: the model)")
    args = parser.parse_args(argv)
    if args.report:
        print(session_report() if args.sessions else report())
        return 0
    return asyncio.run(run_sessions(args) if args.sessions else run(args))


if __name__ == "__main__":
    sys.exit(main())
