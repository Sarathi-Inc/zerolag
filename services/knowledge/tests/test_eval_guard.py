"""The eval tools never touch the dev database, and `zk eval --compare` gates regressions."""

import json

import pytest

from zerolag_knowledge import cli
from zerolag_knowledge.db import EvalDatabaseError, check_eval_url, eval_engine
from zerolag_knowledge.evals import harness

DEV = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag"
EVAL = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_knowledge_eval"


def test_dev_database_is_refused_in_plain_words():
    with pytest.raises(EvalDatabaseError, match="won't run on the dev database"):
        check_eval_url(DEV)
    with pytest.raises(EvalDatabaseError):
        eval_engine(DEV)
    assert check_eval_url(EVAL) == EVAL


def test_default_eval_database_is_not_the_dev_one():
    from zerolag_knowledge.config import KnowledgeSettings

    assert KnowledgeSettings().eval_database_url.endswith("/zerolag_knowledge_eval")


async def test_run_eval_refuses_the_dev_database(monkeypatch):
    monkeypatch.setenv("ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL", DEV)
    with pytest.raises(EvalDatabaseError):
        await harness.run_eval(
            "corpus1", "text", embedder=object(), reranker=object(), llm=object()
        )


def test_cli_eval_prints_the_refusal_and_fails(monkeypatch, capsys):
    monkeypatch.setenv("ZEROLAG_KNOWLEDGE_EVAL_DATABASE_URL", DEV)
    assert cli.main(["eval", "--limit", "1"]) == 1
    assert "dev database" in capsys.readouterr().err


def _report(**over):
    allg = {
        "accuracy": 0.80,
        "citation_precision_strict": 0.90,
        "refusal_correct": 0.95,
        "hit_at_ctx_strict": 0.85,
        "wrong_doc_rate": 0.02,
    }
    allg.update(over)
    return {"summary": {"all": allg}}


def test_compare_passes_within_two_points():
    rows = harness.compare_reports(_report(accuracy=0.785), _report())
    assert all(r[4] for r in rows)


def test_compare_fails_on_a_bigger_drop_and_on_wrong_doc_rise():
    rows = harness.compare_reports(_report(accuracy=0.77), _report())
    assert [r[0] for r in rows if not r[4]] == ["accuracy"]
    rows = harness.compare_reports(_report(wrong_doc_rate=0.05), _report())
    assert [r[0] for r in rows if not r[4]] == ["wrong_doc_rate"]
    # Improvements are fine.
    assert all(r[4] for r in harness.compare_reports(_report(accuracy=0.99), _report()))


def test_format_comparison_is_a_plain_table():
    out = harness.format_comparison(harness.compare_reports(_report(accuracy=0.7), _report()))
    assert "accuracy" in out and "WORSE" in out and "ok" in out


def test_stored_baseline_has_the_headline_metrics():
    base = json.loads((harness.EVALS_DIR / "baseline-corpus1.json").read_text())
    assert len(harness.compare_reports(base, base)) == len(harness.HEADLINE)


def test_url_without_database_falls_back_to_user_and_is_refused():
    with pytest.raises(EvalDatabaseError):
        check_eval_url("postgresql+asyncpg://zerolag:zerolag@localhost:5432/")
