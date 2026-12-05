"""Telegram transport: outbound alerts and inbound read-only commands.

Two responsibilities:

* :class:`TelegramNotifier` — sends messages with retry, records every attempt
  in the ``alerts`` table, and enforces the anti-flood rules (per-ticker
  cooldown and an hourly ceiling).
* Command handlers — ``/status``, ``/scores``, ``/watch`` and friends. Every
  command is read-only by construction: none of them can place an order,
  because this process has no brokerage connection of any kind.

If ``TELEGRAM_BOT_TOKEN``/``TELEGRAM_CHAT_ID`` are absent the notifier degrades
to logging the message. The watcher keeps monitoring and keeps history.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Sequence

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, InvalidToken, NetworkError, RetryAfter, TimedOut
from telegram.ext import Application, CommandHandler, ContextTypes

from app import formatting
from app.config import Config
from app.database import Database, to_utc
from app.health import HealthMonitor, fmt_time
from app.i18n import Translator, get_translator
from app.models import Alert, Classification, utcnow

if TYPE_CHECKING:  # pragma: no cover
    from app.thesis_engine import ProcessedEvent

log = logging.getLogger(__name__)


class TelegramNotifier:
    """Outbound messages plus the optional command listener."""

    def __init__(self, config: Config, db: Database, health: HealthMonitor) -> None:
        self.config = config
        self.db = db
        self.health = health
        self.enabled = config.telegram_enabled
        self.chat_id = config.env.telegram_chat_id or ""
        self.t: Translator = get_translator(config.language)
        self.application: Application | None = None
        self._parse_mode = (
            ParseMode.HTML
            if config.app_config.telegram.parse_mode.upper() == "HTML"
            else ParseMode.MARKDOWN_V2
        )

    # -- lifecycle ---------------------------------------------------------
    async def start(self, with_commands: bool | None = None) -> None:
        """Connect to Telegram.

        ``with_commands=False`` skips the updater entirely. One-shot CLI modes
        must use it: polling starts with ``drop_pending_updates=True``, so a
        short-lived process that only wants to *send* something would otherwise
        silently discard messages the user had sent to the bot.
        """
        if not self.enabled:
            self.health.telegram_status = self.t("state.telegram_off")
            log.warning("Telegram disabled — alerts will be logged only")
            return

        commands = (
            self.config.app_config.telegram.commands_enabled
            if with_commands is None
            else with_commands and self.config.app_config.telegram.commands_enabled
        )
        token = self.config.env.telegram_bot_token or ""
        try:
            self.application = Application.builder().token(token).build()
            if commands:
                self._register_handlers(self.application)
            await self.application.initialize()
            await self.application.start()
            if commands:
                await self.application.updater.start_polling(drop_pending_updates=True)
            self.health.telegram_status = self.t("state.connected")
            log.info("telegram started", extra={"commands": commands})
        except InvalidToken:
            self.enabled = False
            self.application = None
            self.health.telegram_status = self.t("state.invalid_token")
            log.error("Telegram token rejected — running without notifications")
        except Exception as exc:
            self.enabled = False
            self.application = None
            self.health.telegram_status = f"error: {type(exc).__name__}"
            log.exception("telegram failed to start — running without notifications")

    async def stop(self) -> None:
        if self.application is None:
            return
        try:
            if self.application.updater and self.application.updater.running:
                await self.application.updater.stop()
            await self.application.stop()
            await self.application.shutdown()
        except Exception:  # pragma: no cover - shutdown best effort
            log.warning("telegram shutdown was not clean", exc_info=True)
        finally:
            self.application = None

    # -- sending -----------------------------------------------------------
    async def send(
        self,
        text: str,
        *,
        level: str = "INFO",
        ticker: str = "",
        kind: str = "event",
        event_id: int | None = None,
    ) -> bool:
        """Send with retry. Always records the attempt; never raises."""
        if not self.enabled or self.application is None:
            log.info(
                "telegram message suppressed (disabled)",
                extra={"level": level, "ticker": ticker, "kind": kind},
            )
            self._record(event_id, ticker, level, kind, text, "suppressed", "telegram disabled")
            return False

        retries = self.config.app_config.telegram.send_retries
        last_error: str | None = None

        for attempt in range(1, retries + 1):
            try:
                await self.application.bot.send_message(
                    chat_id=self.chat_id,
                    text=text,
                    parse_mode=self._parse_mode,
                    disable_web_page_preview=True,
                )
            except RetryAfter as exc:
                last_error = f"rate limited, retry after {exc.retry_after}s"
                await asyncio.sleep(min(float(exc.retry_after) + 1, 60))
            except (TimedOut, NetworkError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                await asyncio.sleep(min(2 ** attempt, 30))
            except Forbidden as exc:
                last_error = f"forbidden: {exc}"
                log.error("telegram rejected the chat id — check TELEGRAM_CHAT_ID")
                break
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                log.warning("telegram send failed", extra={"attempt": attempt, "error": last_error})
                await asyncio.sleep(min(2 ** attempt, 30))
            else:
                self._record(event_id, ticker, level, kind, text, "sent", None)
                self.health.telegram_status = self.t("state.connected")
                log.info("telegram sent", extra={"level": level, "ticker": ticker, "kind": kind})
                return True

        self.health.telegram_status = f"send failing: {last_error}"
        self._record(event_id, ticker, level, kind, text, "failed", last_error)
        log.error("telegram send gave up", extra={"error": last_error, "ticker": ticker})
        return False

    def _record(
        self,
        event_id: int | None,
        ticker: str,
        level: str,
        kind: str,
        body: str,
        status: str,
        error: str | None,
    ) -> None:
        try:
            self.db.add_alert(
                Alert(
                    event_id=event_id,
                    ticker=ticker.upper(),
                    level=level,
                    kind=kind,
                    channel="telegram",
                    status=status,
                    body=body[:6000],
                    error=error,
                )
            )
        except Exception:  # pragma: no cover - never let logging break sending
            log.exception("failed to record alert")

    # -- anti-flood --------------------------------------------------------
    def alert_allowed(self, ticker: str, level: str) -> tuple[bool, str]:
        cfg = self.config.app_config.alerts
        now = utcnow()

        sent_last_hour = self.db.alerts_since(now - timedelta(hours=1))
        if sent_last_hour >= cfg.max_alerts_per_hour:
            return False, f"hourly alert ceiling reached ({cfg.max_alerts_per_hour})"

        if level == Classification.CRITICAL.value:
            last = self.db.last_critical_alert_at(ticker)
            if last is not None and now - last < timedelta(minutes=cfg.per_ticker_cooldown_minutes):
                return False, (
                    f"{ticker} CRITICAL cooldown active "
                    f"({cfg.per_ticker_cooldown_minutes}m)"
                )
        return True, ""

    async def send_event_alert(self, processed: "ProcessedEvent") -> bool:
        """Format and send an immediate alert for one processed event."""
        allowed, reason = self.alert_allowed(processed.ticker, processed.classification.value)
        if not allowed:
            log.info(
                "alert suppressed",
                extra={"ticker": processed.ticker, "reason": reason,
                       "event_id": processed.event_id},
            )
            self.db.update_event_alert_state(processed.event_id, "suppressed")
            return False

        decision = processed.score_decision
        text = formatting.format_alert(
            ticker=processed.ticker,
            classification=processed.classification,
            confidence=processed.analysis.confidence_score,
            severity=processed.analysis.severity_score,
            old_score=decision.old_score,
            new_score=decision.new_score,
            event_summary=processed.analysis.event_summary or processed.headline,
            affected_assumption=processed.analysis.affected_assumption,
            reasoning=processed.analysis.reasoning_summary,
            temporary_or_structural=processed.analysis.temporary_or_structural.value,
            evidence=processed.evidence,
            sources=processed.sources,
            recommended_action=processed.analysis.recommended_action,
            max_sources=self.config.app_config.alerts.max_sources_in_alert,
            lang=self.t,
        )
        ok = await self.send(
            text,
            level=processed.classification.value,
            ticker=processed.ticker,
            kind="event",
            event_id=processed.event_id,
        )
        self.db.update_event_alert_state(processed.event_id, "sent" if ok else "failed")
        return ok

    # -- command handlers --------------------------------------------------
    def _register_handlers(self, application: Application) -> None:
        handlers = {
            "start": self.cmd_help,
            "help": self.cmd_help,
            "status": self.cmd_status,
            "portfolio": self.cmd_portfolio,
            "scores": self.cmd_scores,
            "watch": self.cmd_watch,
            "critical": self.cmd_critical,
            "ticker": self.cmd_ticker,
            "health": self.cmd_health,
        }
        for name, handler in handlers.items():
            application.add_handler(CommandHandler(name, handler))

    def _authorised(self, update: Update) -> bool:
        allowed = set(self.config.app_config.telegram.allowed_chat_ids) or {self.chat_id}
        chat = update.effective_chat
        return chat is not None and str(chat.id) in allowed

    async def _reply(self, update: Update, text: str) -> None:
        if update.effective_message is None:
            return
        await update.effective_message.reply_text(
            text, parse_mode=self._parse_mode, disable_web_page_preview=True
        )

    async def _guard(self, update: Update) -> bool:
        if self._authorised(update):
            return True
        log.warning(
            "unauthorised telegram command",
            extra={"chat_id": getattr(update.effective_chat, "id", None)},
        )
        await self._reply(update, self.t("cmd.unauthorised"))
        return False

    async def cmd_help(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        await self._reply(update, self.t("cmd.help"))

    async def cmd_status(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        snap = self.health.snapshot()
        await self._reply(
            update,
            formatting.format_status(
                uptime=str(snap["uptime"]),
                started_at=str(snap["started_at"]),
                last_scan=str(snap["last_scan"]),
                last_sec_scan=str(snap["last_sec_scan"]),
                last_news_scan=str(snap["last_news_scan"]),
                tickers=len(self.config.thesis.tickers),
                llm_status=str(snap["llm_status"]),
                telegram_status=str(snap["telegram_status"]),
                db_status=str(snap["db_status"]),
                sources_ok=int(snap["sources_ok"]),  # type: ignore[arg-type]
                sources_total=int(snap["sources_total"]),  # type: ignore[arg-type]
                events_24h=int(snap["events_24h"]),  # type: ignore[arg-type]
                alerts_24h=int(snap["alerts_24h"]),  # type: ignore[arg-type]
                lang=self.t,
            ),
        )

    async def cmd_portfolio(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        entries = [
            (t.ticker, t.company_name, t.portfolio_role) for t in self.config.thesis.tickers
        ]
        await self._reply(update, formatting.format_portfolio(entries, lang=self.t))

    async def cmd_scores(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        scores = self.db.all_scores()
        bands = {t: self.config.thesis.band_for(s) for t, s in scores.items()}
        await self._reply(
            update,
            formatting.format_scores(scores, bands, self.config.thesis.symbols, lang=self.t),
        )

    async def cmd_watch(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        events = self.db.recent_events(
            classifications=[Classification.WATCH.value],
            since=utcnow() - timedelta(days=7),
            limit=15,
        )
        await self._reply(
            update,
            formatting.format_event_list(
                "⚠️ " + self.t("cmd.watch.title"), _rows(events), lang=self.t
            ),
        )

    async def cmd_critical(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        events = self.db.recent_events(
            classifications=[Classification.CRITICAL.value],
            since=utcnow() - timedelta(days=30),
            limit=15,
        )
        await self._reply(
            update,
            formatting.format_event_list(
                "🚨 " + self.t("cmd.critical.title"), _rows(events), lang=self.t
            ),
        )

    async def cmd_ticker(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        args: Sequence[str] = ctx.args or []
        if not args:
            await self._reply(update, self.t("cmd.ticker.usage"))
            return

        symbol = args[0].strip().upper()
        thesis = self.config.thesis.get(symbol)
        if thesis is None:
            await self._reply(
                update,
                self.t(
                    "cmd.ticker.unknown",
                    ticker=formatting.esc(symbol),
                    list=", ".join(self.config.thesis.symbols),
                ),
            )
            return

        score = self.db.get_score(symbol) or thesis.thesis_score_initial
        events = self.db.recent_events(ticker=symbol, limit=6)
        history = self.db.score_history(ticker=symbol, limit=6)

        await self._reply(
            update,
            formatting.format_ticker_detail(
                ticker=thesis.ticker,
                company=thesis.company_name,
                role=thesis.portfolio_role,
                score=score,
                band=self.config.thesis.band_for(score),
                thesis=thesis.investment_thesis,
                assumptions=thesis.critical_assumptions,
                recent_events=[
                    (
                        (to_utc(e.created_at) or utcnow()).strftime("%m-%d %H:%M"),
                        e.classification,
                        e.headline,
                    )
                    for e in events
                ],
                history=[
                    (
                        (to_utc(h.timestamp) or utcnow()).strftime("%Y-%m-%d"),
                        h.old_score,
                        h.new_score,
                        h.reason,
                    )
                    for h in history
                ],
                lang=self.t,
            ),
        )

    async def cmd_health(self, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._guard(update):
            return
        report = self.health.check()
        statuses = self.db.source_statuses()
        await self._reply(
            update,
            formatting.format_health(
                uptime=report.uptime_text,
                last_scans=[
                    ("any", fmt_time(report.last_scan, self.t)),
                    ("sec", fmt_time(report.last_sec_scan, self.t)),
                    ("news", fmt_time(report.last_news_scan, self.t)),
                ],
                sources=[
                    (s.name, s.status, s.consecutive_failures, s.last_error or "")
                    for s in statuses
                ],
                db_status=self.t("state.ok" if report.database_ok else "state.error"),
                errors=report.issues + report.warnings + self.health.last_errors[-3:],
                lang=self.t,
            ),
        )


def _rows(events: Sequence[Any]) -> list[tuple[str, str, str, str]]:
    return [
        (
            e.ticker,
            (to_utc(e.created_at) or utcnow()).strftime("%m-%d %H:%M"),
            e.headline,
            e.affected_assumption or e.reasoning_summary[:120],
        )
        for e in events
    ]
