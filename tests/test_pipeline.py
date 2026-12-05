"""End-to-end pipeline behaviour.

These are the acceptance criteria expressed as tests: duplicate news must not
produce duplicate alerts, INFO must not notify, and CRITICAL must not survive
without evidence.
"""

from __future__ import annotations

from app.config import Config
from app.database import Database
from app.i18n import get_translator
from app.llm.prompts import AnalysisContext
from app.models import AnalysisResult, Classification, EvidenceRule, ImpactNature
from app.scoring import ScoringEngine
from app.thesis_engine import ThesisEngine

from tests.conftest import make_item


class StubAnalyzer:
    """Forces a classification so the gate itself is what is under test."""

    def __init__(self, result: AnalysisResult) -> None:
        self.result = result
        self.calls = 0

    async def analyze(self, ctx: AnalysisContext) -> AnalysisResult:
        self.calls += 1
        return self.result.model_copy(deep=True)


def stub_engine(
    config: Config, db: Database, scoring: ScoringEngine, result: AnalysisResult
) -> tuple[ThesisEngine, StubAnalyzer]:
    analyzer = StubAnalyzer(result)
    return ThesisEngine(config, db, analyzer, scoring), analyzer


def critical_result(severity: int = 88, confidence: int = 90) -> AnalysisResult:
    return AnalysisResult(
        ticker="NVDA",
        event_summary="A hyperscaler cut planned AI infrastructure spending.",
        classification=Classification.CRITICAL,
        severity_score=severity,
        confidence_score=confidence,
        thesis_score_change=-8,
        affected_assumption="Hyperscaler AI capital expenditure continues to grow.",
        temporary_or_structural=ImpactNature.STRUCTURAL,
        reasoning_summary="Directly contradicts a stated critical assumption.",
        event_type="capex_cut",
    )


async def run(engine: ThesisEngine, items):
    stored, result = engine.ingest(items)
    return await engine.analyse(stored, result)


# --------------------------------------------------------------------------- #


