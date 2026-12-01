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


_MARK_NEAR = re.compile(
    r"\b(earlier|previous|previously|prior|formerly|old|older|replaced|replaces|superseded|"
    r"revised|before|updated|instead)\b"
)
_NEAR = 40
# "up from 82.5 lakh", "revised from 82.5 lakh": the stale value directly follows a change verb.
_CHANGED_FROM = re.compile(
    r"\b(up|down|increased|reduced|raised|lowered|revised|changed|moved|rose|fell|dropped|"
    r"rise|drop|increase|decrease)\s+from\s*$"
)
# "from 82.5 lakh to 86 lakh": the stale value sits between "from" and "to".
_FROM_TO_BEFORE = re.compile(r"\bfrom\s*$")
_FROM_TO_AFTER = re.compile(r"^\s*(lakhs?|crores?|%|sq\s*ft|\w+)?\s*to\b")


def _stale_marked(norm: str, stale: str) -> bool:
    """Every occurrence of the stale value sits next to a word saying it was replaced.

    A marker word counts within 40 characters of the value; "was" only when adjacent to it.
    """
    s = normalise(stale)
    found = False
    for m in re.finditer(r"(?<![\w.])" + re.escape(s) + r"(?![\w]|\.\d)", norm):
        found = True
        before, after = norm[max(0, m.start() - _NEAR) : m.start()], norm[m.end() : m.end() + _NEAR]
        near = (
            _MARK_NEAR.search(before)
            or _MARK_NEAR.search(after)
            or _CHANGED_FROM.search(before)
            or (_FROM_TO_BEFORE.search(before) and _FROM_TO_AFTER.match(after))
            or re.search(r"\bwas\s*$", before)
            or re.match(r"\s*(\(|\))?\s*was\b", after)
        )
        if not near:
            return False
    return found


def answer_correct(
    answer: str, accept: list[str], qtype: str = "lookup", stale: list[str] | None = None
) -> bool:
    """Unanswerable: exactly the refusal. Contradiction: every accept string. Else: any.

    Superseded: also wrong when the earlier value is stated without any sign that it was
    replaced (the stale value given as if it were current alongside the new one).
    """
    if qtype == "unanswerable":
        return is_refusal(answer)
    if not accept:
        return False
    norm = normalise(answer)
    hits = [_contains(norm, a) for a in accept]
    ok = all(hits) if qtype == "contradiction" else any(hits)
    if ok and qtype == "superseded" and stale:
        for sv in stale:
            if _contains(norm, sv) and not _stale_marked(norm, sv):
                return False
    return ok


def hit_at_k(retrieved: list[Unit], sources: list[Unit], k: int) -> bool | None:
    """True when every source unit is among the first k retrieved. None without sources."""
    if not sources:
        return None
    top = set(retrieved[:k])
    return all(s in top for s in sources)


def citation_precision(
    cited: list[Unit], sources: list[Unit], *, answered: bool = True
) -> float | None:
    """Share of cited units that are source units.

    An answer given with no valid citation scores 0.0 (it is counted as uncited); None only
    when the question was not answered (refused), so no row is silently dropped.
    """
    if not answered:
        return None
    if not cited:
        return 0.0
    src = set(sources)
    return sum(1 for c in cited if c in src) / len(cited)


def wrong_document(cited: list[Unit], sources: list[Unit], *, answered: bool = True) -> bool | None:
    """True when an answered question's citations do not point at a source document.

    Uncited answers count as not in the sources. None when refused or without sources.
    """
    if not answered or not sources:
        return None
    if not cited:
        return True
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
        # strict: a graph fact passage counts only as its first in-scope source
        "citation_precision_strict": _mean(pick("citation_precision_strict", answerable)),
        "hit_at_ctx_strict": _mean(pick("hit_at_ctx_strict")),
        "wrong_doc_rate": _mean(pick("wrong_document")),
        "uncited": int(sum(r.get("uncited", 0) or 0 for r in rows)),
        "errors": int(sum(r.get("error_flag", 0) or 0 for r in rows)),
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
