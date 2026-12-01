"""Re-score stored eval results with the current grader, offline (no model calls).

    uv run python -m zerolag_knowledge.evals.rescore evals/baseline-corpus1.json [...]

Only the string-match grader is re-run. A multihop row that a model graded keeps that verdict
unless the string match now passes it too. Rewrites each file in place and prints the change.
"""

import json
import sys
from pathlib import Path

from zerolag_knowledge.evals import metrics
from zerolag_knowledge.evals.harness import EVALS_DIR


def rescore(report: dict) -> dict:
    qs = {
        q["id"]: q
        for q in map(
            json.loads,
            (EVALS_DIR / report["corpus"] / "answers.jsonl").read_text().splitlines(),
        )
    }
    rows = []
    for r in report["results"]:
        q = qs[r["id"]]
        if r.get("error_flag") or "answer" not in r:
            rows.append(r)
            continue
        new = float(metrics.answer_correct(r["answer"], q["accept"], q["type"], q.get("stale")))
        if r.get("graded_by_llm"):
            new = max(new, r["correct"])
        rows.append({**r, "correct": new})
    return {**report, "results": rows, "summary": {**report["summary"], **metrics.summarise(rows)}}


def main(paths: list[str]) -> None:
    for p in paths:
        old = json.loads(Path(p).read_text())
        new = rescore(old)
        Path(p).write_text(json.dumps(new, indent=2) + "\n")
        for t in sorted(new["summary"]):
            a, b = old["summary"].get(t), new["summary"][t]
            if isinstance(b, dict) and "accuracy" in b and a and a["accuracy"] != b["accuracy"]:
                print(f"{p} {t}: accuracy {a['accuracy']} -> {b['accuracy']}")


if __name__ == "__main__":
    main(sys.argv[1:])
