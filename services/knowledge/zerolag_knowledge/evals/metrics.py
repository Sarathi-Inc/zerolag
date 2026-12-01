"""Quality metrics: pure functions over answers and retrieved passages."""

import re
import statistics
from collections import defaultdict

from zerolag_knowledge.answer import REFUSAL

Unit = tuple[str, str | None]  # (document filename, unit label)


def normalise(text: str) -> str:
    t = text.lower().replace("’", "'")
    t = re.sub(r"₹|\binr\b|\brs\.?(?=\s*\d)", " ", t)
    t = re.sub(r"(?<=\d),(?=\d)", "", t)  # 1,380 -> 1380; 86,00,000 -> 8600000
    t = re.sub(r"(\d)\s*(lakhs?|lacs?)\b", r"\1 lakh", t)
    t = re.sub(r"\blakhs?\b|\blacs?\b", "lakh", t)
    return re.sub(r"\s+", " ", t).strip()


def _contains(answer_norm: str, accept: str) -> bool:
    a = normalise(accept)
    if not a:
        return False
    return re.search(r"(?<![\w.])" + re.escape(a) + r"(?![\w]|\.\d)", answer_norm) is not None


def is_refusal(answer: str) -> bool:
    return normalise(answer).rstrip(".") == normalise(REFUSAL).rstrip(".")


def answer_correct(answer: str, accept: list[str], qtype: str = "lookup") -> bool:
    """Unanswerable: exactly the refusal. Contradiction: every accept string. Else: any."""
    if qtype == "unanswerable":
        return is_refusal(answer)
    if not accept:
        return False
    norm = normalise(answer)
    hits = [_contains(norm, a) for a in accept]
    return all(hits) if qtype == "contradiction" else any(hits)


def hit_at_k(retrieved: list[Unit], sources: list[Unit], k: int) -> bool | None:
    """True when every source unit is among the first k retrieved. None without sources."""
    if not sources:
        return None
    top = set(retrieved[:k])
    return all(s in top for s in sources)


def citation_precision(cited: list[Unit], sources: list[Unit]) -> float | None:
    """Share of cited units that are source units. None when nothing was cited."""
    if not cited:
        return None
    src = set(sources)
    return sum(1 for c in cited if c in src) / len(cited)


def wrong_document(cited: list[Unit], sources: list[Unit]) -> bool | None:
    """True when citations exist and none points at a source document."""
    if not cited or not sources:
        return None
    files = {f for f, _ in sources}
    return all(f not in files for f, _ in cited)


def refusal_correct(answer: str, qtype: str) -> bool:
    """Refused exactly when the question is unanswerable."""
    return is_refusal(answer) == (qtype == "unanswerable")


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 4) if xs else None


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, round(p / 100 * (len(s) - 1)))]


def _group(rows: list[dict]) -> dict:
    def pick(key, rows=rows):
        return [float(r[key]) for r in rows if r.get(key) is not None]

    answerable = [r for r in rows if r["type"] != "unanswerable"]
    return {
        "n": len(rows),
        "accuracy": _mean(pick("correct")),
        "citation_precision": _mean(pick("citation_precision", answerable)),
        "refusal_correct": _mean(pick("refusal_correct")),
        "hit_at_5": _mean(pick("hit_at_5")),
        "hit_at_ctx": _mean(pick("hit_at_ctx")),
        "wrong_doc_rate": _mean(pick("wrong_document")),
        "cost_usd": round(sum(r.get("cost_usd", 0.0) for r in rows), 6),
    }


def summarise(results: list[dict]) -> dict:
    """Per question type plus `all`; latency percentiles are over retrieval time."""
    by_type: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by_type[r["type"]].append(r)
    out = {t: _group(rows) for t, rows in sorted(by_type.items())}
    out["all"] = _group(results)
    lat = [r["retrieval_ms"] for r in results if r.get("retrieval_ms") is not None]
    out["latency_ms"] = {
        "p50": percentile(lat, 50),
        "p95": percentile(lat, 95),
        "mean": round(statistics.fmean(lat), 1) if lat else None,
    }
    return out