async def test_same_story_from_two_outlets_creates_one_event(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, analyzer = stub_engine(config, db, scoring, critical_result())
    headline = "NVIDIA warns of slower data center growth as customers digest capacity"

    result = await run(
        engine,
        [
            make_item("https://www.reuters.com/a", headline, domain_hint="reuters.com"),
            make_item("https://www.bloomberg.com/b", f"{headline} - Bloomberg",
                      domain_hint="bloomberg.com"),
        ],
    )

    assert analyzer.calls == 1, "the story was analysed more than once"
    assert len(result.events) == 1
    assert len(db.recent_events(ticker="NVDA")) == 1
    assert len(db.event_sources(result.events[0].event_id)) == 2


async def test_reprocessing_the_same_url_is_a_no_op(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, analyzer = stub_engine(config, db, scoring, critical_result())
    item = make_item("https://www.reuters.com/a", "NVIDIA cuts full-year data center outlook",
                     domain_hint="reuters.com")

    await run(engine, [item])
    second = await run(engine, [item])

    assert second.duplicates == 1
    assert second.items_new == 0
    assert analyzer.calls == 1


async def test_critical_without_evidence_is_downgraded_to_watch(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    """One Tier-2 outlet is not enough, however severe the analyzer thinks it is."""
    engine, _ = stub_engine(config, db, scoring, critical_result())

    result = await run(
        engine,
        [make_item("https://www.reuters.com/a",
                   "NVIDIA loses major hyperscaler order, sources say",
                   domain_hint="reuters.com")],
    )

    event = result.events[0]
    assert event.classification is Classification.WATCH
    assert event.needs_immediate_alert is False
    stored = db.recent_events(ticker="NVDA")[0]
    assert stored.raw_classification == "CRITICAL"
    assert stored.downgraded is True
    # The note is user-facing, so it follows the configured output language.
    assert get_translator(config.language)("evidence.downgraded", reason="") \
        .split("{")[0].strip() in stored.evidence_note
    assert "CRITICAL -> WATCH" in stored.evidence_note


async def test_primary_source_keeps_critical(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(config, db, scoring, critical_result())

    result = await run(
        engine,
        [
            make_item(
                "https://www.sec.gov/Archives/edgar/data/1045810/x.htm",
                "NVIDIA Corporation filed 8-K - Current report (material event)",
                is_primary_source=True,
                filing_form="8-K",
                hint_tickers=["NVDA"],
                restrict_tickers=["NVDA"],
                domain_hint="sec.gov",
            )
        ],
    )

    event = result.events[0]
    assert event.classification is Classification.CRITICAL
    assert event.evidence.rule is EvidenceRule.A_PRIMARY_SOURCE
    assert event.needs_immediate_alert is True


async def test_two_independent_tier2_sources_keep_critical(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(config, db, scoring, critical_result())
    headline = "NVIDIA loses its largest hyperscaler to in-house silicon"

    result = await run(
        engine,
        [
            make_item("https://www.reuters.com/a", headline, domain_hint="reuters.com"),
            make_item("https://www.ft.com/b", headline, domain_hint="ft.com"),
        ],
    )

    assert result.events[0].classification is Classification.CRITICAL
    assert result.events[0].evidence.rule is EvidenceRule.B_TWO_TIER2


async def test_tier4_only_never_reaches_critical(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(config, db, scoring, critical_result(severity=99, confidence=99))

    result = await run(
        engine,
        [
            make_item("https://www.reddit.com/r/stocks/x",
                      "Heard NVIDIA lost its biggest customer entirely",
                      domain_hint="reddit.com"),
        ],
    )

    assert result.events[0].classification is Classification.WATCH
    assert result.events[0].evidence.satisfied is False


async def test_downgraded_event_escalates_on_later_corroboration(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    """Reuters alone is WATCH; the FT confirming the same story escalates it."""
    engine, _ = stub_engine(config, db, scoring, critical_result())
    headline = "NVIDIA loses its largest hyperscaler to in-house silicon"

    first = await run(
        engine, [make_item("https://www.reuters.com/a", headline, domain_hint="reuters.com")]
    )
    assert first.events[0].classification is Classification.WATCH

    second = await run(
        engine, [make_item("https://www.ft.com/b", headline, domain_hint="ft.com")]
    )
    assert len(second.events) == 1
    escalated = second.events[0]
    assert escalated.classification is Classification.CRITICAL
    assert escalated.is_new is False
    assert escalated.needs_immediate_alert is True

    stored = db.recent_events(ticker="NVDA")
    assert len(stored) == 1, "escalation must not create a second event"
    assert stored[0].classification == "CRITICAL"
    assert stored[0].downgraded is False


async def test_info_events_do_not_alert(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(
        config,
        db,
        scoring,
        AnalysisResult(
            ticker="NVDA",
            classification=Classification.INFO,
            severity_score=10,
            confidence_score=50,
            thesis_score_change=0,
            event_summary="Routine coverage.",
        ),
    )

    result = await run(
        engine,
        [make_item("https://www.cnbc.com/a", "NVIDIA to present at an industry conference",
                   domain_hint="cnbc.com")],
    )

    assert result.events[0].classification is Classification.INFO
    assert result.events[0].needs_immediate_alert is False
    assert result.events[0].score_decision.applied is False


async def test_positive_below_threshold_waits_for_the_summary(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(
        config,
        db,
        scoring,
        AnalysisResult(
            ticker="MRVL",
            classification=Classification.POSITIVE,
            severity_score=65,
            confidence_score=80,
            thesis_score_change=4,
            event_summary="New 1.6T design win confirmed.",
            event_type="major_customer_win",
        ),
    )

    result = await run(
        engine,
        [make_item("https://www.reuters.com/m", "Marvell Technology confirms new 1.6T design win",
                   domain_hint="reuters.com")],
    )

    assert result.events[0].classification is Classification.POSITIVE
    assert result.events[0].needs_immediate_alert is False


async def test_outstanding_positive_alerts_immediately(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(
        config,
        db,
        scoring,
        AnalysisResult(
            ticker="MRVL",
            classification=Classification.POSITIVE,
            severity_score=90,
            confidence_score=90,
            thesis_score_change=6,
            event_summary="Multi-year custom silicon programme extension confirmed.",
            event_type="major_customer_win",
        ),
    )

    result = await run(
        engine,
        [make_item("https://www.reuters.com/m2",
                   "Marvell Technology extends custom silicon programme with hyperscaler",
                   domain_hint="reuters.com")],
    )
    assert result.events[0].needs_immediate_alert is True


async def test_unattributable_items_are_dropped(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, analyzer = stub_engine(config, db, scoring, critical_result())

    result = await run(
        engine,
        [make_item("https://www.reuters.com/z", "Global shipping rates ease in the Baltic",
                   domain_hint="reuters.com")],
    )

    assert result.unattributed == 1
    assert result.events == []
    assert analyzer.calls == 0


async def test_score_change_is_persisted_with_the_event(
    config: Config, db: Database, scoring: ScoringEngine
) -> None:
    engine, _ = stub_engine(config, db, scoring, critical_result())
    before = db.get_score("NVDA")

    result = await run(
        engine,
        [
            make_item(
                "https://www.sec.gov/Archives/edgar/data/1045810/y.htm",
                "NVIDIA Corporation filed 8-K - Current report",
                is_primary_source=True,
                filing_form="8-K",
                hint_tickers=["NVDA"],
                restrict_tickers=["NVDA"],
                domain_hint="sec.gov",
            )
        ],
    )

    after = db.get_score("NVDA")
    assert after == before - 8
    history = db.score_history(ticker="NVDA", limit=1)[0]
    assert history.event_id == result.events[0].event_id
    assert history.source.startswith("https://www.sec.gov/")
