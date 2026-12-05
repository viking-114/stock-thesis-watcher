"""Semantic analysis of an event against a thesis.

Two analyzers implement the same interface:

* :class:`HeuristicAnalyzer` — deterministic, offline, no API key. It matches
  the event text against the ticker's own configured signal vocabulary plus a
  table of generic material-event patterns. This is the default when no LLM is
  configured and the fallback whenever an LLM call fails, so the watcher never
  goes blind because a vendor is down.
* :class:`LlmAnalyzer` — sends the structured prompt to an OpenAI-compatible
  chat completions endpoint and validates the JSON that comes back.

Neither is trusted unconditionally. Output is clamped, trading language is
scrubbed, and the CRITICAL evidence rules in :mod:`app.thesis_engine` are
applied afterwards regardless of what the analyzer said.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.config import LlmSection
from app.llm.prompts import SYSTEM_PROMPT, AnalysisContext, build_user_prompt
from app.models import AnalysisResult, Classification, ImpactNature, RecommendedAction
from app.sources.base import FetchError, HttpClient

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #

# Trading directives that must never survive into stored output or an alert.
_TRADING_PHRASES = re.compile(
    r"\b("
    r"buy (?:the|this|more|shares|stock|dip|now)"
    r"|sell (?:the|this|your|shares|stock|now|out)"
    r"|short (?:the|this) (?:stock|name|shares)"
    r"|go(?:ing)? (?:long|short)"
    r"|take profits?"
    r"|add to (?:the )?position"
    r"|trim (?:the )?position"
    r"|use leverage|leveraged? (?:up|position)|margin (?:up|buy)"
    r"|price target"
    r"|(?:strong )?(?:buy|sell) rating"
    r")\b",
    re.IGNORECASE,
)


def scrub_trading_language(text: str) -> str:
    """Remove trading directives. This system monitors theses, it does not trade."""
    if not text:
        return ""
    return _TRADING_PHRASES.sub("[removed: not a trading system]", text)


# --------------------------------------------------------------------------- #
# Heuristic analyzer
# --------------------------------------------------------------------------- #

# (event_type, pattern, base severity, direction) — direction: -1 negative,
# +1 positive, 0 neutral.
EVENT_PATTERNS: list[tuple[str, re.Pattern[str], int, int]] = [
    ("guidance_cut", re.compile(r"\b(cut|lower(?:s|ed)?|reduce[sd]?|slash(?:es|ed)?|trim(?:s|med)?)\b[^.]{0,40}\b(guidance|outlook|forecast|estimates?)\b", re.I), 82, -1),
    ("guidance_cut", re.compile(r"\b(guidance|outlook|forecast)\b[^.]{0,30}\b(cut|lowered|reduced|slashed|missed?|below)\b", re.I), 80, -1),
    ("guidance_raise", re.compile(r"\b(rais(?:e|es|ed|ing)|lift(?:s|ed)?|boost(?:s|ed)?|increase[sd]?)\b[^.]{0,40}\b(guidance|outlook|forecast)\b", re.I), 72, 1),
    ("capex_cut", re.compile(r"\b(cut|cutting|reduce[sd]?|scal(?:e|es|ed|ing) back|pause[sd]?|delay(?:s|ed)?)\b[^.]{0,45}\b(capex|capital (?:expenditure|spending)|data cent(?:er|re) spending|ai spending|infrastructure spending)\b", re.I), 88, -1),
    ("capex_raise", re.compile(r"\b(rais(?:e|es|ed|ing)|increase[sd]?|expand(?:s|ed|ing)?)\b[^.]{0,45}\b(capex|capital (?:expenditure|spending)|ai (?:infrastructure|capex) spending)\b", re.I), 70, 1),
    ("major_customer_loss", re.compile(r"\b(lose[sd]?|lost|drop(?:s|ped)?|replac(?:e|es|ed|ing)|switch(?:es|ed)? away from|move[sd]? away from)\b[^.]{0,45}\b(customer|client|supplier|vendor|contract)\b", re.I), 85, -1),
    ("major_customer_win", re.compile(r"\b(win[s]?|won|secure[sd]?|award(?:ed)?|land(?:s|ed)?)\b[^.]{0,45}\b(contract|deal|order|design win|agreement)\b", re.I), 66, 1),
    ("contract_cancellation", re.compile(r"\b(cancel(?:s|led|lation)?|terminat(?:e|es|ed|ion)|scrap(?:s|ped)?)\b[^.]{0,45}\b(contract|order|deal|agreement|programme|program)\b", re.I), 86, -1),
    ("regulatory_ban", re.compile(r"\b(ban(?:s|ned)?|prohibit(?:s|ed)?|outlaw(?:s|ed)?|suspend(?:s|ed)? sales?|withdraw(?:s|n)? approval|revoke[sd]?)\b", re.I), 88, -1),
    ("regulatory_approval", re.compile(r"\b(approv(?:e|es|ed|al)|authoris(?:e|ed)|authoriz(?:e|ed)|clearance|granted)\b[^.]{0,40}\b(fda|regulator|agency|ema|commission)\b", re.I), 72, 1),
    ("clinical_trial_failure", re.compile(r"\b(trial|study)\b[^.]{0,40}\b(fail(?:s|ed|ure)?|miss(?:es|ed)? (?:the )?(?:primary )?endpoint|halted|discontinued|terminated)\b", re.I), 90, -1),
    ("clinical_trial_success", re.compile(r"\b(trial|study)\b[^.]{0,40}\b(succeed(?:s|ed)?|met (?:the )?(?:primary )?endpoint|positive (?:topline|results))\b", re.I), 76, 1),
    ("product_recall", re.compile(r"\b(recall(?:s|ed|ing)?)\b", re.I), 78, -1),
    ("product_delay", re.compile(r"\b(delay(?:s|ed)?|push(?:es|ed) back|slip(?:s|ped|page)?|postpone[sd]?)\b[^.]{0,45}\b(launch|schedule|timeline|first flight|production|ramp|release)\b", re.I), 68, -1),
    ("launch_failure", re.compile(r"\b(launch|flight|mission|rocket)\b[^.]{0,30}\b(fail(?:s|ed|ure)?|anomaly|lost|explod(?:e|ed|es)|destroyed)\b", re.I), 88, -1),
    ("launch_success", re.compile(r"\b(successful(?:ly)?)\b[^.]{0,30}\b(launch(?:ed|es)?|flight|mission|deploy(?:ed|ment))\b", re.I), 55, 1),
    ("plant_outage", re.compile(r"\b(outage|shutdown|shut down|halt(?:s|ed)?|suspend(?:s|ed)? (?:operations|production)|force majeure|strike)\b", re.I), 74, -1),
    ("accounting_issue", re.compile(r"\b(restat(?:e|es|ed|ement)|material weakness|accounting (?:probe|investigation|irregularit)|sec investigation|auditor resign)\b", re.I), 92, -1),
    ("executive_departure_ceo_cfo", re.compile(r"\b(ceo|chief executive|cfo|chief financial officer)\b[^.]{0,40}\b(resign(?:s|ed|ation)?|step(?:s|ping)? down|depart(?:s|ure)?|ousted|fired)\b", re.I), 76, -1),
    ("dividend_cut", re.compile(r"\b(dividend)\b[^.]{0,30}\b(cut|suspend(?:s|ed)?|omit(?:s|ted)?|reduce[sd]?)\b", re.I), 88, -1),
    ("dividend_raise", re.compile(r"\b(rais(?:e|es|ed)|increase[sd]?|hike[sd]?)\b[^.]{0,25}\b(dividend)\b", re.I), 58, 1),
    ("capital_raise", re.compile(r"\b(offering|secondary|convertible notes?|equity raise|dilut(?:e|ed|ion|ive))\b", re.I), 62, -1),
    ("market_share_shift", re.compile(r"\b(market share)\b[^.]{0,40}\b(loss|lost|declin(?:e|ed|ing)|gain(?:s|ed)?|shift(?:s|ed)?)\b", re.I), 70, 0),
    ("margin_change", re.compile(r"\b(gross|operating)\s+margins?\b[^.]{0,40}\b(compress|declin|fall|fell|drop|contract|erode)", re.I), 76, -1),
    ("litigation", re.compile(r"\b(lawsuit|sue[sd]?|litigation|court rul(?:es|ed|ing)|verdict|settlement|antitrust)\b", re.I), 60, -1),
    ("earnings_result", re.compile(r"\b(quarterly results|q[1-4] (?:results|earnings)|reports? (?:first|second|third|fourth)[- ]quarter|earnings (?:beat|miss|report))\b", re.I), 60, 0),
    ("capacity_expansion", re.compile(r"\b(expand(?:s|ed|ing)?|new (?:plant|fab|facility|capacity)|capacity expansion|breaks? ground)\b", re.I), 55, 1),
]

# Scheduling and housekeeping announcements. These are the single biggest
# source of false positives: "Company to Announce Third Quarter Results" shares
# a lot of vocabulary with a thesis-breaking condition while saying nothing at
# all. Forced to INFO unless a genuinely negative event pattern also matched.
ADMIN_PATTERNS = re.compile(
    r"\b(to (?:announce|report|release|host|webcast|present)\b[^.]{0,60}"
    r"\b(?:results|earnings|call|conference|webcast|meeting)"
    r"|conference call (?:and webcast )?(?:will|to) be held"
    r"|will (?:announce|report|release)\b[^.]{0,40}\b(?:results|earnings)"
    r"|schedules? (?:its )?(?:first|second|third|fourth)[- ]quarter"
    r"|to participate in\b[^.]{0,50}\bconference"
    r"|declares (?:regular )?(?:quarterly )?dividend"
    r"|annual meeting of (?:share|stock)holders"
    r"|investor day"
    r"|appoints?\b[^.]{0,40}\bboard of directors)\b",
    re.IGNORECASE,
)

# Anything matching these is commentary, not evidence.
NON_EVIDENCE_PATTERNS = re.compile(
    r"\b(price target|analyst[s]? (?:say|said|expect|rate|rating|upgrade|downgrade)|"
    r"upgrade[sd]? to|downgrade[sd]? to|stock (?:jump|surge|slid|fell|rose|drop|plunge|soar)|"
    r"shares (?:jump|surge|slid|fell|rose|drop|plunge|soar|climb)|best (?:stock|buy)|"
    r"top picks?|why .{0,30}stock|should you (?:buy|own)|"
    # Explainers, listicles and guides: topical vocabulary, zero news content.
    r"tech explainer|explainer:|what is |a guide to|how to |beginner'?s guide|"
    r"everything you need to know|deep dive into|the rise of )",
    re.IGNORECASE,
)

_WORD = re.compile(r"[a-z][a-z0-9'\-]{2,}")
_SIGNAL_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "not", "does", "than",
    "over", "into", "its", "their", "there", "which", "while", "have", "has",
    "are", "was", "were", "been", "being", "more", "less", "such", "them",
    "remain", "remains", "continue", "continues", "stay", "stays", "does",
}


def _significant(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _SIGNAL_STOPWORDS}


def _signal_overlap(event_terms: set[str], signal: str) -> float:
    """Fraction of a configured signal's distinctive words present in the event."""
    terms = _significant(signal)
    if not terms:
        return 0.0
    return len(terms & event_terms) / len(terms)


