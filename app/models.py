"""Database models and the data-transfer objects that move through the pipeline.

ORM tables cover the persistent record: articles, events, scores, alerts,
dedup hashes, health and scan history. The pydantic DTOs at the bottom are what
sources produce and what the analyzer returns.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Timezone-aware UTC now. All stored timestamps are UTC."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #


class Classification(str, enum.Enum):
    INFO = "INFO"
    WATCH = "WATCH"
    CRITICAL = "CRITICAL"
    POSITIVE = "POSITIVE"


class RecommendedAction(str, enum.Enum):
    NO_ACTION = "no_action"
    MONITOR = "monitor"
    REVIEW_POSITION = "review_position"


class ImpactNature(str, enum.Enum):
    TEMPORARY = "temporary"
    STRUCTURAL = "structural"
    UNCLEAR = "unclear"


class AlertState(str, enum.Enum):
    NONE = "none"           # nothing to send (INFO)
    PENDING = "pending"     # queued for the daily summary
    SENT = "sent"           # pushed to Telegram
    SUPPRESSED = "suppressed"  # cooldown / rate limit / evidence gate
    FAILED = "failed"


class EvidenceRule(str, enum.Enum):
    """Which CRITICAL evidence rule was satisfied (see section 8 of the spec)."""

    A_PRIMARY_SOURCE = "A_primary_source"
    B_TWO_TIER2 = "B_two_independent_tier2"
    C_CREDIBLE_PLUS_MATERIAL = "C_credible_source_material_event"
    NONE = "none"


# --------------------------------------------------------------------------- #
# Tables
# --------------------------------------------------------------------------- #


class SourceArticle(Base):
    """One fetched item from one provider, before any thesis reasoning."""

    __tablename__ = "source_articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    source_domain: Mapped[str] = mapped_column(String(200), nullable=False, default="", index=True)
    source_tier: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    source_score: Mapped[int] = mapped_column(Integer, nullable=False, default=55)
    is_primary_source: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    filing_form: Mapped[str | None] = mapped_column(String(32), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    tickers: Mapped[str] = mapped_column(String(200), nullable=False, default="")  # CSV
    dedup_group: Mapped[str | None] = mapped_column(String(64), index=True)
    analyzed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (Index("ix_articles_published_domain", "published_at", "source_domain"),)


class ThesisEvent(Base):
    """A thesis-relevant interpretation of one story for one ticker."""

    __tablename__ = "thesis_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    dedup_group: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    headline: Mapped[str] = mapped_column(Text, nullable=False, default="")
    event_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, default="other")
    classification: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    raw_classification: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    severity_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    confidence_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thesis_score_change: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    applied_score_change: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    affected_assumption: Mapped[str] = mapped_column(Text, nullable=False, default="")
    temporary_or_structural: Mapped[str] = mapped_column(String(16), nullable=False, default="unclear")
    reasoning_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recommended_action: Mapped[str] = mapped_column(String(24), nullable=False, default="no_action")
    evidence_rule: Mapped[str] = mapped_column(String(48), nullable=False, default="none")
    evidence_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    downgraded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    analyzer: Mapped[str] = mapped_column(String(32), nullable=False, default="heuristic")
    alert_state: Mapped[str] = mapped_column(String(16), nullable=False, default="none", index=True)
    included_in_summary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    articles: Mapped[list["EventArticle"]] = relationship(
        back_populates="event", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        UniqueConstraint("ticker", "dedup_group", name="uq_event_ticker_group"),
        Index("ix_events_ticker_created", "ticker", "created_at"),
    )


class EventArticle(Base):
    """Link table: the corroborating articles behind one event."""

    __tablename__ = "event_articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("thesis_events.id", ondelete="CASCADE"), nullable=False, index=True
    )
    article_id: Mapped[int] = mapped_column(
        ForeignKey("source_articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event: Mapped[ThesisEvent] = relationship(back_populates="articles")
    article: Mapped[SourceArticle] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("event_id", "article_id", name="uq_event_article"),)


class ThesisScore(Base):
    """Current thesis score for a ticker."""

    __tablename__ = "thesis_scores"

    ticker: Mapped[str] = mapped_column(String(16), primary_key=True)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    initial_score: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ThesisScoreHistory(Base):
    """Append-only audit trail of every score change."""

    __tablename__ = "thesis_score_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    old_score: Mapped[int] = mapped_column(Integer, nullable=False)
    new_score: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(Text, nullable=False, default="")
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("thesis_events.id", ondelete="SET NULL"), nullable=True
    )


class Alert(Base):
    """Every outbound notification attempt."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("thesis_events.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ticker: Mapped[str] = mapped_column(String(16), nullable=False, default="", index=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="event")
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="telegram")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="sent")
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )


