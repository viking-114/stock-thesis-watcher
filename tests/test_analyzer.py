"""Analyzer behaviour: the offline heuristic and LLM response validation."""

from __future__ import annotations

import json

import pytest

from app.config import Config
from app.llm.analyzer import HeuristicAnalyzer, parse_llm_response
from app.llm.prompts import AnalysisContext, build_user_prompt
from app.models import Classification, ImpactNature, RecommendedAction

from tests.conftest import descriptor


def context(config: Config, headline: str, body: str = "", ticker: str = "NVDA",
            sources=None) -> AnalysisContext:
    thesis = config.thesis.get(ticker)
    assert thesis is not None
    return AnalysisContext(
        thesis=thesis,
        current_score=thesis.thesis_score_initial,
        headline=headline,
        body=body,
        sources=sources or [descriptor("reuters.com", 2, 85, "Reuters")],
    )


# --- heuristic -------------------------------------------------------------


def test_price_moves_are_information_not_evidence(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(config, "NVIDIA shares jump 6% as analysts raise price target to $250")
    )
    assert result.classification is Classification.INFO
    assert result.thesis_score_change == 0


def test_analyst_opinions_do_not_move_the_score(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(config, "Analysts say NVIDIA remains the top pick for 2027")
    )
    assert result.thesis_score_change == 0


def test_capex_cut_is_treated_as_material(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Microsoft cuts planned AI capital spending for next year",
            "The company will scale back data center spending commitments.",
            sources=[descriptor("sec.gov", 1, 98, "SEC", is_primary=True, filing_form="8-K")],
        )
    )
    assert result.classification is Classification.CRITICAL
    assert result.event_type in ("capex_cut", "guidance_cut")
    assert result.thesis_score_change < 0
    assert result.recommended_action is RecommendedAction.REVIEW_POSITION


def test_tier4_only_is_capped_at_watch(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Rumor: hyperscaler cancels contract and cuts AI capital spending entirely",
            sources=[descriptor("reddit.com", 4, 30, "Reddit")],
        )
    )
    assert result.classification is not Classification.CRITICAL


def test_positive_event_detected(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Marvell wins multi-year custom silicon design win with a hyperscaler",
            ticker="MRVL",
        )
    )
    assert result.classification is Classification.POSITIVE
    assert result.thesis_score_change > 0


def test_clinical_trial_failure_is_severe(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Phase 3 trial failed to meet its primary endpoint",
            ticker="LLY",
            sources=[descriptor("fda.gov", 1, 98, "FDA", is_primary=True)],
        )
    )
    assert result.classification is Classification.CRITICAL
    assert result.severity_score >= 80


def test_neutral_news_is_info(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(config, "NVIDIA to sponsor a developer conference in Taipei")
    )
    assert result.classification is Classification.INFO


def test_earnings_date_announcement_is_not_material(config: Config) -> None:
    """Observed false positive: a scheduling notice classified CRITICAL."""
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Broadcom Inc. to Announce Third Quarter Fiscal Year 2026 Financial Results",
            "Broadcom Inc. today announced that it will report third quarter results "
            "after the close of market and host a conference call and webcast.",
            ticker="AVGO",
            sources=[descriptor("investors.broadcom.com", 1, 98, "Broadcom IR", is_primary=True)],
        )
    )
    assert result.classification is Classification.INFO
    assert result.thesis_score_change == 0


def test_scheduling_notice_about_bad_news_still_registers(config: Config) -> None:
    """The administrative filter must not swallow a real event."""
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "NVIDIA to host a call to discuss its decision to cut full-year guidance",
            sources=[descriptor("sec.gov", 1, 98, "SEC", is_primary=True, filing_form="8-K")],
        )
    )
    assert result.classification is not Classification.INFO


def test_explainer_articles_do_not_move_the_score(config: Config) -> None:
    """Observed false positive: a topic explainer nudged VRT's score."""
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Tech Explainer: Data Center Cooling - Air, Evaporative, Liquid and Immersion",
            "A look at how modern data center cooling and liquid cooling systems work.",
            ticker="VRT",
            sources=[descriptor("datacenterfrontier.com", 2, 85, "Data Center Frontier")],
        )
    )
    assert result.thesis_score_change == 0


def test_low_severity_never_moves_the_score(config: Config) -> None:
    analyzer = HeuristicAnalyzer()
    assert analyzer._score_change(Classification.POSITIVE, 45, 80, False) == 0
    assert analyzer._score_change(Classification.POSITIVE, 70, 80, True) > 0


def test_routine_dividend_declaration_is_info(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Procter & Gamble declares quarterly dividend",
            ticker="PG",
            sources=[descriptor("news.pg.com", 1, 98, "P&G News", is_primary=True)],
        )
    )
    assert result.classification is Classification.INFO


