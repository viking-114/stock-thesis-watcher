"""The pipeline: raw items in, thesis judgements out.

    fetch -> normalize -> deduplicate -> identify ticker(s) -> extract event
          -> classify source reliability -> compare against thesis
          -> decide materiality -> score confidence -> update history -> alert

Two pieces of this module carry most of the system's value:

:class:`TickerMatcher`
    Attribution without ticker-specific code. Each thesis supplies its own
    strong/weak/exclude vocabulary, so "Marvel Studios" never becomes MRVL and
    "Constellation Brands" never becomes CEG.

:class:`EvidenceEvaluator`
    The gate that stops sensational headlines becoming CRITICAL alerts. An
    analyzer may *propose* CRITICAL; it only survives if rule A, B or C holds.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta

from app.config import Config, TickerThesis
from app.database import Database, to_utc
from app.dedup import Deduplicator, content_hash, url_hash
from app.i18n import Translator, get_translator
from app.localiser import Localiser
from app.llm.analyzer import HeuristicAnalyzer, LlmAnalyzer
from app.llm.prompts import AnalysisContext, SourceDescriptor
from app.models import (
    AlertState,
    AnalysisResult,
    Classification,
    EvidenceAssessment,
    EvidenceRule,
    RawItem,
    RecommendedAction,
    SourceArticle,
    ThesisEvent,
    utcnow,
)
from app.reliability import Reliability, ReliabilityClassifier
from app.scoring import ScoreDecision, ScoringEngine

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Ticker attribution
# --------------------------------------------------------------------------- #


@dataclass
class TickerMatch:
    ticker: str
    relevance: int          # 0-100, drives the LLM pre-filter
    matched_terms: list[str]
    via: str                # hint | symbol | strong | weak


class TickerMatcher:
    """Maps free text to tickers using each thesis's own vocabulary."""

    def __init__(self, theses: list[TickerThesis]) -> None:
        self.theses = theses
        self._strong: dict[str, list[re.Pattern[str]]] = {}
        self._weak: dict[str, list[re.Pattern[str]]] = {}
        self._exclude: dict[str, list[re.Pattern[str]]] = {}
        self._symbol: dict[str, re.Pattern[str]] = {}

        for thesis in theses:
            t = thesis.ticker
            self._strong[t] = [_term_pattern(x) for x in thesis.keywords.strong]
            self._strong[t].append(_term_pattern(thesis.company_name))
            self._weak[t] = [_term_pattern(x) for x in thesis.keywords.weak]
            self._exclude[t] = [_term_pattern(x) for x in thesis.keywords.exclude]
            # "NVDA", "(NASDAQ: NVDA)", "$NVDA", "NYSE:PG" — but not the word
            # "PM" in ordinary prose, hence the required exchange/$ context for
            # short symbols.
            if len(t) <= 2:
                self._symbol[t] = re.compile(
                    rf"(?:\$|(?:NASDAQ|NYSE|N[A-Z]{{2,4}})\s*:\s*){t}\b", re.IGNORECASE
                )
            else:
                self._symbol[t] = re.compile(
                    rf"(?:\$|\b(?:NASDAQ|NYSE)\s*:\s*)?\b{t}\b"
                )

    def match(self, item: RawItem) -> list[TickerMatch]:
        title = item.title or ""
        body = item.summary or ""
        text = f"{title}\n{body}"

        candidates = [
            th for th in self.theses
            if not item.restrict_tickers or th.ticker in item.restrict_tickers
        ]
        matches: list[TickerMatch] = []

        for thesis in candidates:
            ticker = thesis.ticker

            if ticker in item.hint_tickers:
                matches.append(
                    TickerMatch(ticker, relevance=95, matched_terms=["source attribution"],
                                via="hint")
                )
                continue

            strong_hits = _hits(self._strong[ticker], text)
            if _any(self._exclude[ticker], text) and not strong_hits:
                continue

            if strong_hits:
                in_title = bool(_hits(self._strong[ticker], title))
                matches.append(
                    TickerMatch(
                        ticker,
                        relevance=90 if in_title else 70,
                        matched_terms=strong_hits[:5],
                        via="strong",
                    )
                )
                continue

            if self._symbol[ticker].search(text):
                matches.append(
                    TickerMatch(ticker, relevance=75, matched_terms=[ticker], via="symbol")
                )
                continue

            weak_hits = _hits(self._weak[ticker], text)
            if len(weak_hits) >= 2:
                matches.append(
                    TickerMatch(ticker, relevance=55, matched_terms=weak_hits[:5], via="weak")
                )
            elif len(weak_hits) == 1 and _hits(self._weak[ticker], title):
                # One distinctive product name in the headline is worth a look,
                # but at low relevance so the pre-filter can drop it.
                matches.append(
                    TickerMatch(ticker, relevance=35, matched_terms=weak_hits, via="weak")
                )

        return matches


