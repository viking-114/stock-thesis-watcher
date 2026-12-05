"""SQLite persistence layer.

SQLAlchemy 2.0 with a synchronous engine. The pipeline is I/O bound on HTTP and
the LLM, not on the database, and local SQLite writes take microseconds, so
running them inline from the async jobs is both simpler and fast enough. WAL
mode keeps the Telegram command handlers reading while a scan writes.

Every timestamp is stored in UTC. SQLite has no timezone type, so values come
back naive — :func:`to_utc` re-attaches UTC on read.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Sequence

from sqlalchemy import create_engine, delete, event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    Alert,
    Base,
    DedupHash,
    EventArticle,
    ScanRecord,
    SourceArticle,
    SourceStatus,
    SystemState,
    ThesisEvent,
    ThesisScore,
    ThesisScoreHistory,
    utcnow,
)

log = logging.getLogger(__name__)

SCHEMA_VERSION = "1"


def to_utc(value: datetime | None) -> datetime | None:
    """Re-attach UTC to a naive datetime read back from SQLite."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class Database:
    """Owns the engine and exposes the queries the rest of the app needs."""

    def __init__(self, db_path: str | Path, echo: bool = False) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(
            f"sqlite:///{self.path}",
            echo=echo,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _register_sqlite_pragmas(self.engine)
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)

    # -- lifecycle ---------------------------------------------------------
    def init_schema(self) -> None:
        """Create tables if missing and stamp the schema version.

        Simple idempotent initialisation rather than a migration framework:
        the schema is additive and single-writer.
        """
        Base.metadata.create_all(self.engine)
        self.set_state("schema_version", SCHEMA_VERSION)
        log.info("database ready", extra={"db_path": str(self.path)})

    def healthy(self) -> bool:
        try:
            with self.session() as s:
                s.execute(select(func.count()).select_from(SystemState))
            return True
        except SQLAlchemyError as exc:  # pragma: no cover - defensive
            log.error("database health check failed: %s", exc)
            return False

    def dispose(self) -> None:
        self.engine.dispose()

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # -- key/value state ---------------------------------------------------
    def set_state(self, key: str, value: str) -> None:
        with self.session() as s:
            row = s.get(SystemState, key)
            if row is None:
                s.add(SystemState(key=key, value=value, updated_at=utcnow()))
            else:
                row.value = value
                row.updated_at = utcnow()

    def get_state(self, key: str, default: str | None = None) -> str | None:
        with self.session() as s:
            row = s.get(SystemState, key)
            return row.value if row else default

    def set_state_time(self, key: str, moment: datetime | None = None) -> None:
        self.set_state(key, (moment or utcnow()).isoformat())

    def get_state_time(self, key: str) -> datetime | None:
        raw = self.get_state(key)
        if not raw:
            return None
        try:
            return to_utc(datetime.fromisoformat(raw))
        except ValueError:
            return None

    # -- articles ----------------------------------------------------------
    def article_exists(self, url_hash: str) -> bool:
        with self.session() as s:
            return s.scalar(
                select(func.count()).select_from(SourceArticle).where(
                    SourceArticle.url_hash == url_hash
                )
            ) > 0

    def add_article(self, article: SourceArticle) -> SourceArticle:
        with self.session() as s:
            s.add(article)
            s.flush()
            s.refresh(article)
            return article

    def get_article(self, article_id: int) -> SourceArticle | None:
        with self.session() as s:
            return s.get(SourceArticle, article_id)

    def recent_articles(self, since: datetime, limit: int = 2000) -> list[SourceArticle]:
        with self.session() as s:
            stmt = (
                select(SourceArticle)
                .where(SourceArticle.fetched_at >= since)
                .order_by(SourceArticle.fetched_at.desc())
                .limit(limit)
            )
            return list(s.scalars(stmt))

    def articles_in_group(self, dedup_group: str) -> list[SourceArticle]:
        with self.session() as s:
            stmt = select(SourceArticle).where(SourceArticle.dedup_group == dedup_group)
            return list(s.scalars(stmt))

    def mark_articles_analyzed(self, article_ids: Sequence[int]) -> None:
        if not article_ids:
            return
        with self.session() as s:
            for aid in article_ids:
                row = s.get(SourceArticle, aid)
                if row is not None:
                    row.analyzed = True

    # -- dedup hashes ------------------------------------------------------
    def find_dedup_group(self, hashes: Sequence[tuple[str, str]]) -> str | None:
        """Return an existing dedup group for any of the (hash, kind) pairs."""
        if not hashes:
            return None
        with self.session() as s:
            for value, kind in hashes:
                row = s.scalar(
                    select(DedupHash).where(DedupHash.hash == value, DedupHash.kind == kind)
                )
                if row is not None:
                    return row.dedup_group
        return None

    def register_hashes(self, hashes: Sequence[tuple[str, str]], dedup_group: str) -> None:
        with self.session() as s:
            for value, kind in hashes:
                exists = s.scalar(
                    select(DedupHash).where(DedupHash.hash == value, DedupHash.kind == kind)
                )
                if exists is None:
                    s.add(DedupHash(hash=value, kind=kind, dedup_group=dedup_group))

    # -- events ------------------------------------------------------------
    def get_event_by_group(self, ticker: str, dedup_group: str) -> ThesisEvent | None:
        with self.session() as s:
            return s.scalar(
                select(ThesisEvent).where(
                    ThesisEvent.ticker == ticker, ThesisEvent.dedup_group == dedup_group
                )
            )

    def add_event(self, evt: ThesisEvent, article_ids: Sequence[int] = ()) -> ThesisEvent:
        with self.session() as s:
            s.add(evt)
            s.flush()
            for aid in article_ids:
                s.add(EventArticle(event_id=evt.id, article_id=aid))
            s.flush()
            s.refresh(evt)
            return evt

    def link_articles(self, event_id: int, article_ids: Sequence[int]) -> None:
        with self.session() as s:
            for aid in article_ids:
                exists = s.scalar(
                    select(EventArticle).where(
                        EventArticle.event_id == event_id, EventArticle.article_id == aid
                    )
                )
                if exists is None:
                    s.add(EventArticle(event_id=event_id, article_id=aid))

    def update_event_alert_state(self, event_id: int, state: str) -> None:
        with self.session() as s:
            row = s.get(ThesisEvent, event_id)
            if row is not None:
                row.alert_state = state

    def recent_events(
        self,
        ticker: str | None = None,
        classifications: Sequence[str] | None = None,
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[ThesisEvent]:
        with self.session() as s:
            stmt = select(ThesisEvent)
            if ticker:
                stmt = stmt.where(ThesisEvent.ticker == ticker.upper())
            if classifications:
                stmt = stmt.where(ThesisEvent.classification.in_(list(classifications)))
            if since:
                stmt = stmt.where(ThesisEvent.created_at >= since)
            # id breaks ties: two rows can share a timestamp on a coarse
            # system clock, and an undefined order would surface as history
            # listed out of sequence.
            stmt = stmt.order_by(ThesisEvent.created_at.desc(), ThesisEvent.id.desc())
            stmt = stmt.limit(limit)
            return list(s.scalars(stmt))

    def event_sources(self, event_id: int) -> list[SourceArticle]:
        with self.session() as s:
            stmt = (
                select(SourceArticle)
                .join(EventArticle, EventArticle.article_id == SourceArticle.id)
                .where(EventArticle.event_id == event_id)
                .order_by(SourceArticle.source_score.desc())
            )
            return list(s.scalars(stmt))

    def mark_summarised(self, event_ids: Sequence[int]) -> None:
        with self.session() as s:
            for eid in event_ids:
                row = s.get(ThesisEvent, eid)
                if row is not None:
                    row.included_in_summary = True

    def last_critical_alert_at(self, ticker: str) -> datetime | None:
        with self.session() as s:
            stmt = (
                select(Alert.created_at)
                .where(Alert.ticker == ticker.upper(), Alert.level == "CRITICAL",
                       Alert.status == "sent")
                .order_by(Alert.created_at.desc(), Alert.id.desc())
                .limit(1)
            )
            return to_utc(s.scalar(stmt))

    def alerts_since(self, since: datetime) -> int:
        with self.session() as s:
            return int(
                s.scalar(
                    select(func.count()).select_from(Alert).where(
                        Alert.created_at >= since, Alert.status == "sent"
                    )
                )
                or 0
            )

    def add_alert(self, alert: Alert) -> Alert:
        with self.session() as s:
            s.add(alert)
            s.flush()
            s.refresh(alert)
            return alert

    # -- scores ------------------------------------------------------------
    def ensure_score(self, ticker: str, initial: int) -> ThesisScore:
        with self.session() as s:
            row = s.get(ThesisScore, ticker.upper())
            if row is None:
                row = ThesisScore(
                    ticker=ticker.upper(), score=initial, initial_score=initial,
                    updated_at=utcnow()
                )
                s.add(row)
                s.flush()
                s.add(
                    ThesisScoreHistory(
                        ticker=ticker.upper(),
                        old_score=initial,
                        new_score=initial,
                        reason="Initial thesis score from thesis.yaml",
                        source="config/thesis.yaml",
                    )
                )
                s.flush()
                s.refresh(row)
            return row

    def get_score(self, ticker: str) -> int | None:
        with self.session() as s:
            row = s.get(ThesisScore, ticker.upper())
            return row.score if row else None

    def all_scores(self) -> dict[str, int]:
        with self.session() as s:
            return {r.ticker: r.score for r in s.scalars(select(ThesisScore))}

    def apply_score_change(
        self,
        ticker: str,
        new_score: int,
        reason: str,
        source: str,
        event_id: int | None = None,
    ) -> tuple[int, int]:
        """Persist a score change and its history row. Returns (old, new)."""
        with self.session() as s:
            row = s.get(ThesisScore, ticker.upper())
            if row is None:
                raise ValueError(f"no score row for {ticker}")
            old = row.score
            if old == new_score:
                return old, old
            row.score = new_score
            row.updated_at = utcnow()
            s.add(
                ThesisScoreHistory(
                    ticker=ticker.upper(),
                    old_score=old,
                    new_score=new_score,
                    reason=reason,
                    source=source,
                    event_id=event_id,
                )
            )
            return old, new_score

    def score_history(
        self, ticker: str | None = None, since: datetime | None = None, limit: int = 100
    ) -> list[ThesisScoreHistory]:
        with self.session() as s:
            stmt = select(ThesisScoreHistory)
            if ticker:
                stmt = stmt.where(ThesisScoreHistory.ticker == ticker.upper())
            if since:
                stmt = stmt.where(ThesisScoreHistory.timestamp >= since)
            stmt = stmt.order_by(
                ThesisScoreHistory.timestamp.desc(), ThesisScoreHistory.id.desc()
            ).limit(limit)
            return list(s.scalars(stmt))

    def score_change_today(self, ticker: str, since: datetime) -> int:
        """Net score movement for a ticker since ``since`` (used for daily caps)."""
        with self.session() as s:
            stmt = select(ThesisScoreHistory).where(
                ThesisScoreHistory.ticker == ticker.upper(),
                ThesisScoreHistory.timestamp >= since,
            )
            rows = list(s.scalars(stmt))
        return sum(r.new_score - r.old_score for r in rows)

    # -- scans and source health -------------------------------------------
    def start_scan(self, scan_type: str) -> int:
        with self.session() as s:
            rec = ScanRecord(scan_type=scan_type, started_at=utcnow(), status="running")
            s.add(rec)
            s.flush()
            return rec.id

    def finish_scan(
        self,
        scan_id: int,
        status: str,
        items_fetched: int = 0,
        items_new: int = 0,
        events_created: int = 0,
        error: str | None = None,
    ) -> None:
        with self.session() as s:
            rec = s.get(ScanRecord, scan_id)
            if rec is None:
                return
            now = utcnow()
            started = to_utc(rec.started_at) or now
            rec.finished_at = now
            rec.status = status
            rec.items_fetched = items_fetched
            rec.items_new = items_new
            rec.events_created = events_created
            rec.duration_seconds = (now - started).total_seconds()
            rec.error = error[:2000] if error else None

    def last_scan(self, scan_type: str | None = None, status: str = "ok") -> ScanRecord | None:
        with self.session() as s:
            stmt = select(ScanRecord).where(ScanRecord.status == status)
            if scan_type:
                stmt = stmt.where(ScanRecord.scan_type == scan_type)
            stmt = stmt.order_by(ScanRecord.finished_at.desc(), ScanRecord.id.desc())
            stmt = stmt.limit(1)
            return s.scalar(stmt)

    def recent_scans(self, limit: int = 20) -> list[ScanRecord]:
        with self.session() as s:
            stmt = (
                select(ScanRecord)
                .order_by(ScanRecord.started_at.desc(), ScanRecord.id.desc())
                .limit(limit)
            )
            return list(s.scalars(stmt))

    def record_source_result(
        self,
        name: str,
        provider: str,
        ok: bool,
        items: int = 0,
        error: str | None = None,
        failure_threshold: int = 5,
    ) -> SourceStatus:
        with self.session() as s:
            row = s.get(SourceStatus, name)
            if row is None:
                # Column defaults are applied at INSERT, so counters have to be
                # initialised explicitly to be incrementable before the flush.
                row = SourceStatus(
                    name=name,
                    provider=provider,
                    consecutive_failures=0,
                    total_failures=0,
                    total_items=0,
                    status="unknown",
                )
                s.add(row)
            if ok:
                row.last_success = utcnow()
                row.consecutive_failures = 0
                row.total_items += items
                row.status = "ok"
                row.last_error = None
            else:
                row.last_failure = utcnow()
                row.consecutive_failures += 1
                row.total_failures += 1
                row.last_error = (error or "")[:1000]
                row.status = "degraded" if row.consecutive_failures >= failure_threshold else "warn"
            row.updated_at = utcnow()
            s.flush()
            s.refresh(row)
            return row

    def source_statuses(self) -> list[SourceStatus]:
        with self.session() as s:
            return list(s.scalars(select(SourceStatus).order_by(SourceStatus.name)))

    def degraded_sources(self) -> list[SourceStatus]:
        with self.session() as s:
            return list(
                s.scalars(select(SourceStatus).where(SourceStatus.status == "degraded"))
            )

    # -- housekeeping ------------------------------------------------------
    def prune(self, retention_days: int) -> dict[str, int]:
        """Delete rows older than the retention window. Events are kept."""
        cutoff = utcnow() - timedelta(days=retention_days)
        removed: dict[str, int] = {}
        with self.session() as s:
            removed["articles"] = (
                s.execute(delete(SourceArticle).where(SourceArticle.fetched_at < cutoff)).rowcount
                or 0
            )
            removed["dedup_hashes"] = (
                s.execute(delete(DedupHash).where(DedupHash.first_seen < cutoff)).rowcount or 0
            )
            removed["scans"] = (
                s.execute(delete(ScanRecord).where(ScanRecord.started_at < cutoff)).rowcount or 0
            )
            removed["alerts"] = (
                s.execute(delete(Alert).where(Alert.created_at < cutoff)).rowcount or 0
            )
        return removed

    def counts(self) -> dict[str, int]:
        with self.session() as s:
            def n(model: type) -> int:
                return int(s.scalar(select(func.count()).select_from(model)) or 0)

            return {
                "articles": n(SourceArticle),
                "events": n(ThesisEvent),
                "alerts": n(Alert),
                "score_history": n(ThesisScoreHistory),
                "scans": n(ScanRecord),
            }


def _register_sqlite_pragmas(engine: Engine) -> None:
    """WAL for concurrent reads, foreign keys on, sane sync level."""

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # type: ignore[no-untyped-def]
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()
