import re
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

DEPLOY_STATUSES = ("none", "deploying", "running", "stopped", "failed")
SLUG_MAX = 40


def _now() -> datetime:
    return datetime.now(UTC)


class AgentRuntime(Base):
    """One row per project: its public address, keys and container ids."""

    __tablename__ = "agent_runtimes"
    __table_args__ = (
        CheckConstraint(
            "deployed_status IN ('none','deploying','running','stopped','failed')",
            name="ck_agent_runtimes_status",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("agt"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Fixed at first deploy; null until then.
    slug: Mapped[str | None] = mapped_column(String, unique=True, default=None)
    deployed_build_id: Mapped[str | None] = mapped_column(
        ForeignKey("builds.id", ondelete="SET NULL"), default=None
    )
    deployed_container: Mapped[str | None] = mapped_column(String, default=None)
    deployed_status: Mapped[str] = mapped_column(String, default="none")
    # Only the hash of the agent's own API key is kept.
    agent_key_hash: Mapped[str | None] = mapped_column(String, default=None)
    # The same key, sealed (`assistant/runtime.seal`): the proxy hands it to the container in
    # place of a use token. None before the first deploy since plan 3, and once undeployed.
    agent_key_sealed: Mapped[str | None] = mapped_column(String, default=None)
    # The agent's own token for the native runtime, sealed; None until it is deployed there.
    agent_token_sealed: Mapped[str | None] = mapped_column(Text, default=None)
    # The secret that signs a task agent's webhooks, sealed; None until it is deployed there.
    webhook_secret_sealed: Mapped[str | None] = mapped_column(Text, default=None)
    # When the agent's history from its container days was fully copied inside Zerolag (or
    # it never had a container); None while a move is still owed (deploy, startup retry).
    legacy_copied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    agent_token_id: Mapped[str | None] = mapped_column(
        ForeignKey("model_tokens.id", ondelete="SET NULL"), default=None
    )
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PreviewRecord(Base):
    """A running test session of a project, one per person trying it (`runtime/preview`):
    its container and when it started and was last used, for the reaper. The session's keys
    live in memory only."""

    __tablename__ = "preview_sessions"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    # Whose session: the account it spends on (the owner's, a co-editor's or a person's the
    # agent is shared with for use).
    person_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    container: Mapped[str] = mapped_column(String)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def slugify(name: str, taken: set[str]) -> str:
    """Lowercase [a-z0-9-] slug from an agent name, at most 40 chars, unique among `taken`
    (a `-2`, `-3`… suffix is added, still within the limit)."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:SLUG_MAX].strip("-") or "agent"
    if base not in taken:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        candidate = base[: SLUG_MAX - len(suffix)].rstrip("-") + suffix
        if candidate not in taken:
            return candidate
        n += 1
