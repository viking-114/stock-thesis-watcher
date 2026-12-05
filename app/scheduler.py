"""Job scheduling and the scan cycles.

Four recurring scans (SEC, IR, news, industry), a health check, a daily summary
and a nightly prune. Every job is wrapped so that an exception is logged and
the schedule survives — a monitoring service that stops scheduling because one
feed returned HTML is not a monitoring service.

Sources that keep failing are put on a timed backoff instead of being polled
every cycle, which keeps a dead endpoint from consuming the whole scan window.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app import formatting
from app.config import Config
from app.database import Database, to_utc
from app.health import HealthMonitor
from app.llm.analyzer import HeuristicAnalyzer, LlmAnalyzer
from app.models import Classification, RawItem, utcnow
from app.scoring import ScoringEngine
from app.sources.base import HttpClient, Source, SourceResult, collect_all
from app.sources.ir import IrPageSource
from app.sources.news_api import NewsApiSource
from app.sources.rss import RssSource
from app.sources.sec import build_sec_source
from app.telegram_bot import TelegramNotifier
from app.thesis_engine import ProcessedEvent, ThesisEngine

log = logging.getLogger(__name__)

SCAN_TYPES = ("sec", "ir", "news", "industry")


class Watcher:
    """Owns the runtime: sources, engine, notifier and the schedule."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.db = Database(config.database_path)
        self.health = HealthMonitor(config, self.db)
        self.http = HttpClient(
            user_agent=config.user_agent,
            timeout_seconds=config.app_config.http.timeout_seconds,
            connect_timeout_seconds=config.app_config.http.connect_timeout_seconds,
            max_retries=config.app_config.http.max_retries,
            backoff_base_seconds=config.app_config.http.backoff_base_seconds,
            backoff_max_seconds=config.app_config.http.backoff_max_seconds,
            verify_ssl=config.app_config.http.verify_ssl,
            max_concurrency=config.app_config.scheduling.max_concurrent_fetches,
        )
        self.scoring = ScoringEngine(
            self.db, config.app_config.scoring, config.thesis, config.timezone
        )
        self.analyzer = self._build_analyzer()
        self.engine = ThesisEngine(config, self.db, self.analyzer, self.scoring)
        self.notifier = TelegramNotifier(config, self.db, self.health)
        self.sources: dict[str, list[Source]] = {}
        self.scheduler: AsyncIOScheduler | None = None
        self._scan_locks = {name: asyncio.Lock() for name in SCAN_TYPES}

    # -- construction ------------------------------------------------------
    def _build_analyzer(self) -> LlmAnalyzer | HeuristicAnalyzer:
        heuristic = HeuristicAnalyzer()
        if not self.config.llm_enabled:
            log.warning(
                "LLM disabled (no OPENAI_API_KEY or llm.enabled=false) — "
                "using the deterministic heuristic analyzer"
            )
            self.health.llm_status = self.health.t("state.llm_off")
            return heuristic
        self.health.llm_status = self.health.t(
            "state.llm_on", model=self.config.app_config.llm.model
        )
        return LlmAnalyzer(
            http=self.http,
            config=self.config.app_config.llm,
            api_key=self.config.env.openai_api_key or "",
            base_url=self.config.llm_base_url,
            fallback=heuristic,
        )

    def build_sources(self) -> dict[str, list[Source]]:
        """Construct every configured source, grouped by scan category."""
        sources: dict[str, list[Source]] = {name: [] for name in SCAN_TYPES}

        # --- Tier 1: SEC ---------------------------------------------------
        if self.config.app_config.sec.enabled:
            ciks = {t.ticker: t.cik for t in self.config.thesis.tickers}
            sources["sec"].append(
                build_sec_source(self.http, self.config.app_config.sec, ciks)
            )

        # --- Tier 1: per-ticker IR pages and company/regulator feeds -------
        for thesis in self.config.thesis.tickers:
            for entry in thesis.primary_sources:
                if entry.type == "sec" or not entry.url:
                    continue
                direct = entry.attribution == "direct"
                if entry.type == "ir":
                    sources["ir"].append(
                        IrPageSource(
                            name=f"{entry.name}",
                            url=entry.url,
                            ticker=thesis.ticker,
                            http=self.http,
                        )
                    )
                else:  # company or regulator RSS
                    sources["ir"].append(
                        RssSource(
                            name=entry.name,
                            url=entry.url,
                            http=self.http,
                            category="ir",
                            is_primary_source=True,
                            hint_tickers=[thesis.ticker] if direct else [],
                            restrict_tickers=[thesis.ticker],
                        )
                    )

        # --- Tier 2/3: general and industry feeds --------------------------
        for feed in self.config.app_config.feeds:
            if not feed.enabled:
                continue
            category = "industry" if feed.category == "industry" else "news"
            sources[category].append(
                RssSource(
                    name=feed.name,
                    url=feed.url,
                    http=self.http,
                    category=category,
                    restrict_tickers=feed.tickers,
                )
            )

        # --- Optional: NewsAPI --------------------------------------------
        if self.config.news_api_enabled:
            cfg = self.config.app_config.news_api
            for thesis in self.config.thesis.tickers:
                terms = [thesis.company_name] + thesis.keywords.strong[:3]
                sources["news"].append(
                    NewsApiSource(
                        ticker=thesis.ticker,
                        query_terms=terms,
                        api_key=self.config.env.news_api_key or "",
                        http=self.http,
                        base_url=cfg.base_url,
                        page_size=cfg.page_size,
                        lookback_hours=cfg.lookback_hours,
                        language=cfg.language,
                    )
                )

        counts = {k: len(v) for k, v in sources.items()}
        log.info("sources built", extra=counts)
        return sources

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        self.db.init_schema()
        self.scoring.bootstrap()
        self.health.mark_started()
        self.sources = self.build_sources()
        await self.notifier.start()

        tz = ZoneInfo(self.config.timezone)
        sched = self.config.app_config.scheduling
        self.scheduler = AsyncIOScheduler(timezone=tz)

        intervals = {
            "sec": sched.sec_interval_minutes,
            "ir": sched.ir_interval_minutes,
            "news": sched.news_interval_minutes,
            "industry": sched.industry_interval_minutes,
        }
        for scan_type, minutes in intervals.items():
            if not self.sources.get(scan_type):
                log.info("no sources for scan type, not scheduling", extra={"scan": scan_type})
                continue
            self.scheduler.add_job(
                self.run_scan,
                IntervalTrigger(minutes=minutes, jitter=sched.jitter_seconds),
                args=[scan_type],
                id=f"scan_{scan_type}",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=120,
                next_run_time=datetime.now(tz) + timedelta(seconds=10 * (SCAN_TYPES.index(scan_type) + 1)),
            )

        self.scheduler.add_job(
            self.run_health_check,
            IntervalTrigger(minutes=sched.health_check_interval_minutes),
            id="health_check",
            max_instances=1,
            coalesce=True,
        )
        self.scheduler.add_job(
            self.send_daily_summary,
            CronTrigger(
                hour=sched.daily_summary_hour, minute=sched.daily_summary_minute, timezone=tz
            ),
            id="daily_summary",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
        self.scheduler.add_job(
            self.run_prune,
            CronTrigger(hour=self.config.app_config.database.prune_hour, minute=17, timezone=tz),
            id="prune",
            max_instances=1,
        )

        self.scheduler.start()
        log.info(
            "scheduler started",
            extra={
                "timezone": self.config.timezone,
                "jobs": [j.id for j in self.scheduler.get_jobs()],
                "tickers": len(self.config.thesis.tickers),
            },
        )

    async def stop(self) -> None:
        log.info("shutting down")
        if self.scheduler is not None:
            self.scheduler.shutdown(wait=False)
            self.scheduler = None
        await self.notifier.stop()
        await self.http.aclose()
        self.db.dispose()
        log.info("shutdown complete")

    # -- scanning ----------------------------------------------------------
    def active_sources(self, scan_type: str) -> list[Source]:
        """Skip sources that are on failure backoff."""
        cfg = self.config.app_config.health
        statuses = {s.name: s for s in self.db.source_statuses()}
        window = timedelta(minutes=cfg.source_backoff_minutes)
        now = utcnow()

        active: list[Source] = []
        for source in self.sources.get(scan_type, []):
            status = statuses.get(source.name)
            if status and status.status == "degraded":
                last_failure = to_utc(status.last_failure)
                if last_failure and now - last_failure < window:
                    log.debug("source on backoff, skipping", extra={"source": source.name})
                    continue
            active.append(source)
        return active

    async def run_scan(self, scan_type: str) -> None:
        """One full cycle for one category. Never raises."""
        lock = self._scan_locks.setdefault(scan_type, asyncio.Lock())
        if lock.locked():
            log.warning("previous scan still running, skipping", extra={"scan": scan_type})
            return

        async with lock:
            scan_id = self.db.start_scan(scan_type)
            try:
                sources = self.active_sources(scan_type)
                if not sources:
                    self.db.finish_scan(scan_id, "ok")
                    return

                results = await collect_all(sources)
                items = self._record_results(results)

                stored, pipeline = self.engine.ingest(items)
                pipeline = await self.engine.analyse(stored, pipeline)
                await self._dispatch(pipeline.events)

                self.db.finish_scan(
                    scan_id,
                    "ok",
                    items_fetched=len(items),
                    items_new=pipeline.items_new,
                    events_created=len(pipeline.events),
                    error="; ".join(pipeline.errors[:3]) or None,
                )
                self.health.mark_scan_success(scan_type)
                log.info(
                    "scan complete",
                    extra={
                        "scan": scan_type,
                        "sources": len(sources),
                        "fetched": len(items),
                        "new": pipeline.items_new,
                        "duplicates": pipeline.duplicates,
                        "unattributed": pipeline.unattributed,
                        "events": len(pipeline.events),
                    },
                )
            except asyncio.CancelledError:
                self.db.finish_scan(scan_id, "cancelled")
                raise
            except Exception as exc:
                log.exception("scan failed", extra={"scan": scan_type})
                self.health.record_error(f"{scan_type} scan: {type(exc).__name__}: {exc}")
                self.db.finish_scan(scan_id, "error", error=str(exc))

    def _record_results(self, results: Sequence[SourceResult]) -> list[RawItem]:
        items: list[RawItem] = []
        threshold = self.config.app_config.health.source_failure_threshold
        for result in results:
            self.db.record_source_result(
                name=result.source_name,
                provider=result.provider,
                ok=result.ok,
                items=len(result.items),
                error=result.error,
                failure_threshold=threshold,
            )
            if result.ok:
                items.extend(result.items)
            else:
                self.health.record_error(f"{result.source_name}: {result.error}")
                log.warning(
                    "source failed",
                    extra={"source": result.source_name, "error": result.error},
                )
        return items

    async def _dispatch(self, events: Sequence[ProcessedEvent]) -> None:
        """Send immediate alerts; everything else waits for the daily summary."""
        for event in events:
            if event.needs_immediate_alert:
                await self.notifier.send_event_alert(event)
            elif event.classification is Classification.INFO:
                self.db.update_event_alert_state(event.event_id, "none")
            else:
                self.db.update_event_alert_state(event.event_id, "pending")

    # -- daily summary -----------------------------------------------------
    async def send_daily_summary(self) -> None:
        try:
            text, event_ids = self.build_daily_summary()
            sent = await self.notifier.send(text, level="SUMMARY", kind="daily_summary")
            if sent:
                self.db.mark_summarised(event_ids)
            log.info("daily summary dispatched", extra={"events": len(event_ids), "sent": sent})
        except Exception:
            log.exception("daily summary failed")

    def build_daily_summary(self) -> tuple[str, list[int]]:
        tz = ZoneInfo(self.config.timezone)
        since = utcnow() - timedelta(hours=24)

        criticals = self.db.recent_events(
            classifications=[Classification.CRITICAL.value], since=since, limit=20
        )
        watches = self.db.recent_events(
            classifications=[Classification.WATCH.value], since=since, limit=20
        )
        positives = self.db.recent_events(
            classifications=[Classification.POSITIVE.value], since=since, limit=20
        )
        # Only real movements. The bootstrap rows (old == new) are audit trail,
        # not news.
        history = [
            h for h in self.db.score_history(since=since, limit=50)
            if h.new_score != h.old_score
        ]

        scores = self.db.all_scores()
        report = self.health.check()
        statuses = self.db.source_statuses()
        t = self.health.t
        health_lines = [
            f"{t('health.uptime')} {report.uptime_text}; "
            f"{t('health.last_scan')} {_ago(report.last_scan, t)}",
            f"{t('status.sources_ok')} "
            f"{sum(1 for s in statuses if s.status == 'ok')}/{len(statuses)}",
        ]
        if report.degraded_sources:
            health_lines.append(
                t("summary.degraded",
                  names=", ".join(sorted(report.degraded_sources)[:4]))
            )
        if not self.config.llm_enabled:
            health_lines.append(t("summary.llm_off"))

        upcoming = [
            (t.ticker, t.next_earnings_date)
            for t in self.config.thesis.tickers
            if t.next_earnings_date
        ]

        text = formatting.format_daily_summary(
            generated_at=datetime.now(tz),
            scores=scores,
            score_changes=[
                (h.ticker, h.old_score, h.new_score, h.reason[:120]) for h in history
            ],
            # Prefer the analyzer's summary: it is written in the configured
            # language, whereas the headline is whatever the wire published.
            watch_events=[_row(e) for e in watches],
            positive_events=[_row(e) for e in positives],
            critical_events=[_row(e) for e in criticals],
            upcoming_earnings=sorted(upcoming, key=lambda x: x[1] or ""),
            health_lines=health_lines,
            portfolio_order=self.config.thesis.symbols,
            show_commands=self.config.app_config.telegram.help_footer_in_summary,
            lang=self.health.t,
        )
        event_ids = [e.id for e in list(criticals) + list(watches) + list(positives)]
        return text, event_ids

    # -- health and housekeeping -------------------------------------------
    async def run_health_check(self) -> None:
        try:
            report = self.health.check()
            if self.health.should_send_alert(report):
                await self.notifier.send(
                    formatting.format_health_alert(
                        reasons=report.issues + report.warnings,
                        last_scan=_ago(report.last_scan, self.health.t),
                        uptime=report.uptime_text,
                        lang=self.health.t,
                    ),
                    level="HEALTH",
                    kind="health_alert",
                )
                self.health.mark_alert_sent()
            elif report.healthy and self.health.was_degraded():
                if self.config.app_config.health.recovery_notice:
                    await self.notifier.send(
                        formatting.format_health_recovery(
                            report.uptime_text, lang=self.health.t
                        ),
                        level="HEALTH",
                        kind="health_recovery",
                    )
                self.health.mark_recovered()
        except Exception:
            log.exception("health check failed")

    async def run_prune(self) -> None:
        try:
            removed = self.db.prune(self.config.app_config.database.retention_days)
            log.info("prune complete", extra=removed)
        except Exception:
            log.exception("prune failed")

    async def run_once(self, scan_types: Sequence[str] = SCAN_TYPES) -> None:
        """Manual single pass — used by ``--once`` for smoke testing a deployment."""
        for scan_type in scan_types:
            if self.sources.get(scan_type):
                await self.run_scan(scan_type)


def _row(event) -> tuple[str, str, str]:  # type: ignore[no-untyped-def]
    """One summary line: the localised summary first, headline as fallback."""
    return (event.ticker, event.event_summary or event.headline, event.affected_assumption)


def _ago(value: datetime | None, t=None) -> str:  # type: ignore[no-untyped-def]
    from app.health import fmt_time

    return fmt_time(value, t)
