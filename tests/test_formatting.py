"""Telegram message formatting, including the no-trading-language guarantee."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app import formatting
from app.llm.analyzer import scrub_trading_language
from app.models import Classification, EvidenceAssessment, EvidenceRule, RecommendedAction

from tests.conftest import descriptor

FORBIDDEN = re.compile(r"\b(buy|sell|short|leverage|margin call)\b", re.IGNORECASE)


def build_alert(**overrides) -> str:
    kwargs = dict(
        ticker="NVDA",
        classification=Classification.CRITICAL,
        confidence=91,
        severity=88,
        old_score=88,
        new_score=72,
        event_summary="Microsoft materially reduced planned AI infrastructure spending.",
        affected_assumption="Continued hyperscaler AI capital expenditure growth.",
        reasoning="This could indicate structural slowing in AI infrastructure demand.",
        temporary_or_structural="structural",
        evidence=EvidenceAssessment(
            rule=EvidenceRule.B_TWO_TIER2,
            satisfied=True,
            note="Rule B: 2 independent Tier-2 sources (bloomberg.com, reuters.com).",
            tier2_sources=2,
        ),
        sources=[descriptor("reuters.com", 2, 85, "Reuters"),
                 descriptor("bloomberg.com", 2, 85, "Bloomberg")],
        recommended_action=RecommendedAction.REVIEW_POSITION,
    )
    kwargs.update(overrides)
    return formatting.format_alert(**kwargs)


def test_alert_contains_every_required_field() -> None:
    text = build_alert()
    for fragment in (
        "THESIS ALERT", "NVDA", "CRITICAL", "91/100", "88 → 72",
        "Event:", "Affected Thesis:", "Why It Matters:", "Assessment:",
        "Sources:", "REVIEW POSITION",
    ):
        assert fragment in text, f"missing {fragment!r}"


def test_alert_includes_source_links() -> None:
    text = build_alert()
    assert 'href="https://reuters.com/story"' in text
    assert "Bloomberg" in text


def test_alert_has_no_trading_instructions() -> None:
    text = build_alert()
    assert not FORBIDDEN.search(text), "alert contains trading vocabulary"
    assert "Not a trade instruction" in text


def test_alert_escapes_html() -> None:
    text = build_alert(event_summary="Margins <fell> & guidance cut")
    assert "&lt;fell&gt;" in text and "&amp;" in text
    assert "<fell>" not in text


def test_unchanged_score_is_stated_explicitly() -> None:
    assert "unchanged" in formatting.format_score_line(80, 80)
    assert "→" in formatting.format_score_line(80, 74)


def test_alert_respects_telegram_length_limit() -> None:
    text = build_alert(event_summary="x" * 9000, reasoning="y" * 9000)
    assert len(text) <= formatting.MAX_MESSAGE_LENGTH


def test_source_list_truncates() -> None:
    sources = [descriptor(f"outlet{i}.com", 2, 85) for i in range(9)]
    rendered = formatting.format_sources(sources, limit=3)
    assert "and 6 more" in rendered


def test_daily_summary_layout() -> None:
    text = formatting.format_daily_summary(
        generated_at=datetime(2026, 8, 7, 8, 0, tzinfo=timezone.utc),
        scores={"NVDA": 88, "MRVL": 76, "RKLB": 62},
        score_changes=[("NVDA", 88, 84, "Hyperscaler capex commentary")],
        watch_events=[("NVDA", "AI capex commentary weakened slightly", "")],
        positive_events=[("MRVL", "New 1.6T design win confirmed", "")],
        critical_events=[],
        upcoming_earnings=[("NVDA", "2026-08-27")],
        health_lines=["Uptime 3d 4h 0m; last scan 2m ago"],
        portfolio_order=["NVDA", "MRVL", "RKLB"],
    )
    assert "Daily Thesis Watch" in text
    assert "WATCH" in text and "POSITIVE" in text
    assert "NVDA 88" in text
    assert "Upcoming earnings" in text
    assert not FORBIDDEN.search(text)


def test_daily_summary_reports_quiet_days() -> None:
    text = formatting.format_daily_summary(
        generated_at=datetime(2026, 8, 7, 8, 0, tzinfo=timezone.utc),
        scores={"NVDA": 88},
        score_changes=[],
        watch_events=[],
        positive_events=[],
        critical_events=[],
        upcoming_earnings=[],
        health_lines=["Uptime 1d"],
    )
    assert "No material thesis developments" in text


def test_health_alert_wording() -> None:
    text = formatting.format_health_alert(
        reasons=["No successful scan for 1h 5m (threshold 45m)."],
        last_scan="2026-08-07 06:00 UTC (1h 5m ago)",
        uptime="3d 2h 1m",
    )
    assert "WATCHER HEALTH ALERT" in text
    assert "may not be functioning correctly" in text


def test_scores_message_lists_bands() -> None:
    text = formatting.format_scores({"NVDA": 88, "RKLB": 62},
                                    {"NVDA": "STRONG", "RKLB": "WATCH"},
                                    ["NVDA", "RKLB"])
    assert "NVDA" in text and "STRONG" in text and "62" in text


def test_ticker_detail_includes_thesis_and_history() -> None:
    text = formatting.format_ticker_detail(
        ticker="NVDA",
        company="NVIDIA Corporation",
        role="Core AI compute holding",
        score=84,
        band="STRONG",
        thesis="NVIDIA is the platform on which accelerated computing is built.",
        assumptions=["Hyperscaler AI capex continues to grow"],
        recent_events=[("08-07 10:00", "WATCH", "Capex commentary softened")],
        history=[("2026-08-07", 88, 84, "Hyperscaler capex commentary")],
    )
    assert "NVIDIA Corporation" in text
    assert "84/100" in text
    assert "88 → 84" in text


def test_event_list_handles_empty() -> None:
    assert "Nothing recorded" in formatting.format_event_list("WATCH events", [])


def test_scrub_removes_trading_directives() -> None:
    for phrase in ("buy the dip", "sell the stock", "use leverage", "price target of $250"):
        assert "[removed:" in scrub_trading_language(f"Analysts say {phrase} now.")


def test_scrub_leaves_legitimate_business_language() -> None:
    text = "Sales grew as sell-through improved and short-term supply normalised."
    assert scrub_trading_language(text) == text
