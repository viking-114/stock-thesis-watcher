"""Wiring checks for the runtime: source construction and the daily summary.

No network and no scheduler start — this verifies that everything the
scheduler depends on is constructible from the committed configuration.
"""

from __future__ import annotations

from app.config import Config
from app.i18n import get_translator
from app.models import Classification, ThesisEvent
from app.scheduler import SCAN_TYPES, Watcher

t = get_translator("zh-CN")


def test_watcher_builds_from_config(config: Config) -> None:
    watcher = Watcher(config)
    try:
        sources = watcher.build_sources()
        assert set(sources) == set(SCAN_TYPES)
        assert len(sources["sec"]) == 1, "one SEC source covers the whole portfolio"
        assert sources["ir"], "no IR sources built"
        assert sources["news"], "no news feeds built"
        assert sources["industry"], "no industry feeds built"
    finally:
        watcher.db.dispose()


def test_every_source_has_a_unique_name(config: Config) -> None:
    """Source health is keyed by name, so duplicates would mask failures."""
    watcher = Watcher(config)
    try:
        names = [s.name for group in watcher.build_sources().values() for s in group]
        assert len(names) == len(set(names)), (
            f"duplicate source names: "
            f"{sorted({n for n in names if names.count(n) > 1})}"
        )
    finally:
        watcher.db.dispose()


def test_ir_sources_cover_every_ticker(config: Config) -> None:
    watcher = Watcher(config)
    try:
        sources = watcher.build_sources()
        covered = set()
        for source in sources["ir"]:
            covered.update(getattr(source, "restrict_tickers", []) or [])
            ticker = getattr(source, "ticker", None)
            if ticker:
                covered.add(ticker)
        assert set(config.thesis.symbols) <= covered
    finally:
        watcher.db.dispose()


def test_optional_providers_absent_without_keys(config: Config) -> None:
    watcher = Watcher(config)
    try:
        names = [s.name for s in watcher.build_sources()["news"]]
        assert not any("NewsAPI" in n for n in names)
    finally:
        watcher.db.dispose()


def test_heuristic_analyzer_used_without_api_key(config: Config) -> None:
    watcher = Watcher(config)
    try:
        assert watcher.analyzer.name == "heuristic"
        # The status string is user-facing, so it is localised.
        assert watcher.health.llm_status == t("state.llm_off")
    finally:
        watcher.db.dispose()


def test_daily_summary_renders_with_no_activity(config: Config) -> None:
    watcher = Watcher(config)
    try:
        watcher.db.init_schema()
        watcher.scoring.bootstrap()
        text, event_ids = watcher.build_daily_summary()
        # config.yaml ships language: zh-CN, so the digest is localised.
        assert t("summary.title") in text
        assert t("summary.nothing") in text
        assert "NVDA" in text
        assert event_ids == []
    finally:
        watcher.db.dispose()


def test_daily_summary_includes_recent_events(config: Config) -> None:
    watcher = Watcher(config)
    try:
        watcher.db.init_schema()
        watcher.scoring.bootstrap()
        watcher.db.add_event(
            ThesisEvent(
                ticker="NVDA",
                dedup_group="g1",
                headline="AI capex commentary weakened slightly",
                classification=Classification.WATCH.value,
                affected_assumption="Hyperscaler AI capex continues to grow",
            )
        )
        watcher.db.add_event(
            ThesisEvent(
                ticker="MRVL",
                dedup_group="g2",
                headline="New 1.6T design win confirmed",
                classification=Classification.POSITIVE.value,
            )
        )
        watcher.db.apply_score_change("NVDA", 84, reason="capex commentary", source="reuters")

        text, event_ids = watcher.build_daily_summary()
        assert "AI capex commentary weakened slightly" in text
        assert "New 1.6T design win confirmed" in text
        assert t("summary.score_changes") in text
        assert len(event_ids) == 2
    finally:
        watcher.db.dispose()


def test_scan_types_all_have_intervals(config: Config) -> None:
    sched = config.app_config.scheduling
    for value in (
        sched.sec_interval_minutes,
        sched.ir_interval_minutes,
        sched.news_interval_minutes,
        sched.industry_interval_minutes,
    ):
        assert value >= 1


def test_summary_prefers_the_localised_event_summary(config: Config) -> None:
    """The headline is English wire copy; event_summary is in the user's language."""
    watcher = Watcher(config)
    try:
        watcher.db.init_schema()
        watcher.scoring.bootstrap()
        watcher.db.add_event(
            ThesisEvent(
                ticker="NVDA",
                dedup_group="g-loc",
                headline="Nvidia flags slower data center growth",
                event_summary="英伟达提示数据中心增长放缓。",
                classification=Classification.WATCH.value,
            )
        )
        text, _ = watcher.build_daily_summary()
        assert "英伟达提示数据中心增长放缓。" in text
        assert "Nvidia flags slower data center growth" not in text
    finally:
        watcher.db.dispose()


def test_summary_falls_back_to_the_headline(config: Config) -> None:
    """Heuristic-analysed events have no summary; the headline must still show."""
    watcher = Watcher(config)
    try:
        watcher.db.init_schema()
        watcher.scoring.bootstrap()
        watcher.db.add_event(
            ThesisEvent(
                ticker="NVDA",
                dedup_group="g-fb",
                headline="Nvidia flags slower data center growth",
                event_summary="",
                classification=Classification.WATCH.value,
            )
        )
        text, _ = watcher.build_daily_summary()
        assert "Nvidia flags slower data center growth" in text
    finally:
        watcher.db.dispose()
