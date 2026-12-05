"""CRITICAL evidence rules — the single most important guard in the system.

A CRITICAL alert wakes the user up. It must never be produced by a dramatic
headline, a rumour, or a social-media post.
"""

from __future__ import annotations

from app.config import Config
from app.models import AnalysisResult, Classification, EvidenceRule
from app.thesis_engine import EvidenceEvaluator

from tests.conftest import descriptor


def critical(event_type: str = "guidance_cut", severity: int = 85, confidence: int = 85):
    return AnalysisResult(
        ticker="NVDA",
        classification=Classification.CRITICAL,
        severity_score=severity,
        confidence_score=confidence,
        event_type=event_type,
        thesis_score_change=-8,
    )


def test_rule_a_primary_source_alone_is_sufficient(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("sec.gov", 1, 98, "SEC EDGAR", is_primary=True, filing_form="8-K")],
        critical(),
    )
    assert assessment.satisfied
    assert assessment.rule is EvidenceRule.A_PRIMARY_SOURCE


def test_rule_b_two_independent_tier2_sources(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("reuters.com", 2, 85), descriptor("bloomberg.com", 2, 85)],
        critical(),
    )
    assert assessment.satisfied
    assert assessment.rule is EvidenceRule.B_TWO_TIER2


def test_one_tier2_source_is_not_enough(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate([descriptor("reuters.com", 2, 85)], critical())
    assert not assessment.satisfied
    assert assessment.note  # reason is recorded, wording is localised


def test_same_publisher_twice_is_not_independent(config: Config) -> None:
    """Two Reuters URLs are one source, not two."""
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("reuters.com", 2, 85), descriptor("reuters.com", 2, 85)], critical()
    )
    assert not assessment.satisfied
    assert assessment.tier2_sources == 1


def test_rule_c_requires_material_event_type(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    material = evaluator.evaluate(
        [descriptor("reuters.com", 2, 90)],
        critical(event_type="guidance_cut", severity=85),
    )
    non_material = evaluator.evaluate(
        [descriptor("reuters.com", 2, 90)],
        critical(event_type="analyst_opinion", severity=85),
    )
    assert material.satisfied and material.rule is EvidenceRule.C_CREDIBLE_PLUS_MATERIAL
    assert not non_material.satisfied


def test_rule_c_requires_high_severity(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("reuters.com", 2, 90)], critical(event_type="guidance_cut", severity=60)
    )
    assert not assessment.satisfied


def test_tier4_alone_can_never_satisfy_any_rule(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [
            descriptor("reddit.com", 4, 30),
            descriptor("x.com", 4, 30),
            descriptor("stocktwits.com", 4, 30),
        ],
        critical(severity=99, confidence=99),
    )
    assert not assessment.satisfied
    assert assessment.rule is EvidenceRule.NONE
    assert assessment.note  # reason is recorded, wording is localised


def test_tier4_does_not_count_toward_rule_b(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("reuters.com", 2, 85), descriptor("reddit.com", 4, 30)], critical()
    )
    assert not assessment.satisfied
    assert assessment.tier2_sources == 1


def test_tier3_does_not_count_toward_rule_b(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("seekingalpha.com", 3, 65), descriptor("benzinga.com", 3, 65)], critical()
    )
    assert not assessment.satisfied


def test_confidence_threshold_enforced(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    ok, _ = evaluator.thresholds_met(critical(confidence=95))
    low, note = evaluator.thresholds_met(critical(confidence=40))
    assert ok
    assert not low and "confidence" in note


def test_severity_threshold_enforced(config: Config) -> None:
    evaluator = EvidenceEvaluator(config)
    low, note = evaluator.thresholds_met(critical(severity=20))
    assert not low and "severity" in note


def test_primary_source_beats_missing_corroboration(config: Config) -> None:
    """Rule A stands even when nobody else has picked the story up yet."""
    evaluator = EvidenceEvaluator(config)
    assessment = evaluator.evaluate(
        [descriptor("investor.nvidia.com", 1, 98, "NVIDIA IR", is_primary=True)], critical()
    )
    assert assessment.satisfied and assessment.rule is EvidenceRule.A_PRIMARY_SOURCE
