"""knowledge: the Level 4 tables (package and service) in schema `knowledge`

Explicit `create_table`s, not generated from the packages' metadata, so later changes diff
cleanly. `tests/test_knowledge_migration.py` fails when the two drift apart.

Revision ID: 0011
Revises: 0010
"""

import logging

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


LEGACY = "knowledge_legacy_20261202"


def _set_aside_legacy_schema() -> None:
    """A `knowledge` schema that exists before this migration was made by the package's own
    `create_schema` (plan 1 tests and evals ran against the dev database). Alembic did not make
    it, so its tables can't be trusted to match: rename it out of the way, never drop it."""
    bind = op.get_bind()
    exists = bind.execute(
        sa.text("SELECT 1 FROM pg_namespace WHERE nspname = 'knowledge'")
    ).scalar()
    if not exists:
        return
    target = LEGACY
    n = 1
    while bind.execute(
        sa.text("SELECT 1 FROM pg_namespace WHERE nspname = :n"), {"n": target}
    ).scalar():
        n += 1
        target = f"{LEGACY}_{n}"
    op.execute(f"ALTER SCHEMA knowledge RENAME TO {target}")
    logging.getLogger("alembic.runtime.migration").warning(
        "Schema 'knowledge' already existed; renamed it to '%s' (nothing was dropped).", target
    )


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    _set_aside_legacy_schema()
    op.execute("CREATE SCHEMA knowledge")
    op.create_table(
        "entities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("norm_name", sa.String(), nullable=False),
        sa.Column("aliases", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("place", sa.String()),
        sa.Column("parent", sa.String()),
        sa.Column("is_value", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("embedding", Vector(768)),
        schema="knowledge",
    )
    op.create_index(
        "ix_entities_embedding",
        "entities",
        ["embedding"],
        schema="knowledge",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_entities_lookup", "entities", ["account_id", "type", "norm_name"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_entities_account_id", "entities", ["account_id"], schema="knowledge"
    )
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("level", sa.String(), nullable=False),
        sa.Column("agent_id", sa.String()),
        sa.Column("relevance_floor", sa.Float()),
        sa.CheckConstraint("level in ('company','agent')", name="kb_level"),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_knowledge_bases_account_id",
        "knowledge_bases",
        ["account_id"],
        schema="knowledge",
    )
    op.create_table(
        "merge_log",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("mention_id", sa.String(), nullable=False),
        sa.Column("mention", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("rule", sa.String(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("signal", sa.String()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_merge_log_account_id", "merge_log", ["account_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_merge_log_document_id", "merge_log", ["document_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_merge_log_entity_id", "merge_log", ["entity_id"], schema="knowledge"
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "kb_id", sa.String(), sa.ForeignKey("knowledge.knowledge_bases.id"), nullable=False
        ),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("mime", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("quality", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("superseded_by", sa.String()),
        sa.Column("graph_failed_chunks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("graph_cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("quality in ('ok','low')", name="document_quality"),
        sa.CheckConstraint(
            "status in ('queued','parsing','indexed','failed')", name="document_status"
        ),
        schema="knowledge",
    )
    op.create_index("ix_knowledge_documents_kb_id", "documents", ["kb_id"], schema="knowledge")
    op.create_table(
        "facts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("relation", sa.String(), nullable=False),
        sa.Column(
            "source_id",
            sa.String(),
            sa.ForeignKey("knowledge.entities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_id",
            sa.String(),
            sa.ForeignKey("knowledge.entities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("effective_date", sa.Date()),
        schema="knowledge",
    )
    op.create_index("ix_knowledge_facts_account_id", "facts", ["account_id"], schema="knowledge")
    op.create_index("ix_knowledge_facts_source_id", "facts", ["source_id"], schema="knowledge")
    op.create_index("ix_knowledge_facts_target_id", "facts", ["target_id"], schema="knowledge")
    op.create_index(
        "uq_facts_key",
        "facts",
        ["account_id", "relation", "source_id", "target_id", "effective_date"],
        schema="knowledge",
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "chunks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "document_id",
            sa.String(),
            sa.ForeignKey("knowledge.documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "kb_id",
            sa.String(),
            sa.ForeignKey("knowledge.knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("header", sa.Text()),
        sa.Column("unit_kind", sa.String(), nullable=False),
        sa.Column("unit_label", sa.String()),
        sa.Column("page", sa.Integer()),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english', coalesce(header,'') || ' ' || text)", persisted=True
            ),
            nullable=False,
        ),
        sa.Column("embedding", Vector(768)),
        sa.CheckConstraint("unit_kind in ('page','section','sheet_row')", name="chunk_unit_kind"),
        schema="knowledge",
    )
    op.create_index(
        "ix_chunks_embedding",
        "chunks",
        ["embedding"],
        schema="knowledge",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index("ix_chunks_tsv", "chunks", ["tsv"], schema="knowledge", postgresql_using="gin")
    op.create_index(
        "ix_knowledge_chunks_document_id", "chunks", ["document_id"], schema="knowledge"
    )
    op.create_index("ix_knowledge_chunks_kb_id", "chunks", ["kb_id"], schema="knowledge")
    op.create_table(
        "attr_values",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "entity_id",
            sa.String(),
            sa.ForeignKey("knowledge.entities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column(
            "chunk_id",
            sa.String(),
            sa.ForeignKey("knowledge.chunks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("effective_date", sa.Date()),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_attr_values_chunk_id", "attr_values", ["chunk_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_attr_values_document_id", "attr_values", ["document_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_attr_values_entity_id", "attr_values", ["entity_id"], schema="knowledge"
    )
    op.create_table(
        "fact_embeddings",
        sa.Column("fact_id", sa.String(), sa.ForeignKey("knowledge.facts.id", ondelete="CASCADE")),
        sa.Column(
            "chunk_id", sa.String(), sa.ForeignKey("knowledge.chunks.id", ondelete="CASCADE")
        ),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.PrimaryKeyConstraint("fact_id", "chunk_id"),
        schema="knowledge",
    )
    op.create_index(
        "ix_fact_embeddings_embedding",
        "fact_embeddings",
        ["embedding"],
        schema="knowledge",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_knowledge_fact_embeddings_account_id",
        "fact_embeddings",
        ["account_id"],
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_fact_embeddings_chunk_id", "fact_embeddings", ["chunk_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_fact_embeddings_document_id",
        "fact_embeddings",
        ["document_id"],
        schema="knowledge",
    )
    op.create_table(
        "fact_sources",
        sa.Column("fact_id", sa.String(), sa.ForeignKey("knowledge.facts.id", ondelete="CASCADE")),
        sa.Column(
            "chunk_id", sa.String(), sa.ForeignKey("knowledge.chunks.id", ondelete="CASCADE")
        ),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("attributes", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.PrimaryKeyConstraint("fact_id", "chunk_id"),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_fact_sources_chunk_id", "fact_sources", ["chunk_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_fact_sources_document_id", "fact_sources", ["document_id"], schema="knowledge"
    )
    op.create_table(
        "mentions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column(
            "entity_id",
            sa.String(),
            sa.ForeignKey("knowledge.entities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "chunk_id",
            sa.String(),
            sa.ForeignKey("knowledge.chunks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("span", sa.Text(), nullable=False),
        sa.Column("qualifier", postgresql.JSONB(), nullable=False, server_default="{}"),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_mentions_account_id", "mentions", ["account_id"], schema="knowledge"
    )
    op.create_index("ix_knowledge_mentions_chunk_id", "mentions", ["chunk_id"], schema="knowledge")
    op.create_index(
        "ix_knowledge_mentions_document_id", "mentions", ["document_id"], schema="knowledge"
    )
    op.create_index(
        "ix_knowledge_mentions_entity_id", "mentions", ["entity_id"], schema="knowledge"
    )
    op.create_table(
        "ontology_versions",
        sa.Column("account_id", sa.String()),
        sa.Column("version", sa.String()),
        sa.Column("parent", sa.String()),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("account_id", "version"),
        schema="knowledge",
    )
    # An agent has at most one own knowledge base: makes `ensure_agent_kb` race-safe.
    op.create_index(
        "uq_knowledge_bases_agent",
        "knowledge_bases",
        ["account_id", "agent_id"],
        unique=True,
        schema="knowledge",
        postgresql_where=sa.text("level = 'agent'"),
    )
    op.create_table(
        "agent_knowledge",
        sa.Column("agent_id", sa.String(), primary_key=True),
        sa.Column("kb_id", sa.String(), nullable=False),
        sa.Column("scope_version", sa.String()),
        schema="knowledge",
    )
    op.create_table(
        "agent_connections",
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column("kb_id", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("agent_id", "kb_id"),
        schema="knowledge",
    )
    op.create_table(
        "document_switches",
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("agent_id", "document_id"),
        schema="knowledge",
    )
    op.create_table(
        "ingest_jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("kb_id", sa.String(), nullable=False),
        sa.Column("document_id", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status in ('queued','running','done','failed')", name="ck_ingest_jobs_status"
        ),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_ingest_jobs_account_id", "ingest_jobs", ["account_id"], schema="knowledge"
    )
    op.create_index("ix_knowledge_ingest_jobs_kb_id", "ingest_jobs", ["kb_id"], schema="knowledge")
    op.create_table(
        "ontology_suggestions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("examples", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind in ('type','relation')", name="ck_ontology_suggestions_kind"),
        sa.CheckConstraint(
            "status in ('open','accepted','rejected')", name="ck_ontology_suggestions_status"
        ),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_ontology_suggestions_account_id",
        "ontology_suggestions",
        ["account_id"],
        schema="knowledge",
    )


def downgrade() -> None:
    # Drops the whole new `knowledge` schema, so every document, chunk and graph row in it is
    # lost; the uploaded files under the knowledge directory stay on disk. A schema set aside by
    # `upgrade` (knowledge_legacy_*) is left alone.
    op.execute("DROP SCHEMA IF EXISTS knowledge CASCADE")
