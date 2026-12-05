"""Persistence — the database must survive process and container restarts."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from app.config import Config
from app.database import Database
from app.models import Alert, SourceArticle, ThesisEvent, utcnow


def test_schema_initialisation_is_idempotent(config: Config) -> None:
    db = Database(config.database_path)
    db.init_schema()
    db.init_schema()
    assert db.healthy()
    db.dispose()


def test_database_file_is_created_on_disk(config: Config, db: Database) -> None:
    assert Path(config.database_path).exists()


def test_data_survives_reopen(config: Config) -> None:
    """The container-restart guarantee, exercised directly."""
    first = Database(config.database_path)
    first.init_schema()
    first.ensure_score("NVDA", 88)
    first.apply_score_change("NVDA", 82, reason="guidance cut", source="https://sec.gov/x")
    first.add_event(
        ThesisEvent(ticker="NVDA", dedup_group="g1", headline="Test", classification="WATCH")
    )
    first.dispose()

    second = Database(config.database_path)
    second.init_schema()
    assert second.get_score("NVDA") == 82
    assert len(second.score_history(ticker="NVDA")) == 2
    assert second.recent_events(ticker="NVDA")[0].headline == "Test"
    second.dispose()


def test_unique_url_hash_prevents_duplicate_articles(db: Database) -> None:
    db.add_article(SourceArticle(url="https://a/1", url_hash="h1", content_hash="c1", title="A"))
    assert db.article_exists("h1")
    assert not db.article_exists("h2")


def test_event_unique_per_ticker_and_group(db: Database) -> None:
    db.add_event(ThesisEvent(ticker="NVDA", dedup_group="g", headline="A", classification="INFO"))
    assert db.get_event_by_group("NVDA", "g") is not None
    assert db.get_event_by_group("AVGO", "g") is None


def test_event_article_links_are_retrievable(db: Database) -> None:
    article = db.add_article(
        SourceArticle(
            url="https://reuters.com/a", url_hash="u1", content_hash="c1", title="Story",
            source_domain="reuters.com", source_tier=2, source_score=85,
        )
    )
    event = db.add_event(
        ThesisEvent(ticker="NVDA", dedup_group="g2", headline="Story", classification="WATCH"),
        [article.id],
    )
    sources = db.event_sources(event.id)
    assert [s.url for s in sources] == ["https://reuters.com/a"]


def test_dedup_hash_registration_and_lookup(db: Database) -> None:
    db.register_hashes([("abc", "url"), ("def", "title")], "group-1")
    assert db.find_dedup_group([("def", "title")]) == "group-1"
    assert db.find_dedup_group([("zzz", "title")]) is None


def test_scan_history_records_duration(db: Database) -> None:
    scan_id = db.start_scan("news")
    db.finish_scan(scan_id, "ok", items_fetched=10, items_new=4, events_created=1)
    record = db.last_scan("news")
    assert record is not None
    assert record.items_fetched == 10 and record.status == "ok"
    assert record.duration_seconds >= 0


def test_source_status_tracks_consecutive_failures(db: Database) -> None:
    for _ in range(3):
        db.record_source_result("Feed A", "rss", ok=False, error="timeout", failure_threshold=3)
    status = {s.name: s for s in db.source_statuses()}["Feed A"]
    assert status.consecutive_failures == 3
    assert status.status == "degraded"

    db.record_source_result("Feed A", "rss", ok=True, items=5)
    status = {s.name: s for s in db.source_statuses()}["Feed A"]
    assert status.consecutive_failures == 0 and status.status == "ok"


def test_state_round_trip(db: Database) -> None:
    moment = utcnow()
    db.set_state_time("last_successful_scan", moment)
    stored = db.get_state_time("last_successful_scan")
    assert stored is not None
    assert abs((stored - moment).total_seconds()) < 1
    assert db.get_state("missing", "default") == "default"


def test_alert_cooldown_query(db: Database) -> None:
    assert db.last_critical_alert_at("NVDA") is None
    db.add_alert(Alert(ticker="NVDA", level="CRITICAL", status="sent", body="x"))
    assert db.last_critical_alert_at("NVDA") is not None
    assert db.alerts_since(utcnow() - timedelta(hours=1)) == 1


def test_prune_removes_old_rows_but_keeps_events(db: Database) -> None:
    old = utcnow() - timedelta(days=500)
    db.add_article(
        SourceArticle(url="https://a/old", url_hash="ho", content_hash="co", title="Old",
                      fetched_at=old)
    )
    db.add_event(
        ThesisEvent(ticker="NVDA", dedup_group="gk", headline="Keep", classification="CRITICAL")
    )
    removed = db.prune(retention_days=400)
    assert removed["articles"] == 1
    assert db.recent_events(ticker="NVDA")[0].headline == "Keep"


def test_counts_reflect_stored_rows(db: Database) -> None:
    db.add_event(ThesisEvent(ticker="PG", dedup_group="g9", headline="H", classification="INFO"))
    assert db.counts()["events"] == 1
