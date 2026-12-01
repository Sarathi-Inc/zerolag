from pydantic_settings import BaseSettings, SettingsConfigDict


class KnowledgeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ZEROLAG_KNOWLEDGE_", extra="ignore")

    database_url: str = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag"
    # Evals run here, never on the dev database (`zerolag`).
    eval_database_url: str = (
        "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_knowledge_eval"
    )
    gateway_url: str = "http://localhost:8000/gateway"
    gateway_token: str = ""
    embed_model: str = ""
    rerank_model: str = ""
    context_tokens: int = 3000
    # Where Docling, RapidOCR and fastembed keep downloaded models (downloaded once).
    model_cache_dir: str = "~/.cache/zerolag/docling"
    embed_model_name: str = "nomic-ai/nomic-embed-text-v1.5"
    chunk_tokens: int = 600

    # Per-stage defaults, chosen from the bake-off in evals/BASELINE.md.
    answer_model: str = "openai/gpt-6.2-sol"
    grader_model: str = "anthropic/claude-haiku-5-5"
    extract_model: str = "anthropic/claude-haiku-5-5"
    escalate_model: str = "anthropic/claude-sonnet-5-5"
    retrieval_mode: str = "text"  # the graph did not clear the bar (BASELINE.md)
    # Fallback cross-encoder floor, used only when a knowledge base has none of its own. Each
    # knowledge base calibrates its floor from off-topic probes (retrieve/floor.py); this global
    # value was fitted on corpus 1 and never fires on real documents (corpus 2 scores 2 to 9).
    relevance_floor: float = -3.0
    # Second-pass retrieval for multi-step questions (retrieve/two_pass.py).
    # Off: it did not improve corpus-1 multihop (BASELINE.md, Plan 2 Task 2). Set
    # ZEROLAG_KNOWLEDGE_TWO_PASS=true to turn it on.
    two_pass: bool = False
    # Dated content (retrieve/dated.py): add the dated chunks a price question needs, newer
    # first, and tag passages "(dated YYYY-MM-DD)". Plan 2 Task 3.
    dated: bool = True
