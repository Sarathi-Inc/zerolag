"""The release gate: one pure function decides whether a proposal meets the release standard
and builds the scorecard the owner sees.

Rules, in order (the first failing one is the proposal's `gate_rule`): core cases the live
version passes (or has no result for) pass every run; no core case fails on both the live version and the candidate (a
warning: the candidate didn't break it, and the improver never sees core cases); it fixes a Learn case; it breaks no Learn or Hidden case; its quality score is not lower;
the scorer agrees with the owner's own ratings; on the cases both versions pass, it costs and
takes no more than 20% over the live version, and over every case no more than twice; it changes only the learned rules; it changes at most `MAX_OPS` rule items
within `MAX_RULES` characters; its rules don't talk about tests or approvals.

Measures compare only entries where both sides have a value (older results carry none), and
missing pools or anchors are reported as not ready for Automatic, never as a failure."""

from dataclasses import dataclass
from statistics import fmean
from typing import Any

from zerolag.generate.rules import MAX_OPS, MAX_RULES
from zerolag.improve.anchors import MIN_AGREEMENT, MIN_ANCHORS
from zerolag.versions.models import CASE_POOLS

RULES = (
    "core",
    "core_live",
    "gain",
    "regression",
    "quality",
    "anchors",
    "cost_time",
    "reach",
    "size",
    "clean",
)
# Failing one of these can't be waived by the owner; the others are warnings they may accept.
BLOCKING_FOR_OWNER = ("core", "regression", "reach", "clean")
RULE_TEXT = {
    "core": "a core test failed",
    "core_live": "a core test fails on the live version too",
    "gain": "it doesn't fix a failing test",
    "regression": "it breaks tests that passed before",
    "quality": "its replies score lower than the live version's",
    "anchors": "the scorer disagrees with your own ratings",
    "cost_time": (
        "it costs or takes over 20% more than the live version on tests both pass, "
        "or over twice as much overall"
    ),
    "reach": "it changes more than the learned rules",
    "size": "it changes too many rules",
    "clean": "a rule talks about tests or approvals",
}
GATE_BLOCKED = "This proposal fails a check that can't be waived: {rule}."
GATE_WARNINGS = "This proposal has warnings: {list}. Approve again to accept them."

MAX_COST_RATIO = 1.2  # cost and time at most 20% over live, on cases both versions pass
MAX_TOTAL_RATIO = 2.0  # and at most twice live over every entry with both measures
READY_CORE = 3  # Automatic needs at least this many core cases,
READY_HIDDEN = 5  # this many hidden ones, and enough anchors


@dataclass
class GateInputs:
    entries: list[dict[str, Any]]  # the improvement run's comparison entries
    ops: list[dict[str, Any]]
    rules_chars: int
    anchors: tuple[int, int] | None  # (agreed, judged)
    same_reach: bool
    rule_problem: str | None


@dataclass
class GateResult:
    passed: bool
    failed_rule: str | None
    warnings: list[str]  # failed rules the owner may accept
    scorecard: dict[str, Any]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _means(entries: list[dict[str, Any]], key: str) -> tuple[float | None, float | None]:
    """Mean live and candidate `key` (Score, Cost, Seconds) over entries that have both."""
    pairs = [
        (lv, cv)
        for e in entries
        if (lv := _num(e.get(f"live{key}"))) is not None
        and (cv := _num(e.get(f"candidate{key}"))) is not None
    ]
    if not pairs:
        return None, None
    return fmean(p[0] for p in pairs), fmean(p[1] for p in pairs)


def _pool(e: dict[str, Any]) -> str:
    pool = e.get("pool")
    return pool if pool in CASE_POOLS else "learn"


def _core_ok(e: dict[str, Any]) -> bool:
    runs = e.get("coreRuns")
    return all(runs) if isinstance(runs, list) and runs else bool(e.get("candidate"))


def _fails_live(e: dict[str, Any]) -> bool:
    """The live version ran this case and failed it (no live result isn't a failure)."""
    return e.get("live") is not None and not e.get("live")


def _broken(e: dict[str, Any]) -> bool:
    if _pool(e) == "core":  # with no live result, a candidate failure blocks
        return not _fails_live(e) and not _core_ok(e)
    return bool(e.get("regression"))


def _round(value: float | None, places: int) -> float | None:
    return None if value is None else round(value, places)


