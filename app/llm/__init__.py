"""Semantic analysis layer.

The LLM is one input, never the arbiter. Its structured output is clamped by
:mod:`app.scoring` and gated by the evidence rules in :mod:`app.thesis_engine`.
"""

from app.llm.analyzer import HeuristicAnalyzer, LlmAnalyzer, parse_llm_response, scrub_trading_language
from app.llm.prompts import AnalysisContext, SourceDescriptor, build_user_prompt

__all__ = [
    "HeuristicAnalyzer",
    "LlmAnalyzer",
    "parse_llm_response",
    "scrub_trading_language",
    "AnalysisContext",
    "SourceDescriptor",
    "build_user_prompt",
]
