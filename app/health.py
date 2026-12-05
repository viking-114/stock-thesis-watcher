"""Health monitoring and the watchdog alert.

A monitoring system that dies quietly is worse than no monitoring system, so
the watcher watches itself: if no scan has succeeded inside the configured
window, Telegram gets a warning. Cooldown state lives in the database rather
than in memory, so a crash-loop cannot turn into an alert storm.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.config import Config
from app.database import Database, to_utc
from app.i18n import Translator, get_translator
from app.models import utcnow

log = logging.getLogger(__name__)

STATE_STARTED_AT = "process_started_at"
STATE_LAST_SCAN = "last_successful_scan"
STATE_LAST_SCAN_PREFIX = "last_scan_"
STATE_HEALTH_ALERT_AT = "health_alert_sent_at"
STATE_HEALTH_DEGRADED = "health_degraded"


@dataclass
class HealthReport:
    healthy: bool = True
    issues: list[str] = field(default_factory=list)
    last_scan: datetime | None = None
    last_sec_scan: datetime | None = None
    last_news_scan: datetime | None = None
    uptime_seconds: float = 0.0
    database_ok: bool = True
    degraded_sources: list[str] = field(default_factory=list)
    # Warnings are reported but do not make the system unhealthy. Keeping
    # them as a separate list rather than matching on issue text means the
    # health verdict does not depend on the output language.
    warnings: list[str] = field(default_factory=list)

    translator: Translator | None = None

    @property
    def uptime_text(self) -> str:
        return humanize_duration(self.uptime_seconds, self.translator)


class HealthMonitor:
    def __init__(self, config: Config, db: Database) -> None:
        self.config = config
        self.db = db
        self.t: Translator = get_translator(config.language)
        self.started_at = utcnow()
        self.llm_status = self.t("state.not_configured")
        self.telegram_status = self.t("state.not_configured")
        self.last_errors: list[str] = []

    # -- lifecycle ---------------------------------------------------------
    def mark_started(self) -> None:
        self.started_at = utcnow()
        self.db.set_state_time(STATE_STARTED_AT, self.started_at)
        self.db.set_state(STATE_HEALTH_DEGRADED, "0")

    def mark_scan_success(self, scan_type: str) -> None:
        now = utcnow()
        self.db.set_state_time(STATE_LAST_SCAN, now)
        self.db.set_state_time(f"{STATE_LAST_SCAN_PREFIX}{scan_type}", now)

    def record_error(self, message: str) -> None:
        self.last_errors.append(f"{utcnow().strftime('%Y-%m-%d %H:%M')} {message}")
        del self.last_errors[:-20]

    # -- queries -----------------------------------------------------------
    def last_scan_time(self, scan_type: str | None = None) -> datetime | None:
        key = f"{STATE_LAST_SCAN_PREFIX}{scan_type}" if scan_type else STATE_LAST_SCAN
        return self.db.get_state_time(key)

    def uptime_seconds(self) -> float:
        return (utcnow() - self.started_at).total_seconds()

    def check(self) -> HealthReport:
        cfg = self.config.app_config.health
        now = utcnow()
        report = HealthReport(uptime_seconds=self.uptime_seconds(), translator=self.t)

        report.database_ok = self.db.healthy()
        if not report.database_ok:
            report.issues.append(self.t("health.issue.database"))

        report.last_scan = self.last_scan_time()
        report.last_sec_scan = self.last_scan_time("sec")
        report.last_news_scan = self.last_scan_time("news")

        grace = timedelta(minutes=cfg.stale_scan_threshold_minutes)
        if report.last_scan is None:
            if now - self.started_at > grace:
                report.issues.append(
                    self.t(
                        "health.issue.no_scan_since_start",
                        ago=self.t(
                            "time.ago",
                            d=humanize_duration(report.uptime_seconds, self.t),
                        ),
                    )
                )
        elif now - report.last_scan > grace:
            report.issues.append(
                self.t(
                    "health.issue.stale_scan",
                    duration=humanize_duration(
                        (now - report.last_scan).total_seconds(), self.t
                    ),
                    minutes=cfg.stale_scan_threshold_minutes,
                )
            )

        sec_grace = timedelta(minutes=cfg.stale_sec_threshold_minutes)
        if self.config.app_config.sec.enabled:
            if report.last_sec_scan is not None and now - report.last_sec_scan > sec_grace:
                report.issues.append(
                    self.t(
                        "health.issue.stale_sec",
                        duration=humanize_duration(
                            (now - report.last_sec_scan).total_seconds(), self.t
                        ),
                    )
                )

        degraded = self.db.degraded_sources()
        report.degraded_sources = [s.name for s in degraded]
        if degraded:
            # A warning, not a failure: the multi-source design exists so that
            # some sources can be down without blinding the system.
            report.warnings.append(
                self.t(
                    "health.issue.degraded",
                    n=len(degraded),
                    names=", ".join(sorted(report.degraded_sources)[:5]),
                )
            )

        report.healthy = not report.issues
        return report

    # -- alert gating ------------------------------------------------------
    def should_send_alert(self, report: HealthReport) -> bool:
        """True only when unhealthy and outside the cooldown window."""
        if report.healthy:
            return False
        last = self.db.get_state_time(STATE_HEALTH_ALERT_AT)
        cooldown = timedelta(minutes=self.config.app_config.health.alert_cooldown_minutes)
        if last is not None and utcnow() - last < cooldown:
            log.debug("health alert suppressed by cooldown")
            return False
        return True

    def mark_alert_sent(self) -> None:
        self.db.set_state_time(STATE_HEALTH_ALERT_AT)
        self.db.set_state(STATE_HEALTH_DEGRADED, "1")

    def was_degraded(self) -> bool:
        return self.db.get_state(STATE_HEALTH_DEGRADED, "0") == "1"

    def mark_recovered(self) -> None:
        self.db.set_state(STATE_HEALTH_DEGRADED, "0")

    # -- reporting ---------------------------------------------------------
    def snapshot(self) -> dict[str, object]:
        report = self.check()
        counts = self.db.counts()
        statuses = self.db.source_statuses()
        since = utcnow() - timedelta(hours=24)
        events_24h = len(self.db.recent_events(since=since, limit=500))

        return {
            "uptime": report.uptime_text,
            "started_at": fmt_time(self.started_at, self.t),
            "last_scan": fmt_time(report.last_scan, self.t),
            "last_sec_scan": fmt_time(report.last_sec_scan, self.t),
            "last_news_scan": fmt_time(report.last_news_scan, self.t),
            "db_status": self.t("state.ok" if report.database_ok else "state.error"),
            "llm_status": self.llm_status,
            "telegram_status": self.telegram_status,
            "sources_ok": sum(1 for s in statuses if s.status == "ok"),
            "sources_total": len(statuses),
            "events_24h": events_24h,
            "alerts_24h": self.db.alerts_since(since),
            "counts": counts,
            "issues": report.issues + report.warnings,
        }


def humanize_duration(seconds: float, t: Translator | None = None) -> str:
    t = t or get_translator()
    sep = "" if t.is_cjk else " "
    d, h, m, s = t("time.day"), t("time.hour"), t("time.minute"), t("time.second")
    seconds = int(max(0, seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}{d}{sep}{hours}{h}{sep}{minutes}{m}"
    if hours:
        return f"{hours}{h}{sep}{minutes}{m}"
    if minutes:
        return f"{minutes}{m}{sep}{secs}{s}"
    return f"{secs}{s}"


def fmt_time(value: datetime | None, t: Translator | None = None) -> str:
    t = t or get_translator()
    value = to_utc(value)
    if value is None:
        return t("time.never")
    ago = t("time.ago", d=humanize_duration((utcnow() - value).total_seconds(), t))
    return f"{value.strftime('%Y-%m-%d %H:%M UTC')} ({ago})"
