from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "knowledge"
EMBEDDING_DIM = 768


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class KnowledgeBase(Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (CheckConstraint("level in ('company','agent')", name="kb_level"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)
    level: Mapped[str] = mapped_column(String)  # company | agent
    agent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Rerank score below which nothing counts as relevant here; calibrated from off-topic probes.
    relevance_floor: Mapped[float | None] = mapped_column(Float, nullable=True)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "status in ('queued','parsing','indexed','failed')", name="document_status"
        ),
        CheckConstraint("quality in ('ok','low')", name="document_quality"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    kb_id: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.knowledge_bases.id"), index=True)
    title: Mapped[str] = mapped_column(String)
    filename: Mapped[str] = mapped_column(String)
    mime: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    size: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String, default="queued")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    quality: Mapped[str] = mapped_column(String, default="ok")
    version: Mapped[int] = mapped_column(Integer, default=1)
    superseded_by: Mapped[str | None] = mapped_column(String, nullable=True)
    graph_failed_chunks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    graph_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    # The latest effective date any chunk of this document states (ingest/dates.py).
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint("unit_kind in ('page','section','sheet_row')", name="chunk_unit_kind"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.documents.id", ondelete="CASCADE"), index=True
    )
    kb_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.knowledge_bases.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    header: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit_kind: Mapped[str] = mapped_column(String)
    unit_label: Mapped[str | None] = mapped_column(String, nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    # The latest effective date the chunk's text states (cue words such as "effective from").
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Table chunks: {"<data row number>": <page>}, so an answer can cite one row's own page.
    row_units: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', coalesce(header,'') || ' ' || text)", persisted=True),
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)


# --- The account graph (design §6.5a) -----------------------------------------------------------
# One graph per account. Every row that came from a document carries that document's id, so a
# scope (a set of document ids) filters the graph at query time and a delete removes exactly
# what the document contributed.


class Entity(Base):
    __tablename__ = "entities"
    __table_args__ = (
        Index("ix_entities_lookup", "account_id", "type", "norm_name"),
        Index(
            "ix_entities_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String, index=True)
    type: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)  # first remaining mention's name; never shown as-is
    norm_name: Mapped[str] = mapped_column(String)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(String), default=list, server_default="{}")
    place: Mapped[str | None] = mapped_column(String, nullable=True)  # normalised qualifier.place
    parent: Mapped[str | None] = mapped_column(String, nullable=True)  # normalised qualifier.parent
    is_value: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)


class Mention(Base):
    __tablename__ = "mentions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String, index=True)
    entity_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.entities.id", ondelete="CASCADE"), index=True
    )
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.chunks.id", ondelete="CASCADE"), index=True
    )
    document_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)  # the surface name in this chunk
    span: Mapped[str] = mapped_column(Text, default="")
    qualifier: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class Fact(Base):
    __tablename__ = "facts"
    __table_args__ = (
        Index(
            "uq_facts_key",
            "account_id",
            "relation",
            "source_id",
            "target_id",
            "effective_date",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String, index=True)
    relation: Mapped[str] = mapped_column(String)
    source_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.entities.id", ondelete="CASCADE"), index=True
    )
    target_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.entities.id", ondelete="CASCADE"), index=True
    )
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class FactSource(Base):
    __tablename__ = "fact_sources"

    fact_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.facts.id", ondelete="CASCADE"), primary_key=True
    )
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.chunks.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    document_id: Mapped[str] = mapped_column(String, index=True)
    # extraction notes for this source only, such as original_relation
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class FactEmbedding(Base):
    """One vector per fact source: the fact as "subject relation object", named as that source
    chunk names the two entities. Query-to-fact retrieval filters these rows by document id, so
    only in-scope sources (and their own wording) ever score a fact."""

    __tablename__ = "fact_embeddings"
    __table_args__ = (
        Index(
            "ix_fact_embeddings_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    fact_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.facts.id", ondelete="CASCADE"), primary_key=True
    )
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.chunks.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    account_id: Mapped[str] = mapped_column(String, index=True)
    document_id: Mapped[str] = mapped_column(String, index=True)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))


class AttrValue(Base):
    __tablename__ = "attr_values"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    entity_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.entities.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String)
    value: Mapped[str] = mapped_column(Text)
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.chunks.id", ondelete="CASCADE"), index=True
    )
    document_id: Mapped[str] = mapped_column(String, index=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class MergeLog(Base):
    """Every resolution decision, so a wrong merge can be found and undone."""

    __tablename__ = "merge_log"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String, index=True)
    entity_id: Mapped[str] = mapped_column(String, index=True)  # no FK: the log outlives GC
    mention_id: Mapped[str] = mapped_column(String)
    mention: Mapped[str] = mapped_column(String)  # the mention's name
    document_id: Mapped[str] = mapped_column(String, index=True)
    rule: Mapped[str] = mapped_column(String)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    signal: Mapped[str | None] = mapped_column(String, nullable=True)  # the context signal
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
