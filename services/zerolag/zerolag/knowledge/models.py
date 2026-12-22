"""Service-side knowledge tables, in the `knowledge` schema beside the package's own tables.

They use their own metadata (the schema is created by migration 0011 and by the tests), so the
main `Base.metadata` and its drift test stay about the public schema. Ids that point at the
package's tables carry no foreign key: a deleted company knowledge base or document must drop out
of an agent's scope, never break it.
"""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Text,
    false,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from zerolag.ids import new_id

SCHEMA = "knowledge"


def _now() -> datetime:
    return datetime.now(UTC)


class KnowledgeServiceBase(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class AgentKnowledge(KnowledgeServiceBase):
    """An agent's own knowledge base (created on first use) and its current scope version."""

    __tablename__ = "agent_knowledge"

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)  # projects.id
    kb_id: Mapped[str] = mapped_column(String)
    scope_version: Mapped[str | None] = mapped_column(String, nullable=True)


class AgentConnection(KnowledgeServiceBase):
    """An agent connected to a company knowledge base."""

    __tablename__ = "agent_connections"

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    kb_id: Mapped[str] = mapped_column(String, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class DocumentSwitch(KnowledgeServiceBase):
    """An agent's per-document switch. No row means on."""

    __tablename__ = "document_switches"

    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    document_id: Mapped[str] = mapped_column(String, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class KbSetting(KnowledgeServiceBase):
    """Service-side switches of a knowledge base. No row means defaults (graph mode off)."""

    __tablename__ = "kb_settings"

    kb_id: Mapped[str] = mapped_column(String, primary_key=True)
    graph_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class KbGroup(KnowledgeServiceBase):
    """A group collection: the company's (`department_id` null) or a department's. The
    knowledge base keeps its creator's `account_id`; who may read it comes from membership of
    the group, read on every check. No row means a personal collection. No foreign keys: a
    deleted department drops its readers at read time."""

    __tablename__ = "kb_groups"

    kb_id: Mapped[str] = mapped_column(String, primary_key=True)
    org_id: Mapped[str] = mapped_column(String, index=True)
    department_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class KbEditor(KnowledgeServiceBase):
    """A named editor of a collection (personal or group). Counts only while the person is in
    the group (group collection) or in the owner's organisation (personal collection)."""

    __tablename__ = "kb_editors"

    kb_id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, primary_key=True, index=True)
    added_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class IngestJob(KnowledgeServiceBase):
    __tablename__ = "ingest_jobs"
    __table_args__ = (
        CheckConstraint(
            "status in ('queued','running','done','failed')", name="ck_ingest_jobs_status"
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("ijb"))
    account_id: Mapped[str] = mapped_column(String, index=True)
    kb_id: Mapped[str] = mapped_column(String, index=True)
    document_id: Mapped[str | None] = mapped_column(String, nullable=True)
    filename: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="queued")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    claimed_by: Mapped[str | None] = mapped_column(String, nullable=True)  # hostname:pid
    # Who pays for the upload's graph extraction: the uploader. Null (older rows) means
    # `account_id`.
    payer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Re-extraction: the document it re-reads and the sha256 to put back if the job fails.
    reextract_of: Mapped[str | None] = mapped_column(String, nullable=True)
    prior_sha256: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OntologySuggestion(KnowledgeServiceBase):
    __tablename__ = "ontology_suggestions"
    __table_args__ = (
        CheckConstraint("kind in ('type','relation')", name="ck_ontology_suggestions_kind"),
        CheckConstraint(
            "status in ('open','accepted','rejected')", name="ck_ontology_suggestions_status"
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("osg"))
    account_id: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String)
    label: Mapped[str] = mapped_column(String)
    count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    examples: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String, default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AccountOntology(KnowledgeServiceBase):
    """Which saved ontology version an account extracts with. No row means the base ontology."""

    __tablename__ = "account_ontology"

    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    active_version: Mapped[str] = mapped_column(String)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
