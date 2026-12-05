"""Thesis score behaviour: evidence gating, caps and history."""

from __future__ import annotations

from app.config import Config
from app.database import Database
from app.models import AnalysisResult, Classification, EvidenceAssessment, EvidenceRule
from app.scoring import ScoringEngine


def analysis(
    classification: Classification = Classification.CRITICAL,
    change: int = -10,
    confidence: int = 85,
    severity: int = 85,
    ticker: str = "NVDA",
) -> AnalysisResult:
    return AnalysisResult(
        ticker=ticker,
        classification=classification,
        severity_score=severity,
        confidence_score=confidence,
        thesis_score_change=change,
    )


def evidence(rule: EvidenceRule = EvidenceRule.A_PRIMARY_SOURCE) -> EvidenceAssessment:
    return EvidenceAssessment(rule=rule, satisfied=True, best_source_score=98, primary_sources=1)


def test_bootstrap_creates_initial_scores(scoring: ScoringEngine, config: Config) -> None:
    scores = scoring.db.all_scores()
    assert set(scores) == set(config.thesis.symbols)
    for thesis in config.thesis.tickers:
        assert scores[thesis.ticker] == thesis.thesis_score_initial


def test_bootstrap_is_idempotent(scoring: ScoringEngine) -> None:
    before = scoring.db.all_scores()
    scoring.bootstrap()
    assert scoring.db.all_scores() == before


def test_initial_score_recorded_in_history(scoring: ScoringEngine) -> None:
    history = scoring.db.score_history(ticker="NVDA")
    assert history and history[-1].reason.startswith("Initial thesis score")


def test_evidence_backed_change_applies(scoring: ScoringEngine) -> None:
    decision = scoring.evaluate(analysis(), evidence(), best_source_score=98,
                                has_primary_source=True)
    assert decision.applied
    assert decision.applied_change == -10


def test_low_confidence_blocks_change(scoring: ScoringEngine) -> None:
    decision = scoring.evaluate(
        analysis(confidence=30), evidence(), best_source_score=98, has_primary_source=True
    )
    assert not decision.applied
    assert "confidence" in decision.reason


def test_weak_source_blocks_change(scoring: ScoringEngine) -> None:
    decision = scoring.evaluate(
        analysis(), evidence(), best_source_score=40, has_primary_source=False
    )
    assert not decision.applied
    assert "source score" in decision.reason


def test_info_never_changes_the_score(scoring: ScoringEngine) -> None:
    decision = scoring.evaluate(
        analysis(classification=Classification.INFO, change=-9),
        evidence(),
        best_source_score=98,
        has_primary_source=True,
    )
    assert not decision.applied
    assert "INFO" in decision.reason


def test_per_event_change_is_capped(scoring: ScoringEngine, config: Config) -> None:
    cap = config.app_config.scoring.max_change_per_event
    decision = scoring.evaluate(
        analysis(change=-90), evidence(), best_source_score=98, has_primary_source=True
    )
    assert decision.applied_change == -cap


def test_watch_changes_are_capped_tighter(scoring: ScoringEngine, config: Config) -> None:
    cap = config.app_config.scoring.watch_max_abs_change
    decision = scoring.evaluate(
        analysis(classification=Classification.WATCH, change=-12),
        evidence(),
        best_source_score=98,
        has_primary_source=True,
    )
    assert decision.applied_change == -cap


def test_daily_decrease_is_capped(scoring: ScoringEngine, config: Config) -> None:
    """A story echoing all day cannot compound into a collapse."""
    limit = config.app_config.scoring.max_daily_decrease
    total = 0
    for _ in range(10):
        decision = scoring.evaluate(
            analysis(change=-12), evidence(), best_source_score=98, has_primary_source=True
        )
        if not decision.applied:
            break
        scoring.commit("NVDA", decision, reason="test", source="https://sec.gov/x")
        total += -decision.applied_change
    assert total == limit


def test_daily_increase_is_capped(scoring: ScoringEngine, config: Config) -> None:
    limit = config.app_config.scoring.max_daily_increase
    total = 0
    for _ in range(10):
        decision = scoring.evaluate(
            analysis(classification=Classification.POSITIVE, change=12),
            evidence(),
            best_source_score=98,
            has_primary_source=True,
        )
        if not decision.applied:
            break
        scoring.commit("NVDA", decision, reason="test", source="https://sec.gov/x")
        total += decision.applied_change
    assert total == limit


def test_score_is_clamped_to_valid_range(scoring: ScoringEngine, db: Database) -> None:
    # Set the score directly rather than via apply_score_change: a recorded
    # change would consume the daily budget and mask the floor being tested.
    from app.models import ThesisScore

    with db.session() as session:
        session.get(ThesisScore, "RKLB").score = 4

    decision = scoring.evaluate(
        analysis(ticker="RKLB", change=-12), evidence(), best_source_score=98,
        has_primary_source=True,
    )
    scoring.commit("RKLB", decision, reason="test", source="test")
    assert db.get_score("RKLB") == 0


def test_history_records_every_change(scoring: ScoringEngine, db: Database) -> None:
    decision = scoring.evaluate(
        analysis(change=-6), evidence(), best_source_score=98, has_primary_source=True
    )
    old, new = scoring.commit(
        "NVDA", decision, reason="hyperscaler capex cut confirmed",
        source="https://www.sec.gov/x",
    )
    history = db.score_history(ticker="NVDA", limit=1)[0]
    assert (history.old_score, history.new_score) == (old, new)
    assert history.reason == "hyperscaler capex cut confirmed"
    assert history.source == "https://www.sec.gov/x"


def test_score_sequence_is_preserved(scoring: ScoringEngine, db: Database) -> None:
    """The 90 -> 86 -> 79 -> 83 style trail must survive."""
    scoring.db.apply_score_change("ANET", 90, reason="setup", source="test")
    for change in (-4, -7, 4):
        decision = scoring.evaluate(
            analysis(
                ticker="ANET",
                classification=Classification.POSITIVE if change > 0 else Classification.CRITICAL,
                change=change,
            ),
            evidence(),
            best_source_score=98,
            has_primary_source=True,
        )
        scoring.commit("ANET", decision, reason=f"change {change}", source="test")

    trail = [h.new_score for h in reversed(db.score_history(ticker="ANET", limit=10))]
    assert trail[-4:] == [90, 86, 79, 83]


def test_band_labels(scoring: ScoringEngine) -> None:
    assert scoring.band(88) == "STRONG"
    assert scoring.band(65) == "WATCH"
    assert scoring.band(20) == "POSSIBLE_FAILURE"
