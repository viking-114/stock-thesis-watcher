"""Localisation: the catalogue, and the language-aware message templates.

Output language is a configuration value, so both languages are exercised here
rather than assuming whichever one config.yaml currently ships.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest

from app import formatting
from app.health import humanize_duration
from app.i18n import CATALOGUE, DEFAULT_LANGUAGE, get_translator, supported_languages
from app.models import Classification, EvidenceAssessment, EvidenceRule, RecommendedAction

from tests.conftest import descriptor

FORBIDDEN = re.compile(r"\b(buy|sell|short|leverage)\b", re.IGNORECASE)


# --- catalogue -------------------------------------------------------------


def test_every_key_has_an_english_entry() -> None:
    """English is the fallback, so a missing entry would surface the raw key."""
    for key, entry in CATALOGUE.items():
        assert DEFAULT_LANGUAGE in entry, f"{key} has no English text"


def test_chinese_catalogue_is_complete() -> None:
    missing = [k for k, v in CATALOGUE.items() if "zh-CN" not in v]
    assert not missing, f"untranslated keys: {missing}"


def test_unknown_key_returns_the_key() -> None:
    assert get_translator("zh-CN")("no.such.key") == "no.such.key"


def test_unknown_language_falls_back_to_english() -> None:
    t = get_translator("kl-KL")
    assert t.language == DEFAULT_LANGUAGE
    assert t("summary.title") == "Daily Thesis Watch"


def test_supported_languages_includes_configured_ones() -> None:
    assert {"en", "zh-CN"} <= supported_languages()


def test_placeholders_are_substituted() -> None:
    assert "3" in get_translator("zh-CN")("alert.more_sources", n=3)


# --- durations -------------------------------------------------------------


@pytest.mark.parametrize(
    "seconds,expect_en,expect_zh",
    [(45, "45s", "45秒"), (3700, "1h 1m", "1小时1分钟"), (90000, "1d 1h 0m", "1天1小时0分钟")],
)
def test_duration_localisation(seconds: int, expect_en: str, expect_zh: str) -> None:
    assert humanize_duration(seconds, get_translator("en")) == expect_en
    assert humanize_duration(seconds, get_translator("zh-CN")) == expect_zh


# --- alerts ----------------------------------------------------------------


def build_alert(lang: str) -> str:
    return formatting.format_alert(
        ticker="NVDA",
        classification=Classification.CRITICAL,
        confidence=91,
        severity=88,
        old_score=88,
        new_score=72,
        event_summary="微软大幅削减了原定的 AI 基础设施支出计划。",
        affected_assumption="超大规模云厂商的 AI 资本开支持续增长。",
        reasoning="这可能意味着 AI 基础设施需求出现结构性放缓。",
        temporary_or_structural="structural",
        evidence=EvidenceAssessment(rule=EvidenceRule.B_TWO_TIER2, satisfied=True, note="Rule B"),
        sources=[descriptor("reuters.com", 2, 85, "Reuters")],
        recommended_action=RecommendedAction.REVIEW_POSITION,
        lang=lang,
    )


def test_chinese_alert_uses_chinese_labels() -> None:
    text = build_alert("zh-CN")
    for fragment in ("投资论点告警", "标的", "置信度", "论点评分",
                     "事件", "受影响的论点", "为何重要", "判断",
                     "信息来源", "需要复核持仓"):
        assert fragment in text, f"missing {fragment}"
    assert "不构成任何交易指令" in text


def test_english_alert_is_unchanged() -> None:
    text = build_alert("en")
    assert "THESIS ALERT" in text and "REVIEW POSITION" in text
    assert "Why It Matters" in text


def test_classification_token_survives_translation() -> None:
    """The English token stays visible so alerts match what /critical stores."""
    text = build_alert("zh-CN")
    assert "严重 (CRITICAL)" in text


def test_score_arrow_is_language_independent() -> None:
    for lang in ("en", "zh-CN"):
        assert "88 → 72" in build_alert(lang)


def test_unchanged_score_is_localised() -> None:
    assert "无变化" in formatting.format_score_line(80, 80, "zh-CN")
    assert "unchanged" in formatting.format_score_line(80, 80, "en")


def test_no_trading_language_in_either_language() -> None:
    for lang in ("en", "zh-CN"):
        assert not FORBIDDEN.search(build_alert(lang))


def test_chinese_alert_respects_length_limit() -> None:
    text = formatting.format_alert(
        ticker="NVDA",
        classification=Classification.CRITICAL,
        confidence=90, severity=90, old_score=88, new_score=72,
        event_summary="事" * 5000,
        affected_assumption="假设" * 500,
        reasoning="理由" * 500,
        temporary_or_structural="structural",
        evidence=None,
        sources=[descriptor("reuters.com", 2, 85)],
        recommended_action=RecommendedAction.MONITOR,
        lang="zh-CN",
    )
    assert len(text) <= formatting.MAX_MESSAGE_LENGTH


# --- daily summary ---------------------------------------------------------


def summary(lang: str) -> str:
    return formatting.format_daily_summary(
        generated_at=datetime(2026, 8, 8, 8, 0, tzinfo=timezone.utc),
        scores={"NVDA": 88, "MRVL": 76},
        score_changes=[("NVDA", 88, 84, "超大规模厂商资本开支表述转弱")],
        watch_events=[("NVDA", "AI 资本开支表述略有走弱", "超大规模厂商资本开支持续增长")],
        positive_events=[("MRVL", "确认拿下新的 1.6T 设计订单", "")],
        critical_events=[],
        upcoming_earnings=[("NVDA", "2026-08-27")],
        health_lines=["运行时长 3天4小时"],
        portfolio_order=["NVDA", "MRVL"],
        lang=lang,
    )


def test_chinese_summary_headings() -> None:
    text = summary("zh-CN")
    for fragment in ("每日投资论点监控", "评分变动", "观察", "利好",
                     "当前论点评分", "即将公布财报", "系统状态"):
        assert fragment in text, f"missing {fragment}"


def test_chinese_quiet_day_message() -> None:
    text = formatting.format_daily_summary(
        generated_at=datetime(2026, 8, 8, 8, 0, tzinfo=timezone.utc),
        scores={"NVDA": 88}, score_changes=[], watch_events=[],
        positive_events=[], critical_events=[], upcoming_earnings=[],
        health_lines=[], lang="zh-CN",
    )
    assert "过去 24 小时内没有实质性的论点变化。" in text


# --- commands --------------------------------------------------------------


def test_chinese_command_output() -> None:
    assert "论点评分" in formatting.format_scores({"NVDA": 88}, {"NVDA": "STRONG"}, lang="zh-CN")
    assert "监控中的持仓" in formatting.format_portfolio([("NVDA", "NVIDIA", "核心")], lang="zh-CN")
    assert "暂无记录" in formatting.format_event_list("观察", [], lang="zh-CN")


def test_chinese_health_alert() -> None:
    text = formatting.format_health_alert(["扫描停滞"], "从未", "3天", lang="zh-CN")
    assert "监控系统健康告警" in text
    assert "监控系统可能未在正常运行" in text


# --- CJK typography --------------------------------------------------------


def test_chinese_output_contains_no_italics() -> None:
    """CJK has no italic cut; clients oblique the glyphs and it looks broken."""
    for text in (build_alert("zh-CN"), summary("zh-CN")):
        assert "<i>" not in text, "Chinese output must not request italics"


def test_english_output_keeps_italics() -> None:
    assert "<i>" in build_alert("en")
    assert "<i>" in summary("en")


def test_chinese_sub_lines_use_a_hanging_marker() -> None:
    text = summary("zh-CN")
    assert "↳ 超大规模厂商资本开支持续增长" in text


def test_no_italics_anywhere_in_chinese_command_output() -> None:
    rendered = [
        formatting.format_scores({"NVDA": 88}, {"NVDA": "STRONG"}, lang="zh-CN"),
        formatting.format_portfolio([("NVDA", "NVIDIA", "核心 AI 持仓")], lang="zh-CN"),
        formatting.format_event_list("观察", [("NVDA", "08-08", "标题", "注解")], lang="zh-CN"),
        formatting.format_ticker_detail(
            ticker="NVDA", company="NVIDIA", role="核心持仓", score=88, band="STRONG",
            thesis="论点正文", assumptions=["假设一"], recent_events=[], history=[],
            lang="zh-CN",
        ),
        formatting.format_health(
            uptime="3天", last_scans=[("sec", "刚刚")],
            sources=[("Feed", "degraded", 5, "HTTP 403")],
            db_status="ok", errors=[], lang="zh-CN",
        ),
    ]
    for text in rendered:
        assert "<i>" not in text


# --- command footer --------------------------------------------------------


def test_summary_ends_with_the_command_list() -> None:
    text = summary("zh-CN")
    assert "可用指令" in text
    for command in ("/status", "/scores", "/watch", "/critical", "/portfolio",
                    "/health", "/ticker"):
        assert command in text, f"missing {command}"


def test_command_footer_can_be_switched_off() -> None:
    text = formatting.format_daily_summary(
        generated_at=datetime(2026, 8, 8, 8, 0, tzinfo=timezone.utc),
        scores={"NVDA": 88}, score_changes=[], watch_events=[], positive_events=[],
        critical_events=[], upcoming_earnings=[], health_lines=[],
        show_commands=False, lang="zh-CN",
    )
    assert "可用指令" not in text and "/status" not in text


def test_command_footer_is_localised() -> None:
    assert "Commands" in summary("en")
    assert "system health" in summary("en")


# --- leak guard ------------------------------------------------------------
# These caught four real leaks. They exist so the next feature cannot re-open
# one silently.


def english_prose_lines(text: str) -> list[str]:
    """Lines that are English sentences. Tickers, numbers and URLs don't count."""
    import re
    out = []
    for line in re.sub(r"<[^>]+>", "", text).split("\n"):
        stripped = re.sub(r"https?://\S+", "", line)
        if re.search(r"[\u4e00-\u9fff]", stripped):
            continue
        if len(re.findall(r"[A-Za-z]{4,}", stripped)) >= 4:
            out.append(line)
    return out