class HeuristicAnalyzer:
    """Deterministic analyzer. Conservative by construction."""

    name = "heuristic"

    def __init__(
        self, signal_match_threshold: float = 0.34, min_severity_for_score_change: int = 55
    ) -> None:
        self.signal_match_threshold = signal_match_threshold
        self.min_severity_for_score_change = min_severity_for_score_change

    async def analyze(self, ctx: AnalysisContext) -> AnalysisResult:
        return self.analyze_sync(ctx)

    def analyze_sync(self, ctx: AnalysisContext) -> AnalysisResult:
        text = f"{ctx.headline}. {ctx.body}".strip()
        terms = _significant(text)
        t = ctx.thesis

        breaking, breaking_score = self._best_signal(terms, t.thesis_breaking_conditions)
        warning, warning_score = self._best_signal(terms, t.warning_signals)
        positive, positive_score = self._best_signal(terms, t.positive_signals)
        assumption, _ = self._best_signal(terms, t.critical_assumptions)

        event_type, pattern_severity, direction = self._match_pattern(text)
        commentary = bool(NON_EVIDENCE_PATTERNS.search(text))
        # Administrative notices are only INFO when nothing negative was found;
        # "schedules call to discuss the guidance cut" must still register.
        administrative = bool(ADMIN_PATTERNS.search(text)) and not (
            direction < 0 and pattern_severity >= 70
        )

        best_source = ctx.best_source_score
        tier1 = ctx.has_primary_source

        # ---- classification -------------------------------------------------
        classification = Classification.INFO
        severity = 0
        nature = ImpactNature.UNCLEAR

        if administrative:
            classification = Classification.INFO
            severity = 10
            event_type = "scheduling_notice"
        elif commentary and not tier1:
            classification = Classification.INFO
            severity = 15
        elif (
            breaking_score >= self.signal_match_threshold
            and direction < 0
            and pattern_severity >= 55
        ):
            # A breaking condition must be matched by an actual negative event,
            # not just by shared vocabulary. Word overlap alone is far too easy
            # to trigger on routine corporate prose.
            classification = Classification.CRITICAL
            severity = max(pattern_severity, 75)
            nature = ImpactNature.STRUCTURAL
        elif direction < 0 and pattern_severity >= 80 and (tier1 or best_source >= 80):
            classification = Classification.CRITICAL
            severity = pattern_severity
            nature = ImpactNature.UNCLEAR
        elif warning_score >= self.signal_match_threshold or (direction < 0 and pattern_severity >= 55):
            classification = Classification.WATCH
            severity = max(pattern_severity if direction < 0 else 0, 45)
            nature = ImpactNature.TEMPORARY if pattern_severity < 70 else ImpactNature.UNCLEAR
        elif positive_score >= self.signal_match_threshold or (direction > 0 and pattern_severity >= 60):
            classification = Classification.POSITIVE
            severity = max(pattern_severity if direction > 0 else 0, 45)
        else:
            classification = Classification.INFO
            severity = min(pattern_severity, 30)

        # Tier 4 alone can never be more than WATCH; the evidence gate would
        # downgrade it anyway, but keeping it honest here avoids noisy records.
        if ctx.only_tier4 and classification is Classification.CRITICAL:
            classification = Classification.WATCH
            severity = min(severity, 55)

        confidence = self._confidence(ctx, classification, commentary)
        change = self._score_change(classification, severity, confidence, tier1)

        affected = ""
        if classification in (Classification.CRITICAL, Classification.WATCH):
            affected = breaking or warning or assumption or ""
        elif classification is Classification.POSITIVE:
            affected = positive or assumption or ""

        reason = self._reasoning(classification, event_type, affected, ctx)

        return AnalysisResult(
            ticker=t.ticker,
            event_summary=scrub_trading_language(ctx.headline)[:600],
            classification=classification,
            severity_score=severity,
            confidence_score=confidence,
            thesis_score_change=change,
            affected_assumption=affected[:400],
            temporary_or_structural=nature,
            reasoning_summary=reason,
            recommended_action=_action_for(classification, severity),
            event_type=event_type,
            analyzer=self.name,
        )

    def _best_signal(self, terms: set[str], signals: list[str]) -> tuple[str, float]:
        best, best_score = "", 0.0
        for signal in signals:
            score = _signal_overlap(terms, signal)
            if score > best_score:
                best, best_score = signal, score
        return best, best_score

    def _match_pattern(self, text: str) -> tuple[str, int, int]:
        best: tuple[str, int, int] = ("other", 0, 0)
        for event_type, pattern, severity, direction in EVENT_PATTERNS:
            if pattern.search(text) and severity > best[1]:
                best = (event_type, severity, direction)
        return best

    def _confidence(
        self, ctx: AnalysisContext, classification: Classification, commentary: bool
    ) -> int:
        base = min(ctx.best_source_score, 95)
        if len(ctx.sources) > 1:
            base = min(base + 5 * (len(ctx.sources) - 1), 96)
        if commentary:
            base = min(base, 40)
        if classification is Classification.INFO:
            base = min(base, 60)
        # A keyword matcher should not claim certainty on a semantic call.
        return max(10, min(base - 8, 90))

    def _score_change(
        self, classification: Classification, severity: int, confidence: int, tier1: bool
    ) -> int:
        if classification is Classification.INFO:
            return 0
        # A keyword match that only reached middling severity is a flag to read,
        # not a reason to restate the thesis score.
        if severity < self.min_severity_for_score_change:
            return 0
        magnitude = max(1, round(severity / 12))
        if classification is Classification.WATCH:
            magnitude = min(magnitude, 3)
        if not tier1:
            magnitude = max(1, magnitude - 1)
        if confidence < 60:
            return 0
        if classification is Classification.POSITIVE:
            return magnitude
        return -magnitude

    def _reasoning(
        self, classification: Classification, event_type: str, affected: str, ctx: AnalysisContext
    ) -> str:
        if classification is Classification.INFO:
            return (
                "No stated thesis assumption is engaged by this item; recorded for history only."
            )
        tiers = ", ".join(sorted({f"tier {s.tier}" for s in ctx.sources})) or "unknown tier"
        target = affected or "a monitored thesis signal"
        return (
            f"Pattern-matched as '{event_type}' and mapped to: {target}. "
            f"Evidence quality: {tiers}. Deterministic keyword analysis — treat as a "
            f"flag for review rather than a semantic judgement."
        )