def test_heuristic_never_claims_full_confidence(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(
            config,
            "Company cancels contract with supplier",
            sources=[descriptor("sec.gov", 1, 98, "SEC", is_primary=True)],
        )
    )
    assert result.confidence_score <= 90


def test_heuristic_output_carries_no_trading_language(config: Config) -> None:
    result = HeuristicAnalyzer().analyze_sync(
        context(config, "NVIDIA guidance cut prompts analysts to say sell the stock now")
    )
    assert "sell the stock" not in result.event_summary.lower()
    assert result.recommended_action in set(RecommendedAction)


# --- LLM response validation ----------------------------------------------


def test_valid_json_is_parsed(config: Config) -> None:
    ctx = context(config, "NVIDIA cuts guidance")
    payload = json.dumps(
        {
            "ticker": "WRONG",
            "event_summary": "Guidance was cut.",
            "classification": "CRITICAL",
            "severity_score": 85,
            "confidence_score": 90,
            "thesis_score_change": -8,
            "affected_assumption": "Hyperscaler capex growth",
            "temporary_or_structural": "structural",
            "reasoning_summary": "Directly contradicts a core assumption.",
            "recommended_action": "review_position",
            "event_type": "guidance_cut",
        }
    )
    result = parse_llm_response(payload, ctx)
    assert result.ticker == "NVDA", "the ticker must come from context, not the model"
    assert result.classification is Classification.CRITICAL
    assert result.temporary_or_structural is ImpactNature.STRUCTURAL
    assert result.analyzer == "llm"


def test_json_embedded_in_prose_is_recovered(config: Config) -> None:
    ctx = context(config, "NVIDIA cuts guidance")
    result = parse_llm_response(
        'Here is my analysis:\n```json\n{"classification": "WATCH", "severity_score": 50}\n```',
        ctx,
    )
    assert result.classification is Classification.WATCH


def test_out_of_range_values_are_clamped(config: Config) -> None:
    ctx = context(config, "x")
    result = parse_llm_response(
        json.dumps({"classification": "WATCH", "severity_score": 900, "confidence_score": -40}),
        ctx,
    )
    assert result.severity_score == 100
    assert result.confidence_score == 0


def test_unknown_enum_values_fall_back_safely(config: Config) -> None:
    ctx = context(config, "x")
    result = parse_llm_response(
        json.dumps(
            {
                "classification": "APOCALYPTIC",
                "recommended_action": "sell_everything",
                "temporary_or_structural": "maybe",
            }
        ),
        ctx,
    )
    assert result.classification is Classification.INFO
    assert result.recommended_action is RecommendedAction.NO_ACTION
    assert result.temporary_or_structural is ImpactNature.UNCLEAR


def test_info_classification_cannot_carry_a_score_change(config: Config) -> None:
    ctx = context(config, "x")
    result = parse_llm_response(
        json.dumps({"classification": "INFO", "thesis_score_change": -20}), ctx
    )
    assert result.thesis_score_change == 0


def test_trading_language_is_scrubbed_from_llm_output(config: Config) -> None:
    ctx = context(config, "x")
    result = parse_llm_response(
        json.dumps(
            {
                "classification": "CRITICAL",
                "reasoning_summary": "Given the damage, sell the stock and use leverage.",
            }
        ),
        ctx,
    )
    assert "sell the stock" not in result.reasoning_summary
    assert "use leverage" not in result.reasoning_summary


def test_malformed_json_raises(config: Config) -> None:
    ctx = context(config, "x")
    with pytest.raises(ValueError):
        parse_llm_response("not json at all", ctx)
    with pytest.raises(ValueError):
        parse_llm_response("", ctx)


# --- prompt ----------------------------------------------------------------


def test_prompt_contains_thesis_and_sources(config: Config) -> None:
    prompt = build_user_prompt(
        context(config, "NVIDIA cuts guidance", "Body text.",
                sources=[descriptor("reuters.com", 2, 85, "Reuters")])
    )
    assert "CRITICAL ASSUMPTIONS" in prompt
    assert "THESIS-BREAKING CONDITIONS" in prompt
    assert "reuters.com" in prompt
    assert "tier=2" in prompt
    assert "NVDA" in prompt


def test_prompt_marks_primary_sources(config: Config) -> None:
    prompt = build_user_prompt(
        context(
            config, "8-K filed", "",
            sources=[descriptor("sec.gov", 1, 98, "SEC EDGAR", is_primary=True, filing_form="8-K")],
        )
    )
    assert "PRIMARY" in prompt
    assert "form=8-K" in prompt
