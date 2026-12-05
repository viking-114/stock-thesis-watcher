"""Telegram message templates.

Pure functions, no transport, no I/O — so the exact wording of an alert can be
asserted in tests. Output uses Telegram HTML parse mode, so every piece of
external text is escaped.

All static wording comes from :mod:`app.i18n`, so the output language is a
configuration value rather than a property of the code. Free text inside a
message (event summary, reasoning) is written by the analyzer, which is
instructed to use the same language.

Nothing in here ever emits a trading instruction.
"""

from __future__ import annotations

import html
from datetime import datetime
from typing import Iterable, Sequence

from app.i18n import DEFAULT_LANGUAGE, Translator, get_translator
from app.llm.prompts import SourceDescriptor
from app.models import Classification, EvidenceAssessment, RecommendedAction

MAX_MESSAGE_LENGTH = 4000  # Telegram's hard limit is 4096

_LEVEL_EMOJI = {
    Classification.CRITICAL: "🚨",
    Classification.WATCH: "⚠️",
    Classification.POSITIVE: "✅",
    Classification.INFO: "ℹ️",
}


def esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def truncate(text: str, limit: int = MAX_MESSAGE_LENGTH) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 20].rstrip() + "\n…(truncated)"


def _t(lang: str | Translator | None) -> Translator:
    return lang if isinstance(lang, Translator) else get_translator(lang)


def em(text: str, t: Translator) -> str:
    """Inline de-emphasis.

    CJK typefaces have no italic cut, so a client asked for italics obliques
    the glyphs mechanically and the result looks broken. Latin text gets real
    italics; CJK text is simply left upright.
    """
    return text if t.is_cjk else f"<i>{text}</i>"


def sub(text: str, t: Translator, indent: str = "  ") -> str:
    """A secondary line hanging under its heading line.

    Latin uses italics; CJK uses a hanging marker, which reads as clearly as
    italics do in Latin script and does not deform the glyphs.
    """
    return f"{indent}↳ {text}" if t.is_cjk else f"{indent}<i>{text}</i>"


def band_label(band: str, t: Translator) -> str:
    """Score band from thesis.yaml, localised. Unknown bands pass through."""
    localised = t(f"band.{band}")
    return band if localised == f"band.{band}" else localised


def level_label(classification: Classification, t: Translator) -> str:
    """``CRITICAL`` in English, ``严重 (CRITICAL)`` in Chinese.

    The English token is kept in non-English output on purpose: it is the value
    stored in the database and shown by ``/critical``, so keeping it visible
    means what you read in an alert matches what you can search for.
    """
    localised = t(f"level.{classification.value}")
    if localised == classification.value:
        return classification.value
    return f"{localised} ({classification.value})"


