"""Prompt construction for semantic thesis analysis.

The model is given the thesis, the assumptions that would have to break, the
reliability of the sources, the event text and the recent history for the same
ticker. It is asked for one thing only: does this move the thesis, and is the
damage temporary or structural.

It is explicitly not asked for a trading opinion, and the schema gives it
nowhere to put one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from app.config import TickerThesis
from app.i18n import DEFAULT_LANGUAGE, LANGUAGE_NAMES

SYSTEM_PROMPT = """\
You are an investment-thesis monitoring analyst. You are NOT a trading system.

Your only job: decide whether a news item materially weakens, invalidates or
strengthens a specific pre-existing investment thesis.

Operating rules:
1. Judge the EVENT against the STATED THESIS AND ASSUMPTIONS. Ignore anything
   that does not speak to them, however dramatic the headline.
2. Weight evidence by source reliability. Tier 1 is a primary source (company
   filing, official release, regulator). Tier 2 is top-tier financial media.
   Tier 3 is reputable but secondary. Tier 4 is social media and forums --
   Tier 4 alone is NEVER sufficient evidence for anything material.
3. Distinguish a TEMPORARY problem (one quarter, one-off, cyclical, weather,
   supply timing, a single contract) from STRUCTURAL damage (the mechanism the
   thesis depends on has changed). This distinction is the most important
   judgement you make.
4. Stock price moves, analyst ratings, price targets, valuation opinions and
   speculation are NOT material evidence. Classify them INFO.
5. Be conservative. A rumour, an unnamed source, a preview, a "could" or a
   "may" is at most WATCH. Reserve CRITICAL for evidence that a core assumption
   is actually breaking.
6. Never recommend buying, selling, shorting, hedging, option strategies or
   leverage. Never state a price target. The only actions available to you are
   no_action, monitor and review_position.

Classification meanings:
  INFO      Normal news. No thesis impact.
  WATCH     Possible thesis impact, evidence insufficient or early.
  CRITICAL  Material evidence a core assumption may be breaking.
  POSITIVE  Material strengthening of the thesis.

thesis_score_change is an integer, normally between -12 and +12, and 0 for
INFO. Propose a non-zero change only when the event genuinely alters the
probability that the thesis plays out. Repetition of an already-known fact is 0.

Respond with a single JSON object and nothing else.
"""

RESPONSE_SCHEMA = {
    "ticker": "string, the ticker under analysis",
    "event_summary": "string, one or two factual sentences, no speculation",
    "classification": "one of INFO | WATCH | CRITICAL | POSITIVE",
    "severity_score": "integer 0-100, how materially this bears on the thesis",
    "confidence_score": "integer 0-100, confidence given source quality and specificity",
    "thesis_score_change": "integer, typically -12..+12, 0 if no thesis impact",
    "affected_assumption": "string, quote or paraphrase the specific assumption touched, '' if none",
    "temporary_or_structural": "one of temporary | structural | unclear",
    "reasoning_summary": "string, 1-3 sentences explaining WHY it matters for the thesis",
    "recommended_action": "one of no_action | monitor | review_position",
    "event_type": (
        "one of guidance_cut | guidance_raise | earnings_result | contract_win | "
        "contract_cancellation | major_customer_loss | major_customer_win | "
        "regulatory_ban | regulatory_approval | regulatory_change | "
        "clinical_trial_success | clinical_trial_failure | product_launch | "
        "product_delay | product_recall | capacity_expansion | capex_cut | "
        "capex_raise | market_share_shift | margin_change | accounting_issue | "
        "executive_departure_ceo_cfo | dividend_cut | dividend_raise | "
        "launch_failure | launch_success | plant_outage | capital_raise | "
        "litigation | analyst_opinion | price_move | other"
    ),
}


@dataclass
class SourceDescriptor:
    name: str
    domain: str
    tier: int
    score: int
    url: str
    is_primary: bool = False
    filing_form: str | None = None


@dataclass
class AnalysisContext:
    """Everything the analyzer sees for one story/ticker pair."""

    thesis: TickerThesis
    current_score: int
    headline: str
    body: str
    sources: list[SourceDescriptor]
    published_at: datetime | None = None
    related_events: list[str] = field(default_factory=list)
    recent_warnings: list[str] = field(default_factory=list)
    # Language for the model's free-text output. The reasoning is done against
    # an English thesis either way; only the prose that reaches the user is
    # translated, so nothing is lost in the analysis itself.
    language: str = DEFAULT_LANGUAGE

    @property
    def best_source_score(self) -> int:
        return max((s.score for s in self.sources), default=0)

    @property
    def has_primary_source(self) -> bool:
        return any(s.is_primary or s.tier == 1 for s in self.sources)

    @property
    def only_tier4(self) -> bool:
        return bool(self.sources) and all(s.tier == 4 for s in self.sources)


def _language_instruction(language: str) -> str:
    """Tell the model which language the human-readable fields must use.

    Only the prose fields are translated. ``classification``,
    ``recommended_action``, ``event_type`` and ``temporary_or_structural`` stay
    in their fixed English vocabulary because they are parsed into enums and
    stored — translating them would break every downstream query.
    """
    if language == DEFAULT_LANGUAGE:
        return ""
    name = LANGUAGE_NAMES.get(language, language)
    return f"""### OUTPUT LANGUAGE