class DedupHash(Base):
    """Seen-content fingerprints. ``kind`` is url | content | title."""

    __tablename__ = "dedup_hashes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="content")
    dedup_group: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    first_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (UniqueConstraint("hash", "kind", name="uq_dedup_hash_kind"),)


class ScanRecord(Base):
    """One scheduled scan cycle."""

    __tablename__ = "scan_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scan_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    items_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_new: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    events_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class SourceStatus(Base):
    """Rolling health of each individual source."""

    __tablename__ = "source_status"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_success: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class SystemState(Base):
    """Small key/value store for uptime markers, cooldowns and schema version."""

    __tablename__ = "system_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


# --------------------------------------------------------------------------- #
# DTOs
# --------------------------------------------------------------------------- #


class RawItem(BaseModel):
    """What a source returns. Provider-neutral."""

    url: str
    title: str
    summary: str = ""
    provider: str = ""
    source_name: str = ""
    # Set when the link does not reveal the real publisher (Google News
    # redirects, aggregator wrappers). Reliability scoring prefers this.
    source_domain_hint: str | None = None
    published_at: datetime | None = None
    is_primary_source: bool = False
    filing_form: str | None = None
    # Sources may pre-attribute an item (SEC and IR feeds know their ticker).
    hint_tickers: list[str] = Field(default_factory=list)
    # Feeds may restrict which tickers an item is allowed to match.
    restrict_tickers: list[str] = Field(default_factory=list)

    @field_validator("title", "summary", mode="before")
    @classmethod
    def _clean(cls, v: Any) -> str:
        if v is None:
            return ""
        return " ".join(str(v).split())

    @field_validator("hint_tickers", "restrict_tickers")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [t.strip().upper() for t in v if t]


class AnalysisResult(BaseModel):
    """Structured output of the semantic analysis step.

    Deliberately contains no trading vocabulary: ``recommended_action`` is the
    only actionable field and its domain is fixed by the enum.
    """

    ticker: str
    event_summary: str = ""
    classification: Classification = Classification.INFO
    severity_score: int = 0
    confidence_score: int = 0
    thesis_score_change: int = 0
    affected_assumption: str = ""
    temporary_or_structural: ImpactNature = ImpactNature.UNCLEAR
    reasoning_summary: str = ""
    recommended_action: RecommendedAction = RecommendedAction.NO_ACTION
    event_type: str = "other"
    analyzer: str = "heuristic"

    @field_validator("ticker")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("severity_score", "confidence_score")
    @classmethod
    def _clamp_0_100(cls, v: int) -> int:
        return max(0, min(100, int(v)))

    @field_validator("thesis_score_change")
    @classmethod
    def _clamp_change(cls, v: int) -> int:
        return max(-100, min(100, int(v)))


class EvidenceAssessment(BaseModel):
    """Result of applying the CRITICAL evidence rules to a story."""

    rule: EvidenceRule = EvidenceRule.NONE
    satisfied: bool = False
    note: str = ""
    primary_sources: int = 0
    tier2_sources: int = 0
    best_source_score: int = 0