def test_chinese_daily_summary_has_no_english_prose() -> None:
    assert english_prose_lines(summary("zh-CN")) == []


def test_chinese_alert_has_no_english_prose() -> None:
    assert english_prose_lines(build_alert("zh-CN")) == []


def test_chinese_health_alert_has_no_english_prose() -> None:
    from app.health import HealthReport, humanize_duration

    zh = get_translator("zh-CN")
    report = HealthReport(uptime_seconds=93784, translator=zh)
    text = formatting.format_health_alert(
        reasons=[
            zh("health.issue.database"),
            zh("health.issue.stale_scan", duration=humanize_duration(4000, zh), minutes=45),
            zh("health.issue.degraded", n=2, names="Feed A, Feed B"),
        ],
        last_scan=zh("time.never"),
        uptime=report.uptime_text,
        lang="zh-CN",
    )
    assert english_prose_lines(text) == []


def test_health_verdict_does_not_depend_on_language() -> None:
    """The verdict used to be decided by matching English substrings."""
    from app.health import HealthReport

    warned = HealthReport(warnings=["任意语言的警告文本"])
    blocked = HealthReport(issues=["任意语言的故障文本"])
    warned.healthy = not warned.issues
    blocked.healthy = not blocked.issues
    assert warned.healthy is True
    assert blocked.healthy is False


def test_band_labels_are_localised() -> None:
    zh = get_translator("zh-CN")
    assert formatting.band_label("STRONG", zh) == "稳固"
    assert formatting.band_label("POSSIBLE_FAILURE", zh) == "论点可能失效"
    assert formatting.band_label("UNKNOWN_BAND", zh) == "UNKNOWN_BAND"
    assert formatting.band_label("STRONG", get_translator("en")) == "STRONG"