def format_sources(
    sources: Sequence[SourceDescriptor], limit: int = 4,
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    t = _t(lang)
    if not sources:
        return "  " + t("alert.no_sources")
    lines = []
    for index, source in enumerate(sources[:limit], start=1):
        label = esc(source.name or source.domain or "source")
        lines.append(f'  {index}. <a href="{esc(source.url)}">{label}</a> [T{source.tier}]')
    if len(sources) > limit:
        lines.append("  " + t("alert.more_sources", n=len(sources) - limit))
    return "\n".join(lines)


def format_score_line(old: int, new: int, lang: str | Translator | None = DEFAULT_LANGUAGE) -> str:
    t = _t(lang)
    if old == new:
        return f"{old} ({t('score.unchanged')})"
    direction = "▼" if new < old else "▲"
    return f"{old} → {new} {direction}"


def format_alert(
    *,
    ticker: str,
    classification: Classification,
    confidence: int,
    severity: int,
    old_score: int,
    new_score: int,
    event_summary: str,
    affected_assumption: str,
    reasoning: str,
    temporary_or_structural: str,
    evidence: EvidenceAssessment | None,
    sources: Sequence[SourceDescriptor],
    recommended_action: RecommendedAction,
    max_sources: int = 4,
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    """Immediate alert (CRITICAL, or an unusually important POSITIVE)."""
    t = _t(lang)
    emoji = _LEVEL_EMOJI.get(classification, "ℹ️")
    title = t(
        "alert.title.critical" if classification is Classification.CRITICAL
        else "alert.title.update"
    )

    parts = [
        f"{emoji} <b>{title}</b>",
        "",
        f"<b>{t('field.ticker')}:</b> {esc(ticker)}",
        f"<b>{t('field.level')}:</b> {level_label(classification, t)}",
        f"<b>{t('field.confidence')}:</b> {confidence}/100",
        f"<b>{t('field.severity')}:</b> {severity}/100",
        f"<b>{t('field.thesis_score')}:</b> {format_score_line(old_score, new_score, t)}",
        "",
        f"<b>{t('section.event')}:</b>",
        esc(event_summary or t("alert.no_summary")),
    ]

    if affected_assumption:
        parts += ["", f"<b>{t('section.affected')}:</b>", esc(affected_assumption)]

    if reasoning:
        parts += ["", f"<b>{t('section.why')}:</b>", esc(reasoning)]

    assessment = t(f"nature.{temporary_or_structural}") if temporary_or_structural in (
        "structural", "temporary", "unclear"
    ) else t("nature.unclear")
    if evidence is not None and evidence.note:
        assessment = f"{assessment}\n{esc(evidence.note)}"
    parts += ["", f"<b>{t('section.assessment')}:</b>", assessment]

    parts += ["", f"<b>{t('section.sources')}:</b>", format_sources(sources, max_sources, t)]
    parts += ["", f"<b>{t('field.action')}:</b> {t('action.' + recommended_action.value)}"]
    parts += ["", em(t("alert.disclaimer"), t)]

    return truncate("\n".join(parts))


def format_daily_summary(
    *,
    generated_at: datetime,
    scores: dict[str, int],
    score_changes: Sequence[tuple[str, int, int, str]],
    watch_events: Sequence[tuple[str, str, str]],
    positive_events: Sequence[tuple[str, str, str]],
    critical_events: Sequence[tuple[str, str, str]],
    upcoming_earnings: Sequence[tuple[str, str]],
    health_lines: Sequence[str],
    portfolio_order: Iterable[str] | None = None,
    show_commands: bool = True,
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    """The once-a-day digest. Everything non-urgent lands here."""
    t = _t(lang)
    dash = " — " if not t.is_cjk else " —— "
    parts = [
        f"📊 <b>{t('summary.title')}</b>",
        em(generated_at.strftime("%Y-%m-%d %H:%M %Z"), t),
        "",
    ]

    nothing_material = not (score_changes or watch_events or positive_events or critical_events)

    def block(emoji: str, heading: str, rows: Sequence[tuple[str, str, str]]) -> None:
        if not rows:
            return
        parts.append(f"{emoji} <b>{heading}</b>" if emoji else f"<b>{heading}</b>")
        for ticker, headline, note in rows:
            parts.append(f"<b>{esc(ticker)}</b>{dash}{esc(headline)}")
            if note:
                parts.append(sub(esc(note), t))
        parts.append("")

    block("🚨", t("summary.critical"), critical_events)

    if score_changes:
        parts.append(f"<b>{t('summary.score_changes')}</b>")
        for ticker, old, new, reason in score_changes:
            parts.append(
                f"<b>{esc(ticker)}</b> {format_score_line(old, new, t)}{dash}{esc(reason)}"
            )
        parts.append("")

    block("⚠️", t("summary.watch"), watch_events)
    block("✅", t("summary.positive"), positive_events)

    if nothing_material:
        parts += [t("summary.nothing"), ""]

    if scores:
        parts.append(f"<b>{t('summary.scores')}</b>")
        order = list(portfolio_order) if portfolio_order else sorted(scores)
        parts.append("  " + "  ".join(f"{esc(x)} {scores[x]}" for x in order if x in scores))
        parts.append("")

    if upcoming_earnings:
        parts.append(f"<b>{t('summary.earnings')}</b>")
        for ticker, date in upcoming_earnings:
            parts.append(f"  {esc(ticker)}: {esc(date)}")
        parts.append("")

    if health_lines:
        parts.append(f"<b>{t('summary.system')}</b>")
        parts += [f"  {esc(line)}" for line in health_lines]

    if show_commands:
        parts += ["", f"<b>{t('summary.commands.title')}</b>"]
        parts += [f"  {line}" for line in t("summary.commands.body").split("\n")]

    return truncate("\n".join(parts))


def format_health_alert(
    reasons: Sequence[str], last_scan: str, uptime: str,
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    t = _t(lang)
    body = "\n".join(f"  • {esc(r)}" for r in reasons)
    return truncate(
        f"⚠️ <b>{t('health.alert.title')}</b>\n\n"
        f"{t('health.alert.body')}\n\n"
        f"{body}\n\n"
        f"<b>{t('health.last_scan')}:</b> {esc(last_scan)}\n"
        f"<b>{t('health.uptime')}:</b> {esc(uptime)}"
    )


def format_health_recovery(
    uptime: str, lang: str | Translator | None = DEFAULT_LANGUAGE
) -> str:
    t = _t(lang)
    return (
        f"✅ <b>{t('health.recovered.title')}</b>\n"
        f"{t('health.recovered.body', uptime=esc(uptime))}"
    )


def format_status(
    *,
    uptime: str,
    started_at: str,
    last_scan: str,
    last_sec_scan: str,
    last_news_scan: str,
    tickers: int,
    llm_status: str,
    telegram_status: str,
    db_status: str,
    sources_ok: int,
    sources_total: int,
    events_24h: int,
    alerts_24h: int,
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    t = _t(lang)
    return truncate(
        f"🩺 <b>{t('status.title')}</b>\n\n"
        f"<b>{t('health.uptime')}:</b> {esc(uptime)}\n"
        f"<b>{t('status.started')}:</b> {esc(started_at)}\n"
        f"<b>{t('status.tickers')}:</b> {tickers}\n\n"
        f"<b>{t('health.last_scan')}:</b> {esc(last_scan)}\n"
        f"<b>{t('status.last_sec')}:</b> {esc(last_sec_scan)}\n"
        f"<b>{t('status.last_news')}:</b> {esc(last_news_scan)}\n\n"
        f"<b>{t('status.database')}:</b> {esc(db_status)}\n"
        f"<b>{t('status.telegram')}:</b> {esc(telegram_status)}\n"
        f"<b>{t('status.llm')}:</b> {esc(llm_status)}\n"
        f"<b>{t('status.sources_ok')}:</b> {sources_ok}/{sources_total}\n\n"
        f"<b>{t('status.events_24h')}:</b> {events_24h}\n"
        f"<b>{t('status.alerts_24h')}:</b> {alerts_24h}"
    )


def format_scores(
    scores: dict[str, int], bands: dict[str, str], order: Iterable[str] | None = None,
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    t = _t(lang)
    if not scores:
        return t("cmd.scores.empty")
    lines = [f"📈 <b>{t('cmd.scores.title')}</b>", ""]
    for ticker in [x for x in (order or sorted(scores)) if x in scores]:
        lines.append(
            f"<b>{esc(ticker)}</b>  {scores[ticker]:>3}  "
            + em(esc(band_label(bands.get(ticker, ""), t)), t)
        )
    lines += ["", em(t("cmd.scores.legend"), t)]
    return truncate("\n".join(lines))


def format_portfolio(
    entries: Sequence[tuple[str, str, str]], lang: str | Translator | None = DEFAULT_LANGUAGE
) -> str:
    t = _t(lang)
    lines = [f"📋 <b>{t('cmd.portfolio.title')}</b>", ""]
    for ticker, company, role in entries:
        lines.append(f"<b>{esc(ticker)}</b> — {esc(company)}")
        if role:
            lines.append(sub(esc(role), t))
    return truncate("\n".join(lines))


def format_event_list(
    title: str, events: Sequence[tuple[str, str, str, str]],
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    """``events`` items are ``(ticker, when, headline, note)``."""
    t = _t(lang)
    if not events:
        return f"<b>{esc(title)}</b>\n\n{t('cmd.empty')}"
    lines = [f"<b>{esc(title)}</b>", ""]
    for ticker, when, headline, note in events:
        lines.append(f"<b>{esc(ticker)}</b> " + em(esc(when), t))
        lines.append(f"  {esc(headline)}")
        if note:
            lines.append(sub(esc(note), t))
        lines.append("")
    return truncate("\n".join(lines))


def format_ticker_detail(
    *,
    ticker: str,
    company: str,
    role: str,
    score: int,
    band: str,
    thesis: str,
    assumptions: Sequence[str],
    recent_events: Sequence[tuple[str, str, str]],
    history: Sequence[tuple[str, int, int, str]],
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    t = _t(lang)
    lines = [
        f"<b>{esc(ticker)} — {esc(company)}</b>",
        em(esc(role), t),
        "",
        f"<b>{t('cmd.ticker.score')}:</b> {score}/100 ({esc(band_label(band, t))})",
        "",
        f"<b>{t('cmd.ticker.thesis')}</b>",
        esc(thesis.strip()[:900]),
        "",
    ]
    if assumptions:
        lines.append(f"<b>{t('cmd.ticker.assumptions')}</b>")
        lines += [f"  • {esc(a)}" for a in assumptions[:5]]
        lines.append("")
    if history:
        lines.append(f"<b>{t('cmd.ticker.history')}</b>")
        for when, old, new, reason in history[:5]:
            lines.append(f"  {esc(when)}: {old} → {new} — {esc(reason[:90])}")
        lines.append("")
    if recent_events:
        lines.append(f"<b>{t('cmd.ticker.events')}</b>")
        for when, classification, headline in recent_events[:6]:
            lines.append(f"  [{esc(classification)}] {esc(when)} {esc(headline[:110])}")
    else:
        lines.append(em(t("cmd.ticker.no_events"), t))
    return truncate("\n".join(lines))


def format_health(
    *,
    uptime: str,
    last_scans: Sequence[tuple[str, str]],
    sources: Sequence[tuple[str, str, int, str]],
    db_status: str,
    errors: Sequence[str],
    lang: str | Translator | None = DEFAULT_LANGUAGE,
) -> str:
    t = _t(lang)
    lines = [f"🩺 <b>{t('health.title')}</b>", "", f"<b>{t('health.uptime')}:</b> {esc(uptime)}", ""]
    lines.append(f"<b>{t('health.last_scans')}</b>")
    for scan_type, when in last_scans:
        lines.append(f"  {esc(scan_type)}: {esc(when)}")
    lines += ["", f"<b>{t('status.database')}:</b> {esc(db_status)}", "",
              f"<b>{t('health.sources')}</b>"]
    for name, status, failures, last_error in sources[:25]:
        icon = {"ok": "✅", "warn": "⚠️", "degraded": "❌"}.get(status, "•")
        detail = f" {t('health.failures', n=failures)}" if failures else ""
        lines.append(f"  {icon} {esc(name)}{detail}")
        if status == "degraded" and last_error:
            lines.append(sub(esc(last_error[:110]), t, indent="      "))
    if errors:
        lines += ["", f"<b>{t('health.recent_errors')}</b>"]
        lines += [f"  • {esc(e[:160])}" for e in errors[:5]]
    return truncate("\n".join(lines))
