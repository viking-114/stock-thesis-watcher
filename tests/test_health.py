"""Health monitoring, watchdog cooldown and alert anti-flood rules."""

from __future__ import annotations

from datetime import timedelta

from app.config import Config
from app.database import Database
from app.health import HealthMonitor, humanize_duration
from app.i18n import get_translator
from app.models import Alert, utcnow


def monitor(config: Config, db: Database) -> HealthMonitor:
    health = HealthMonitor(config, db)
    health.mark_started()
    return health


def test_fresh_start_is_healthy(config: Config, db: Database) -> None:
    report = monitor(config, db).check()
    assert report.healthy
    assert report.database_ok


def test_successful_scan_is_recorded(config: Config, db: Database) -> None:
    health = monitor(config, db)
    health.mark_scan_success("sec")
    assert health.last_scan_time() is not None
    assert health.last_scan_time("sec") is not None
    assert health.last_scan_time("news") is None


def test_stale_scan_triggers_an_issue(config: Config, db: Database) -> None:
    health = monitor(config, db)
    stale = utcnow() - timedelta(
        minutes=config.app_config.health.stale_scan_threshold_minutes + 10
    )
    db.set_state_time("last_successful_scan", stale)

    report = health.check()
    assert not report.healthy
    # Issue text is localised, so match on the catalogue entry, not on English.
    stem = get_translator(config.language)("health.issue.stale_scan").split("{")[0]
    assert any(stem in issue for issue in report.issues)


def test_startup_grace_period_before_alerting(config: Config, db: Database) -> None:
    """A container that has just booted must not immediately alert."""
    health = monitor(config, db)
    report = health.check()
    assert report.last_scan is None
    assert report.healthy


def test_degraded_sources_warn_but_do_not_fail_the_system(
    config: Config, db: Database
) -> None:
    health = monitor(config, db)
    health.mark_scan_success("news")
    for _ in range(config.app_config.health.source_failure_threshold):
        db.record_source_result(
            "Dead Feed", "rss", ok=False, error="404",
            failure_threshold=config.app_config.health.source_failure_threshold,
        )

    report = health.check()
    assert "Dead Feed" in report.degraded_sources
    assert report.warnings, "a degraded source must still be reported"
    assert report.healthy, "one dead feed must not mark the whole system unhealthy"
    assert not report.issues, "a degraded source is a warning, not a blocking issue"


def test_health_alert_respects_cooldown(config: Config, db: Database) -> None:
    health = monitor(config, db)
    db.set_state_time(
        "last_successful_scan",
        utcnow() - timedelta(minutes=config.app_config.health.stale_scan_threshold_minutes + 30),
    )
    report = health.check()

    assert health.should_send_alert(report) is True
    health.mark_alert_sent()
    assert health.should_send_alert(report) is False, "cooldown was not applied"


def test_recovery_is_detected(config: Config, db: Database) -> None:
    health = monitor(config, db)
    health.mark_alert_sent()
    assert health.was_degraded() is True
    health.mark_recovered()
    assert health.was_degraded() is False


def test_snapshot_is_serialisable(config: Config, db: Database) -> None:
    health = monitor(config, db)
    health.mark_scan_success("news")
    snapshot = health.snapshot()
    for key in ("uptime", "last_scan", "db_status", "events_24h", "alerts_24h"):
        assert key in snapshot


def test_humanize_duration() -> None:
    assert humanize_duration(45) == "45s"
    assert humanize_duration(3700).startswith("1h")
    assert humanize_duration(90000).startswith("1d")


# --- anti-flood ------------------------------------------------------------


def test_per_ticker_critical_cooldown(config: Config, db: Database) -> None:
    from app.telegram_bot import TelegramNotifier

    notifier = TelegramNotifier(config, db, HealthMonitor(config, db))
    allowed, _ = notifier.alert_allowed("NVDA", "CRITICAL")
    assert allowed

    db.add_alert(Alert(ticker="NVDA", level="CRITICAL", status="sent", body="x"))
    allowed, reason = notifier.alert_allowed("NVDA", "CRITICAL")
    assert not allowed and "cooldown" in reason

    other, _ = notifier.alert_allowed("AVGO", "CRITICAL")
    assert other, "cooldown must be per ticker"


def test_hourly_alert_ceiling(config: Config, db: Database) -> None:
    from app.telegram_bot import TelegramNotifier

    notifier = TelegramNotifier(config, db, HealthMonitor(config, db))
    for i in range(config.app_config.alerts.max_alerts_per_hour):
        db.add_alert(Alert(ticker=f"T{i}", level="WATCH", status="sent", body="x"))

    allowed, reason = notifier.alert_allowed("PG", "CRITICAL")
    assert not allowed and "ceiling" in reason
