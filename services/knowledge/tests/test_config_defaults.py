"""The per-stage defaults chosen by the bake-off (evals/BASELINE.md)."""

from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.evals import harness
from zerolag_knowledge.graph.extract import ESCALATE_MODEL, EXTRACT_MODEL


def test_defaults_match_the_baseline_report(monkeypatch):
    for name in ("ANSWER_MODEL", "EXTRACT_MODEL", "RETRIEVAL_MODE", "CONTEXTUAL_LINE"):
        monkeypatch.delenv(f"ZEROLAG_KNOWLEDGE_{name}", raising=False)
    s = KnowledgeSettings()
    assert s.answer_model == "openai/gpt-6.2-sol"
    assert s.extract_model == "anthropic/claude-haiku-5-5"
    assert s.grader_model == "anthropic/claude-haiku-5-5"
    assert s.retrieval_mode == "text"
    assert s.contextual_line is False
    assert s.relevance_floor == -3.0


def test_other_modules_use_the_same_defaults():
    s = KnowledgeSettings()
    assert harness.ANSWER_MODEL == s.answer_model
    assert harness.DEFAULT_FLOOR == s.relevance_floor
    assert (EXTRACT_MODEL, ESCALATE_MODEL) == (s.extract_model, s.escalate_model)
