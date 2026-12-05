"""Source reliability classification.

Every article carries a tier (1-4) and a numeric score (0-100). The tier drives
what the article is *allowed* to do:

  Tier 1  primary/official      can trigger CRITICAL on its own (rule A)
  Tier 2  top financial media   two independents can trigger CRITICAL (rule B)
  Tier 3  reputable but noisy   contributes evidence, cannot trigger alone
  Tier 4  social/forums         discovery only — never escalates, ever

The mapping is configuration, not code: see ``sources.domains`` in config.yaml.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import SourcesSection
from app.dedup import domain_of


@dataclass(frozen=True)
class Reliability:
    domain: str
    tier: int
    score: int
    is_primary: bool

    @property
    def can_escalate_alone(self) -> bool:
        return self.tier == 1

    @property
    def is_tier4(self) -> bool:
        return self.tier == 4


class ReliabilityClassifier:
    """Resolves a URL (plus optional hints) to a tier and a score."""

    def __init__(self, config: SourcesSection) -> None:
        self.config = config
        self._domains = config.domains

    def tier_for_domain(self, domain: str) -> int | None:
        """Longest-suffix match, so ``ir.crowdstrike.com`` beats ``crowdstrike.com``."""
        if not domain:
            return None
        domain = domain.lower().lstrip(".")
        if domain in self._domains:
            return self._domains[domain]

        best_tier: int | None = None
        best_len = -1
        for known, tier in self._domains.items():
            if domain.endswith("." + known) and len(known) > best_len:
                best_tier, best_len = tier, len(known)
        return best_tier

    def classify(
        self,
        url: str,
        domain_hint: str | None = None,
        declared_primary: bool = False,
    ) -> Reliability:
        """Score one article.

        ``domain_hint`` wins when present because aggregator links (Google News)
        hide the real publisher behind a redirect host that would otherwise be
        scored as unknown.
        """
        actual_domain = domain_of(url)
        hint = (domain_hint or "").lower().lstrip(".")

        domain = hint or actual_domain
        tier = self.tier_for_domain(domain)
        if tier is None and hint:
            # Hint was not in the table; fall back to the link's own host.
            domain = actual_domain
            tier = self.tier_for_domain(domain)

        if tier is None:
            tier = self.config.unknown_tier
            score = self.config.unknown_tier_score
        else:
            score = self.config.tier_scores.get(tier, self.config.unknown_tier_score)

        # A source that declares itself primary (SEC, IR scrape) is Tier 1 only
        # if its domain does not already say otherwise.
        if declared_primary and tier > 1:
            tier = 1
            score = self.config.tier_scores.get(1, 98)

        return Reliability(
            domain=domain or actual_domain,
            tier=tier,
            score=score,
            is_primary=tier == 1,
        )

    def score_for_tier(self, tier: int) -> int:
        return self.config.tier_scores.get(tier, self.config.unknown_tier_score)
