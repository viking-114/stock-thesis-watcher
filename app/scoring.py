"""Thesis score maintenance.

The score is a slow-moving judgement about whether the original thesis still
holds — not a sentiment gauge. Three guards keep it that way:

1. **Evidence gate.** A score only moves on a classification that is allowed to
   move it, backed by a source of sufficient reliability and confidence.
2. **Per-event cap.** No single headline can swing the score more than
   ``scoring.max_change_per_event``. WATCH is capped much tighter still.
3. **Daily cap.** Cumulative movement per calendar day is bounded, so a story
   echoing across ten outlets cannot compound into a collapse.

Price movement is never an input.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from app.config import ScoringSection, ThesisConfig
from app.database import Database
from app.models import AnalysisResult, Classification, EvidenceAssessment

log = logging.getLogger(__name__)


@dataclass
class ScoreDecision:
    applied: bool
    old_score: int
    new_score: int
    requested_change: int
    applied_change: int
    reason: str


class ScoringEngine:
    def __init__(
        self,
        db: Database,
        config: ScoringSection,
        thesis: ThesisConfig,
        timezone_name: str = "UTC",
    ) -> None:
        self.db = db
        self.config = config
        self.thesis = thesis
        self.timezone_name = timezone_name

    # -- lifecycle ---------------------------------------------------------
    def bootstrap(self) -> None:
        """Create score rows for every configured ticker (idempotent)."""
        for entry in self.thesis.tickers:
            self.db.ensure_score(entry.ticker, entry.thesis_score_initial)

    def band(self, score: int) -> str:
        return self.thesis.band_for(score)

    # -- decisions ---------------------------------------------------------
    def evaluate(
        self,
        analysis: AnalysisResult,
        evidence: EvidenceAssessment,
        best_source_score: int,
        has_primary_source: bool,
    ) -> ScoreDecision:
        """Decide how far, if at all, the score may move for this event."""
        current = self.db.get_score(analysis.ticker)
        if current is None:
            entry = self.thesis.get(analysis.ticker)
            current = entry.thesis_score_initial if entry else 75
            self.db.ensure_score(analysis.ticker, current)

        requested = int(analysis.thesis_score_change)

        blocked = self._blocking_reason(
            analysis, requested, best_source_score, has_primary_source
        )
        if blocked:
            return ScoreDecision(False, current, current, requested, 0, blocked)

        capped = self._cap_per_event(analysis, requested)
        capped = self._cap_daily(analysis.ticker, capped)

        if capped == 0:
            return ScoreDecision(
                False, current, current, requested, 0, "change capped to zero"
            )

        new_score = max(
            self.config.min_score, min(self.config.max_score, current + capped)
        )
        if new_score == current:
            return ScoreDecision(False, current, current, requested, 0, "already at bound")

        return ScoreDecision(
            applied=True,
            old_score=current,
            new_score=new_score,
            requested_change=requested,
            applied_change=new_score - current,
            reason="evidence-backed thesis change",
        )

    def _blocking_reason(
        self,
        analysis: AnalysisResult,
        requested: int,
        best_source_score: int,
        has_primary_source: bool,
    ) -> str | None:
        if requested == 0:
            return "no change proposed"
        if analysis.classification.value not in self.config.score_changing_classifications:
            return f"{analysis.classification.value} may not move the score"
        if analysis.confidence_score < self.config.min_confidence_for_change:
            return (
                f"confidence {analysis.confidence_score} below "
                f"{self.config.min_confidence_for_change}"
            )
        if not has_primary_source and best_source_score < self.config.min_source_score_for_change:
            return (
                f"source score {best_source_score} below "
                f"{self.config.min_source_score_for_change}"
            )
        return None

    def _cap_per_event(self, analysis: AnalysisResult, requested: int) -> int:
        limit = self.config.max_change_per_event
        if analysis.classification is Classification.WATCH:
            limit = min(limit, self.config.watch_max_abs_change)
        return max(-limit, min(limit, requested))

    def _cap_daily(self, ticker: str, change: int) -> int:
        """Bound the cumulative move for the local calendar day."""
        start = self._local_day_start()
        so_far = self.db.score_change_today(ticker, start)

        if change < 0:
            remaining = -self.config.max_daily_decrease - min(so_far, 0)
            if remaining >= 0:
                return 0
            return max(change, remaining)

        remaining = self.config.max_daily_increase - max(so_far, 0)
        if remaining <= 0:
            return 0
        return min(change, remaining)

    def _local_day_start(self) -> datetime:
        try:
            tz = ZoneInfo(self.timezone_name)
        except Exception:  # pragma: no cover - bad tz falls back to UTC
            tz = timezone.utc
        local_midnight = datetime.combine(datetime.now(tz).date(), time.min, tzinfo=tz)
        return local_midnight.astimezone(timezone.utc)

    # -- persistence -------------------------------------------------------
    def commit(
        self, ticker: str, decision: ScoreDecision, reason: str, source: str,
        event_id: int | None = None,
    ) -> tuple[int, int]:
        old, new = self.db.apply_score_change(
            ticker=ticker,
            new_score=decision.new_score,
            reason=reason,
            source=source,
            event_id=event_id,
        )
        log.info(
            "thesis score updated",
            extra={
                "ticker": ticker,
                "old_score": old,
                "new_score": new,
                "change": new - old,
                "reason": reason[:200],
                "event_id": event_id,
            },
        )
        return old, new