Write event_summary, affected_assumption and reasoning_summary in {name}.
Translate the substance rather than the words: the reader is an investor who
wants the finance and technology terms to read naturally. Keep company names,
ticker symbols, product names and numbers in their original form.

All other fields keep their exact English values from the lists above:
classification, recommended_action, temporary_or_structural and event_type are
machine-parsed identifiers, not prose. Do not translate them."""


def _bullets(items: list[str], limit: int = 8) -> str:
    if not items:
        return "  (none recorded)"
    return "\n".join(f"  - {item}" for item in items[:limit])


def build_user_prompt(ctx: AnalysisContext) -> str:
    t = ctx.thesis
    source_lines = "\n".join(
        f"  - {s.name} [{s.domain or 'unknown'}] tier={s.tier} reliability={s.score}"
        f"{' PRIMARY' if s.is_primary or s.tier == 1 else ''}"
        f"{f' form={s.filing_form}' if s.filing_form else ''}\n    {s.url}"
        for s in ctx.sources[:6]
    ) or "  (no sources)"

    related = _bullets(ctx.related_events, limit=6)
    warnings = _bullets(ctx.recent_warnings, limit=6)
    published = ctx.published_at.isoformat() if ctx.published_at else "unknown"

    return f"""\
### POSITION
Ticker: {t.ticker}
Company: {t.company_name}
Portfolio role: {t.portfolio_role}
Current thesis score: {ctx.current_score}/100

### INVESTMENT THESIS
{t.investment_thesis.strip()}

### KEY GROWTH DRIVERS
{_bullets(t.key_growth_drivers)}

### CRITICAL ASSUMPTIONS (these are what an event must speak to)
{_bullets(t.critical_assumptions)}

### POSITIVE SIGNALS
{_bullets(t.positive_signals)}

### WARNING SIGNALS
{_bullets(t.warning_signals)}

### THESIS-BREAKING CONDITIONS (candidates for CRITICAL)
{_bullets(t.thesis_breaking_conditions)}

### SOURCES REPORTING THIS EVENT
{source_lines}

### EVENT
Published: {published}
Headline: {ctx.headline}
Body: {ctx.body[:4000] if ctx.body else "(no body text available)"}

### RECENT RELATED EVENTS FOR THIS TICKER (last {len(ctx.related_events)} recorded)
{related}

### RECENT WARNINGS ALREADY LOGGED
{warnings}

### TASK
Assess this event against the thesis above. Return JSON matching exactly these
keys:

{json.dumps(RESPONSE_SCHEMA, indent=2)}

{_language_instruction(ctx.language)}

Remember: if the sources are only Tier 3 or Tier 4, or the event is analyst
commentary, a price move or speculation, the classification is INFO or at most
WATCH, and thesis_score_change is 0.
"""