def _action_for(classification: Classification, severity: int) -> RecommendedAction:
    if classification is Classification.CRITICAL:
        return RecommendedAction.REVIEW_POSITION
    if classification is Classification.WATCH:
        return RecommendedAction.MONITOR
    if classification is Classification.POSITIVE and severity >= 75:
        return RecommendedAction.MONITOR
    return RecommendedAction.NO_ACTION


# --------------------------------------------------------------------------- #
# LLM analyzer
# --------------------------------------------------------------------------- #


class LlmAnalyzer:
    """OpenAI-compatible chat completions client.

    Falls back to the heuristic analyzer on any failure — network, rate limit,
    malformed JSON — so a vendor outage degrades quality, not availability.
    """

    name = "llm"

    def __init__(
        self,
        http: HttpClient,
        config: LlmSection,
        api_key: str,
        base_url: str,
        fallback: HeuristicAnalyzer | None = None,
    ) -> None:
        self.http = http
        self.config = config
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.fallback = fallback or HeuristicAnalyzer()
        self.last_error: str | None = None
        self.last_success: bool | None = None
        # Learned once per process: model generations disagree about parameter
        # names (max_tokens vs max_completion_tokens) and about whether
        # temperature may be set at all. Rather than hardcoding a model table
        # that goes stale, the first rejection teaches the client and every
        # later call uses the corrected shape.
        self._token_param = "max_tokens"
        self._dropped_params: set[str] = set()

    async def analyze(self, ctx: AnalysisContext) -> AnalysisResult:
        try:
            payload = await self._call(build_user_prompt(ctx))
            result = parse_llm_response(payload, ctx)
            self.last_success = True
            self.last_error = None
            log.debug(
                "llm analysis",
                extra={
                    "ticker": result.ticker,
                    "classification": result.classification.value,
                    "severity": result.severity_score,
                },
            )
            return result
        except Exception as exc:
            self.last_success = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning(
                "llm analysis failed, falling back to heuristic",
                extra={"ticker": ctx.thesis.ticker, "error": self.last_error},
            )
            result = self.fallback.analyze_sync(ctx)
            result.analyzer = "heuristic_fallback"
            return result

    def _build_body(self, user_prompt: str, system: str = SYSTEM_PROMPT) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.config.model,
            self._token_param: self.config.max_output_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
        }
        if "temperature" not in self._dropped_params:
            body["temperature"] = self.config.temperature
        if "response_format" not in self._dropped_params:
            body["response_format"] = {"type": "json_object"}
        return body

    def _adapt(self, error: dict[str, Any]) -> bool:
        """Learn from a 400 and return True if the request is worth retrying."""
        param = str(error.get("param") or "")
        message = str(error.get("message") or "")

        if param == "max_tokens" or "max_completion_tokens" in message:
            if self._token_param != "max_completion_tokens":
                self._token_param = "max_completion_tokens"
                log.info("llm: switching to max_completion_tokens for %s", self.config.model)
                return True
            return False

        if param in ("temperature", "response_format") and param not in self._dropped_params:
            self._dropped_params.add(param)
            log.info("llm: %s not supported by %s, dropping it", param, self.config.model)
            return True

        return False

    async def _call(self, user_prompt: str) -> str:
        return await self._chat(SYSTEM_PROMPT, user_prompt)

    async def translate(self, text: str, language_name: str) -> str:
        """Translate free text, preserving names, tickers, numbers and links.

        Used as the localisation backstop for text this system did not write in
        the output language itself — a wire headline, or output from the
        offline analyzer after an LLM failure.
        """
        system = (
            "You are a translator for a financial monitoring system. Translate the "
            f"user's text into {language_name}. Preserve company names, ticker "
            "symbols, product names, numbers, percentages and URLs exactly as "
            "they appear. Do not add, remove, soften or explain anything. Do not "
            "add quotation marks. Return only the translation."
        )
        return (await self._chat(system, text, json_mode=False)).strip()

    async def _chat(self, system: str, user_prompt: str, json_mode: bool = True) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"}

        for _ in range(4):  # at most three parameter corrections
            body = self._build_body(user_prompt, system=system)
            if not json_mode:
                body.pop("response_format", None)
            response = await self.http.request(
                "POST",
                url,
                json=body,
                headers=headers,
                timeout=self.config.timeout_seconds,
                allow_client_errors=True,
            )
            if response.status_code == 200:
                break
            try:
                error = response.json().get("error", {})
            except ValueError:
                raise FetchError(f"HTTP {response.status_code} from the LLM endpoint")
            if not self._adapt(error):
                raise FetchError(
                    f"LLM rejected the request ({response.status_code}): "
                    f"{str(error.get('message'))[:200]}"
                )
        else:
            raise FetchError("LLM kept rejecting the request parameters")

        try:
            data = response.json()
        except ValueError as exc:
            raise FetchError(f"malformed JSON from the LLM endpoint: {exc}") from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise FetchError(f"unexpected LLM response shape: {exc}") from exc
        if not content:
            # Reasoning models can spend the whole budget before emitting text.
            finish = (data.get("choices") or [{}])[0].get("finish_reason")
            raise FetchError(f"LLM returned no content (finish_reason={finish})")
        return content

    async def ping(self) -> bool:
        """Cheap liveness probe used by the health checker."""
        try:
            await self._call("Reply with {\"ticker\":\"TEST\",\"classification\":\"INFO\"}")
            self.last_success = True
            return True
        except Exception as exc:
            self.last_success = False
            self.last_error = str(exc)
            return False


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def parse_llm_response(content: str, ctx: AnalysisContext) -> AnalysisResult:
    """Validate and clamp the model's JSON into an :class:`AnalysisResult`."""
    if not content or not content.strip():
        raise ValueError("empty LLM response")

    raw = content.strip()
    if not raw.startswith("{"):
        match = _JSON_BLOCK.search(raw)
        if not match:
            raise ValueError("no JSON object in LLM response")
        raw = match.group(0)

    data: Any = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("LLM response was not a JSON object")

    classification = _enum(
        Classification, str(data.get("classification", "INFO")).upper(), Classification.INFO
    )
    nature = _enum(
        ImpactNature, str(data.get("temporary_or_structural", "unclear")).lower(),
        ImpactNature.UNCLEAR,
    )
    action = _enum(
        RecommendedAction, str(data.get("recommended_action", "no_action")).lower(),
        RecommendedAction.NO_ACTION,
    )

    result = AnalysisResult(
        ticker=ctx.thesis.ticker,  # never trust the model to echo the ticker
        event_summary=scrub_trading_language(str(data.get("event_summary", "")))[:800],
        classification=classification,
        severity_score=_as_int(data.get("severity_score"), 0),
        confidence_score=_as_int(data.get("confidence_score"), 0),
        thesis_score_change=_as_int(data.get("thesis_score_change"), 0),
        affected_assumption=str(data.get("affected_assumption", ""))[:500],
        temporary_or_structural=nature,
        reasoning_summary=scrub_trading_language(str(data.get("reasoning_summary", "")))[:1200],
        recommended_action=action,
        event_type=str(data.get("event_type", "other"))[:64] or "other",
        analyzer="llm",
    )

    # INFO must never carry a score change, whatever the model says.
    if result.classification is Classification.INFO:
        result.thesis_score_change = 0
    return result


def _enum(enum_cls: Any, value: str, default: Any) -> Any:
    try:
        return enum_cls(value)
    except ValueError:
        return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default
