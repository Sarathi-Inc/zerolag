"""Feedback items: one rated run, its sealed contents, the sorter's label and its status."""

from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from zerolag.db import Base
from zerolag.ids import new_id

# "rollback": a bad run a rollback left for the owner (never an anchor, never pushed back).
# "drift": a correction of the owner's on a drifting agent (never an anchor, never pushed back).
# "handoff": another of the owner's agents sent this agent's hand-off answer back (Level 9).
# "token": the owner's personal token (an AI tool) gave it: never the owner's own rating.
# "user": someone using the owner's shared AI employee rated their own run (Level 10): only
# their comment and the step that went wrong are kept, never their request, chat, answer or
# app results (`rater_id` is who, never shown to the owner).
SOURCES = (
    "owner",
    "caller",
    "rollback",
    "drift",
    "collaborator",
    "handoff",
    "token",
    "user",
    "editor",
)
# Ratings Level 8 trusts as the owner's own: the owner's, and a co-editor's.
TRUSTED = ("owner", "editor")
RATINGS = ("up", "down")
LABELS = ("fix", "preference", "duplicate", "suspicious", "unlabelled")
STATUSES = (
    "received",
    "case_waiting",
    "case_added",
    "preference",
    "duplicate",
    "dismissed",
    "proposed",
    "live",
    "reverted",
)
STATUS_TEXT = {
    "received": "Received",
    "case_waiting": "Turned into a test case, waiting for the owner",
    "case_added": "Turned into a test case",
    "preference": "Not used: personal preference",
    "duplicate": "Not used: duplicate",
    "dismissed": "Not used: dismissed",
    "proposed": "In a proposed version",
    "live": "Live",
    "reverted": "Reverted",
}


def _now() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class FeedbackItem(Base):
    __tablename__ = "feedback_items"
    __table_args__ = (
        UniqueConstraint("project_id", "agent_feedback_id", name="uq_feedback_items_agent_fb"),
        CheckConstraint(_in("source", SOURCES), name="ck_feedback_items_source"),
        CheckConstraint(_in("rating", RATINGS), name="ck_feedback_items_rating"),
        CheckConstraint(_in("label", LABELS), name="ck_feedback_items_label"),
        CheckConstraint(_in("status", STATUSES), name="ck_feedback_items_status"),
        Index("ix_feedback_items_project_status", "project_id", "status"),
        # At most one item per sent-back hand-off.
        Index(
            "uq_feedback_items_handoff_id",
            "handoff_id",
            unique=True,
            postgresql_where=text("handoff_id IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("fbi"))
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[str] = mapped_column(String, index=True)
    source: Mapped[str] = mapped_column(String)
    # Where an owner's rating came from: "test" (the Try tab) or "activity" (Runs); None for callers.
    origin: Mapped[str | None] = mapped_column(String, default=None)
    agent_feedback_id: Mapped[str | None] = mapped_column(String, default=None)
    run_id: Mapped[str] = mapped_column(String)
    rating: Mapped[str] = mapped_column(String)
    # sealed {"correction", "input", "output", "history", "userId"}
    content_ciphertext: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(String, default="unlabelled")
    label_reason: Mapped[str | None] = mapped_column(Text, default=None)
    duplicate_of: Mapped[str | None] = mapped_column(
        ForeignKey("feedback_items.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[str] = mapped_column(String, default="received")
    status_note: Mapped[str | None] = mapped_column(Text, default=None)
    draft_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)
    # A co-editor's rating of their own AI employee run: the run whole, sealed like the
    # content, read only by them (`rater_id`); the content holds the comment and step.
    rater_ciphertext: Mapped[str | None] = mapped_column(Text, default=None)
    case_id: Mapped[str | None] = mapped_column(
        ForeignKey("saved_cases.id", ondelete="SET NULL"), default=None
    )
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)
    # The status last written to the agent (None: the agent still has "received").
    pushed_status: Mapped[str | None] = mapped_column(String, default=None)
    # The person who rated their own run of a shared AI employee ("user" items), or the
    # co-editor who rated a run ("editor" items).
    rater_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), default=None, index=True
    )
    # The hand-off whose answer was sent back ("handoff" items only).
    handoff_id: Mapped[str | None] = mapped_column(
        ForeignKey("handoffs.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class FeedbackSync(Base):
    """Where the sync left off reading one deployed agent's feedback."""

    __tablename__ = "feedback_sync"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    cursor: Mapped[str | None] = mapped_column(String, default=None)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