def _term_pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(term.strip())
    # Allow "&"/"and" and hyphen/space to vary: "Procter & Gamble" / "Procter and Gamble".
    escaped = escaped.replace(r"\&", r"(?:&|and)").replace(r"\-", r"[-\s]")
    return re.compile(rf"(?<![\w]){escaped}(?![\w])", re.IGNORECASE)


def _hits(patterns: list[re.Pattern[str]], text: str) -> list[str]:
    found: list[str] = []
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            found.append(match.group(0))
    return found


def _any(patterns: list[re.Pattern[str]], text: str) -> bool:
    return any(p.search(text) for p in patterns)


# --------------------------------------------------------------------------- #
# CRITICAL evidence rules
# --------------------------------------------------------------------------- #


class EvidenceEvaluator:
    """Implements the CRITICAL evidence requirements.

    A: a primary source confirms it (filing, official release, regulator).
    B: at least N independent Tier-2 sources report the same event.
    C: one very high reliability source plus an objectively material event type.

    Tier 4 contributes to none of them. A story known only to social media can
    become WATCH — never CRITICAL.
    """

    def __init__(self, config: Config) -> None:
        self.alerts = config.app_config.alerts
        self.sec_material_forms = {f.upper() for f in config.app_config.sec.material_forms}
        self.tier4_can_escalate = config.app_config.sources.tier4_can_escalate
        # The note ends up under "Assessment" in the alert, so it is user-facing
        # text and follows the configured output language.
        self.t: Translator = get_translator(config.language)

    def evaluate(
        self, sources: list[SourceDescriptor], analysis: AnalysisResult
    ) -> EvidenceAssessment:
        usable = [s for s in sources if s.tier < 4 or self.tier4_can_escalate]
        primary = [s for s in usable if s.is_primary or s.tier == 1]
        tier2_domains = {s.domain for s in usable if 1 < s.tier <= 2 and s.domain}
        best = max((s.score for s in usable), default=0)

        assessment = EvidenceAssessment(
            primary_sources=len(primary),
            tier2_sources=len(tier2_domains),
            best_source_score=best,
        )

        if not usable:
            assessment.note = self.t("evidence.tier4_only")
            return assessment

        # Rule A — primary source confirmation.
        if primary:
            filings = [s.filing_form for s in primary if s.filing_form]
            material_filing = any(f and f.upper() in self.sec_material_forms for f in filings)
            detail = (
                f"SEC {', '.join(sorted({f for f in filings if f}))}"
                if filings else primary[0].name
            )
            assessment.rule = EvidenceRule.A_PRIMARY_SOURCE
            assessment.satisfied = True
            assessment.note = self.t("evidence.rule_a", detail=detail) + (
                self.t("evidence.rule_a.material") if material_filing else "."
            )
            return assessment

        # Rule B — independent corroboration by top-tier media.
        if len(tier2_domains) >= self.alerts.independent_tier2_sources_required:
            assessment.rule = EvidenceRule.B_TWO_TIER2
            assessment.satisfied = True
            assessment.note = self.t(
                "evidence.rule_b",
                n=len(tier2_domains),
                domains=", ".join(sorted(tier2_domains)),
            )
            return assessment

        # Rule C — one highly credible source plus an objectively material event.
        material_type = analysis.event_type in set(self.alerts.material_event_types)
        if (
            best >= self.alerts.rule_c_min_source_score
            and analysis.severity_score >= self.alerts.rule_c_min_severity
            and material_type
        ):
            assessment.rule = EvidenceRule.C_CREDIBLE_PLUS_MATERIAL
            assessment.satisfied = True
            assessment.note = self.t(
                "evidence.rule_c",
                score=best,
                event_type=analysis.event_type,
                severity=analysis.severity_score,
            )
            return assessment

        missing = []
        if not primary:
            missing.append(self.t("evidence.missing.primary"))
        if len(tier2_domains) < self.alerts.independent_tier2_sources_required:
            missing.append(
                self.t(
                    "evidence.missing.tier2",
                    have=len(tier2_domains),
                    need=self.alerts.independent_tier2_sources_required,
                )
            )
        if not material_type:
            missing.append(
                self.t("evidence.missing.material", event_type=analysis.event_type)
            )
        assessment.note = self.t("evidence.insufficient", reasons="; ".join(missing))
        return assessment

    def thresholds_met(self, analysis: AnalysisResult) -> tuple[bool, str]:
        if analysis.confidence_score < self.alerts.critical_min_confidence:
            return False, (
                f"confidence {analysis.confidence_score} < "
                f"{self.alerts.critical_min_confidence}"
            )
        if analysis.severity_score < self.alerts.critical_min_severity:
            return False, (
                f"severity {analysis.severity_score} < {self.alerts.critical_min_severity}"
            )
        return True, ""


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #


@dataclass
class StoredArticle:
    article_id: int
    descriptor: SourceDescriptor
    item: RawItem
    dedup_group: str
    matches: list[TickerMatch]

    @property
    def tickers(self) -> list[str]:
        return [m.ticker for m in self.matches]

    def relevance_for(self, ticker: str) -> int:
        return max((m.relevance for m in self.matches if m.ticker == ticker), default=0)


@dataclass
class ProcessedEvent:
    """Everything the notifier needs, without another database round trip."""

    event_id: int
    ticker: str
    classification: Classification
    analysis: AnalysisResult
    evidence: EvidenceAssessment
    score_decision: ScoreDecision
    sources: list[SourceDescriptor]
    headline: str
    is_new: bool = True
    needs_immediate_alert: bool = False


@dataclass
class PipelineResult:
    items_seen: int = 0
    items_new: int = 0
    duplicates: int = 0
    unattributed: int = 0
    events: list[ProcessedEvent] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class ThesisEngine:
    """Turns fetched items into stored, scored, alert-ready thesis events."""

    def __init__(
        self,
        config: Config,
        db: Database,
        analyzer: LlmAnalyzer | HeuristicAnalyzer,
        scoring: ScoringEngine,
    ) -> None:
        self.config = config
        self.db = db
        self.analyzer = analyzer
        self.scoring = scoring
        self.t: Translator = get_translator(config.language)
        # Backstop for text this system did not author in the output
        # language: wire headlines, and heuristic output after an LLM failure.
        self.localiser = Localiser(db, analyzer, config.language)
        self.matcher = TickerMatcher(config.thesis.tickers)
        self.reliability = ReliabilityClassifier(config.app_config.sources)
        self.evidence = EvidenceEvaluator(config)
        self.dedup = Deduplicator(
            db,
            lookback_hours=config.app_config.dedup.lookback_hours,
            similarity_threshold=config.app_config.dedup.title_similarity_threshold,
            min_token_overlap=config.app_config.dedup.min_token_overlap,
        )

    # -- stage 1: ingest ---------------------------------------------------
    def ingest(self, items: list[RawItem]) -> tuple[list[StoredArticle], PipelineResult]:
        result = PipelineResult(items_seen=len(items))
        stored: list[StoredArticle] = []
        self.dedup.reset_batch()

        for item in items:
            try:
                decision = self.dedup.assess(item)
            except Exception as exc:  # pragma: no cover - defensive
                result.errors.append(f"dedup failed for {item.url}: {exc}")
                continue

            if decision.is_exact_duplicate:
                result.duplicates += 1
                continue

            matches = self.matcher.match(item)
            if not matches:
                result.unattributed += 1
                continue

            reliability = self.reliability.classify(
                item.url, item.source_domain_hint, item.is_primary_source
            )

            article = SourceArticle(
                url=item.url,
                url_hash=url_hash(item.url),
                content_hash=content_hash(item.title),
                title=item.title,
                summary=item.summary,
                provider=item.provider,
                source_name=item.source_name,
                source_domain=reliability.domain,
                source_tier=reliability.tier,
                source_score=reliability.score,
                is_primary_source=reliability.is_primary,
                filing_form=item.filing_form,
                published_at=item.published_at,
                tickers=",".join(m.ticker for m in matches),
                dedup_group=decision.dedup_group,
            )
            try:
                article = self.db.add_article(article)
            except Exception as exc:
                result.errors.append(f"store failed for {item.url}: {exc}")
                continue

            self.dedup.commit(decision)
            result.items_new += 1
            if not decision.is_new_group:
                result.duplicates += 1

            stored.append(
                StoredArticle(
                    article_id=article.id,
                    descriptor=_descriptor(item, reliability),
                    item=item,
                    dedup_group=decision.dedup_group,
                    matches=matches,
                )
            )

        return stored, result

    # -- stage 2: analyse --------------------------------------------------
    async def analyse(
        self, stored: list[StoredArticle], result: PipelineResult
    ) -> PipelineResult:
        stories = self._group_stories(stored)
        budget = self.config.app_config.llm.max_events_per_cycle
        analysed = 0

        for (ticker, group), articles in stories.items():
            thesis = self.config.thesis.get(ticker)
            if thesis is None:
                continue

            existing = self.db.get_event_by_group(ticker, group)
            if existing is not None:
                processed = self._reassess_existing(existing, articles, thesis)
                if processed:
                    result.events.append(processed)
                continue

            # Cheap pre-filter: a single weak keyword hit is not worth an LLM call.
            relevance = max((a.relevance_for(ticker) for a in articles), default=0)
            if relevance < self.config.app_config.llm.min_prefilter_relevance:
                log.debug(
                    "below prefilter relevance, skipping analysis",
                    extra={"ticker": ticker, "relevance": relevance, "group": group},
                )
                continue

            if analysed >= budget:
                log.info(
                    "llm budget reached for this cycle, deferring",
                    extra={"ticker": ticker, "group": group},
                )
                break

            try:
                processed = await self._analyse_story(ticker, group, articles, thesis)
            except Exception as exc:
                log.exception("analysis failed", extra={"ticker": ticker, "group": group})
                result.errors.append(f"analysis failed for {ticker}/{group}: {exc}")
                continue

            analysed += 1
            if processed:
                result.events.append(processed)

        return result

    def _group_stories(
        self, stored: list[StoredArticle]
    ) -> dict[tuple[str, str], list[StoredArticle]]:
        stories: dict[tuple[str, str], list[StoredArticle]] = {}
        for article in stored:
            for ticker in article.tickers:
                stories.setdefault((ticker, article.dedup_group), []).append(article)
        return stories

    async def _analyse_story(
        self,
        ticker: str,
        group: str,
        articles: list[StoredArticle],
        thesis: TickerThesis,
    ) -> ProcessedEvent | None:
        descriptors = self._all_descriptors(group, articles)
        lead = max(articles, key=lambda a: a.descriptor.score)

        ctx = AnalysisContext(
            thesis=thesis,
            current_score=self.db.get_score(ticker) or thesis.thesis_score_initial,
            headline=lead.item.title,
            body=self._body(articles),
            sources=descriptors,
            published_at=lead.item.published_at,
            related_events=self._related_events(ticker),
            recent_warnings=self._recent_warnings(ticker),
            language=self.config.language,
        )

        analysis = await self.analyzer.analyze(ctx)
        analysis.ticker = ticker
        await self._localise(analysis, lead.item.title)
        raw_classification = analysis.classification

        evidence, downgraded, note = self._gate(analysis, descriptors)

        decision = self.scoring.evaluate(
            analysis,
            evidence,
            best_source_score=ctx.best_source_score,
            has_primary_source=ctx.has_primary_source,
        )

        event = ThesisEvent(
            ticker=ticker,
            dedup_group=group,
            headline=lead.item.title[:500],
            event_summary=analysis.event_summary,
            event_type=analysis.event_type,
            classification=analysis.classification.value,
            raw_classification=raw_classification.value,
            severity_score=analysis.severity_score,
            confidence_score=analysis.confidence_score,
            thesis_score_change=analysis.thesis_score_change,
            applied_score_change=decision.applied_change,
            affected_assumption=analysis.affected_assumption,
            temporary_or_structural=analysis.temporary_or_structural.value,
            reasoning_summary=analysis.reasoning_summary,
            recommended_action=analysis.recommended_action.value,
            evidence_rule=evidence.rule.value,
            evidence_note=note,
            downgraded=downgraded,
            analyzer=analysis.analyzer,
            alert_state=AlertState.NONE.value,
            occurred_at=lead.item.published_at or utcnow(),
        )
        event = self.db.add_event(event, [a.article_id for a in articles])

        if decision.applied:
            self.scoring.commit(
                ticker,
                decision,
                reason=(analysis.event_summary or lead.item.title)[:400],
                source=lead.item.url,
                event_id=event.id,
            )

        self.db.mark_articles_analyzed([a.article_id for a in articles])

        processed = ProcessedEvent(
            event_id=event.id,
            ticker=ticker,
            classification=analysis.classification,
            analysis=analysis,
            evidence=evidence,
            score_decision=decision,
            sources=descriptors,
            headline=lead.item.title,
            needs_immediate_alert=self._needs_immediate_alert(analysis),
        )
        log.info(
            "event classified",
            extra={
                "ticker": ticker,
                "classification": analysis.classification.value,
                "raw_classification": raw_classification.value,
                "severity": analysis.severity_score,
                "confidence": analysis.confidence_score,
                "evidence_rule": evidence.rule.value,
                "downgraded": downgraded,
                "score_change": decision.applied_change,
                "event_id": event.id,
                "analyzer": analysis.analyzer,
            },
        )
        return processed

    async def _localise(self, analysis: AnalysisResult, headline: str) -> None:
        """Guarantee the stored prose is in the output language.

        Runs at write time rather than render time, so the daily summary and
        the Telegram commands read localised text straight out of the
        database with no further calls and no latency.
        """
        if not self.localiser.available:
            return
        if not analysis.event_summary:
            analysis.event_summary = headline
        (
            analysis.event_summary,
            analysis.affected_assumption,
            analysis.reasoning_summary,
        ) = await self.localiser.localise_all(
            analysis.event_summary,
            analysis.affected_assumption,
            analysis.reasoning_summary,
        )

    def _gate(
        self, analysis: AnalysisResult, descriptors: list[SourceDescriptor]
    ) -> tuple[EvidenceAssessment, bool, str]:
        """Apply the CRITICAL evidence rules, downgrading if they fail."""
        evidence = self.evidence.evaluate(descriptors, analysis)
        if analysis.classification is not Classification.CRITICAL:
            return evidence, False, evidence.note

        if not self.config.app_config.alerts.enforce_critical_evidence:
            return evidence, False, evidence.note + self.t("evidence.enforcement_off")

        thresholds_ok, threshold_note = self.evidence.thresholds_met(analysis)
        if evidence.satisfied and thresholds_ok:
            return evidence, False, evidence.note

        analysis.classification = Classification.WATCH
        analysis.recommended_action = _demote_action(analysis.recommended_action)
        reason = (
            evidence.note if not evidence.satisfied
            else self.t("evidence.thresholds", detail=threshold_note)
        )
        note = self.t("evidence.downgraded", reason=reason)
        log.info("critical downgraded", extra={"ticker": analysis.ticker, "reason": reason})
        return evidence, True, note

    def _reassess_existing(
        self, event: ThesisEvent, articles: list[StoredArticle], thesis: TickerThesis
    ) -> ProcessedEvent | None:
        """New corroboration for a story already on record.

        This is how rule B actually fires in practice: the first Reuters story
        is WATCH, and when Bloomberg independently reports the same thing the
        stored event is re-gated and can escalate — without a second alert for
        the same story unless it genuinely escalated.
        """
        self.db.link_articles(event.id, [a.article_id for a in articles])
        descriptors = self._all_descriptors(event.dedup_group, articles)

        if event.raw_classification != Classification.CRITICAL.value or not event.downgraded:
            return None

        analysis = AnalysisResult(
            ticker=event.ticker,
            event_summary=event.event_summary,
            classification=Classification.CRITICAL,
            severity_score=event.severity_score,
            confidence_score=event.confidence_score,
            thesis_score_change=event.thesis_score_change,
            affected_assumption=event.affected_assumption,
            reasoning_summary=event.reasoning_summary,
            event_type=event.event_type,
            analyzer=event.analyzer,
        )
        evidence, downgraded, note = self._gate(analysis, descriptors)
        if downgraded:
            return None  # still not enough

        decision = self.scoring.evaluate(
            analysis,
            evidence,
            best_source_score=max((d.score for d in descriptors), default=0),
            has_primary_source=any(d.is_primary or d.tier == 1 for d in descriptors),
        )
        with self.db.session() as session:
            row = session.get(ThesisEvent, event.id)
            if row is not None:
                row.classification = Classification.CRITICAL.value
                row.downgraded = False
                row.evidence_rule = evidence.rule.value
                row.evidence_note = note + self.t("evidence.escalated")
                row.applied_score_change = decision.applied_change

        if decision.applied:
            self.scoring.commit(
                event.ticker,
                decision,
                reason=f"Escalated on corroboration: {event.headline}"[:400],
                source=descriptors[0].url if descriptors else "",
                event_id=event.id,
            )

        log.info(
            "event escalated on new evidence",
            extra={"ticker": event.ticker, "event_id": event.id,
                   "evidence_rule": evidence.rule.value},
        )
        return ProcessedEvent(
            event_id=event.id,
            ticker=event.ticker,
            classification=Classification.CRITICAL,
            analysis=analysis,
            evidence=evidence,
            score_decision=decision,
            sources=descriptors,
            headline=event.headline,
            is_new=False,
            needs_immediate_alert=True,
        )

    # -- helpers -----------------------------------------------------------
    def _all_descriptors(
        self, group: str, articles: list[StoredArticle]
    ) -> list[SourceDescriptor]:
        """Descriptors for the whole story, including previously stored articles."""
        by_url: dict[str, SourceDescriptor] = {}
        for row in self.db.articles_in_group(group):
            by_url[row.url] = SourceDescriptor(
                name=row.source_name,
                domain=row.source_domain,
                tier=row.source_tier,
                score=row.source_score,
                url=row.url,
                is_primary=row.is_primary_source,
                filing_form=row.filing_form,
            )
        for article in articles:
            by_url[article.item.url] = article.descriptor
        return sorted(by_url.values(), key=lambda d: (d.tier, -d.score))

    def _body(self, articles: list[StoredArticle]) -> str:
        parts: list[str] = []
        for article in sorted(articles, key=lambda a: -a.descriptor.score)[:4]:
            summary = article.item.summary.strip()
            if summary:
                parts.append(f"[{article.descriptor.domain or article.item.source_name}] {summary}")
        return "\n\n".join(parts)[:6000]

    def _related_events(self, ticker: str) -> list[str]:
        since = utcnow() - timedelta(days=self.config.app_config.llm.related_events_lookback_days)
        events = self.db.recent_events(
            ticker=ticker, since=since, limit=self.config.app_config.llm.related_events_limit
        )
        return [
            f"{(to_utc(e.created_at) or utcnow()).strftime('%Y-%m-%d')} "
            f"[{e.classification}] {e.headline[:140]}"
            for e in events
        ]

    def _recent_warnings(self, ticker: str) -> list[str]:
        since = utcnow() - timedelta(days=60)
        events = self.db.recent_events(
            ticker=ticker,
            classifications=[Classification.WATCH.value, Classification.CRITICAL.value],
            since=since,
            limit=6,
        )
        return [
            f"{(to_utc(e.created_at) or utcnow()).strftime('%Y-%m-%d')} "
            f"[{e.classification}] {e.affected_assumption or e.headline[:120]}"
            for e in events
        ]

    def _needs_immediate_alert(self, analysis: AnalysisResult) -> bool:
        if analysis.classification is Classification.CRITICAL:
            return True
        if analysis.classification is Classification.POSITIVE:
            cfg = self.config.app_config.alerts
            return (
                analysis.severity_score >= cfg.positive_immediate_min_severity
                and analysis.confidence_score >= cfg.positive_immediate_min_confidence
            )
        return False


def _descriptor(item: RawItem, reliability: Reliability) -> SourceDescriptor:
    return SourceDescriptor(
        name=item.source_name or reliability.domain,
        domain=reliability.domain,
        tier=reliability.tier,
        score=reliability.score,
        url=item.url,
        is_primary=reliability.is_primary,
        filing_form=item.filing_form,
    )


def _demote_action(action: RecommendedAction) -> RecommendedAction:
    """A downgraded CRITICAL should not still say 'review position'."""
    if action is RecommendedAction.REVIEW_POSITION:
        return RecommendedAction.MONITOR
    return action