def evaluate_gate(i: GateInputs) -> GateResult:
    entries = i.entries
    by_pool = {p: [e for e in entries if _pool(e) == p] for p in CASE_POOLS}
    core = by_pool["core"]
    live_score, cand_score = _means(entries, "Score")
    # Cost and time compare the cases both versions pass: a case the candidate fixed had a wrong
    # live reply, which is no baseline for the cost of the right one.
    steady = [e for e in entries if e.get("live") and e.get("candidate")]
    live_cost, cand_cost = _means(steady, "Cost")
    live_secs, cand_secs = _means(steady, "Seconds")
    # ...but the fixed cases are bounded too: over every entry, at most `MAX_TOTAL_RATIO` x live.
    all_cost, all_cand_cost = _means(entries, "Cost")
    all_secs, all_cand_secs = _means(entries, "Seconds")
    anchors_ready = i.anchors is not None and i.anchors[1] >= MIN_ANCHORS

    def over(live: float | None, cand: float | None, ratio: float = MAX_COST_RATIO) -> bool:
        return live is not None and cand is not None and cand > ratio * live

    # a core case the candidate broke blocks; one the live version fails as well is a warning
    failing_live = sum(1 for e in core if _fails_live(e) and not _core_ok(e))
    failed = {
        "core": any(_broken(e) for e in core),
        "core_live": failing_live > 0,
        "gain": not any(not e.get("live") and e.get("candidate") for e in by_pool["learn"]),
        "regression": any(e.get("regression") for e in entries if _pool(e) in ("learn", "hidden")),
        "quality": live_score is not None and cand_score is not None and cand_score < live_score,
        "anchors": anchors_ready
        and i.anchors is not None
        and i.anchors[0] / i.anchors[1] < MIN_AGREEMENT,
        "cost_time": over(live_cost, cand_cost)
        or over(live_secs, cand_secs)
        or over(all_cost, all_cand_cost, MAX_TOTAL_RATIO)
        or over(all_secs, all_cand_secs, MAX_TOTAL_RATIO),
        "reach": not i.same_reach,
        "size": len(i.ops) > MAX_OPS or i.rules_chars > MAX_RULES,
        "clean": i.rule_problem is not None,
    }
    failed_rules = [r for r in RULES if failed[r]]
    first = failed_rules[0] if failed_rules else None
    agreed, judged = i.anchors if i.anchors is not None else (0, 0)
    scorecard = {
        "pools": {
            p: {
                "passed": sum(1 for e in es if e.get("candidate")),
                "total": len(es),
                "fixed": sum(1 for e in es if not e.get("live") and e.get("candidate")),
                "broken": sum(1 for e in es if _broken(e)),
            }
            for p, es in by_pool.items()
        },
        "score": {"live": _round(live_score, 2), "candidate": _round(cand_score, 2)},
        "cost": {"live": _round(live_cost, 6), "candidate": _round(cand_cost, 6)},
        "seconds": {"live": _round(live_secs, 2), "candidate": _round(cand_secs, 2)},
        "anchors": {"agreed": agreed, "judged": judged, "ready": anchors_ready},
        "core": {"ready": len(core) >= READY_CORE, "failingLive": failing_live},
        "rules": {"ops": len(i.ops), "chars": i.rules_chars},
        "failedRule": first,
        "failed": failed_rules,
    }
    return GateResult(
        passed=first is None,
        failed_rule=first,
        warnings=[r for r in failed_rules if r not in BLOCKING_FOR_OWNER],
        scorecard=scorecard,
    )


def ready_for_automatic(scorecard: dict[str, Any]) -> bool:
    """Enough proof for Automatic: at least `READY_CORE` core cases, `READY_HIDDEN` hidden
    ones, and enough anchors."""
    pools = scorecard.get("pools") or {}
    return (
        (pools.get("core") or {}).get("total", 0) >= READY_CORE
        and (pools.get("hidden") or {}).get("total", 0) >= READY_HIDDEN
        and bool((scorecard.get("anchors") or {}).get("ready"))
    )


def split_failed(failed: list[str]) -> tuple[list[str], list[str]]:
    """(blocking, warnings): failed rule keys the owner can't waive, and those they may."""
    blocking = [r for r in failed if r in BLOCKING_FOR_OWNER]
    return blocking, [r for r in failed if r in RULE_TEXT and r not in BLOCKING_FOR_OWNER]
