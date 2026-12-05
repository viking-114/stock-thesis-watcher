"""Source reliability tiering."""

from __future__ import annotations

from app.config import Config
from app.reliability import ReliabilityClassifier


def test_tier1_official_sources(config: Config) -> None:
    rc = ReliabilityClassifier(config.app_config.sources)
    for url in (
        "https://www.sec.gov/Archives/edgar/data/1045810/x.htm",
        "https://www.fda.gov/news-events/press-announcements/x",
        "https://investor.nvidia.com/news/press-release/x",
    ):
        assert rc.classify(url).tier == 1


def test_tier2_financial_media(config: Config) -> None:
    rc = ReliabilityClassifier(config.app_config.sources)
    assert rc.classify("https://www.reuters.com/business/x").tier == 2
    assert rc.classify("https://www.bloomberg.com/news/x").tier == 2
    assert rc.classify("https://www.ft.com/content/x").tier == 2


def test_tier4_social(config: Config) -> None:
    rc = ReliabilityClassifier(config.app_config.sources)
    result = rc.classify("https://www.reddit.com/r/stocks/comments/x")
    assert result.tier == 4
    assert result.is_tier4
    assert not result.can_escalate_alone


def test_unknown_domain_gets_default_tier(config: Config) -> None:
    rc = ReliabilityClassifier(config.app_config.sources)
    result = rc.classify("https://some-random-blog.example/post")
    assert result.tier == config.app_config.sources.unknown_tier
    assert result.score == config.app_config.sources.unknown_tier_score


def test_subdomain_inherits_parent_tier(config: Config) -> None:
    rc = ReliabilityClassifier(config.app_config.sources)
    assert rc.classify("https://www.reuters.com/x").tier == 2
    assert rc.classify("https://uk.reuters.com/x").tier == 2


def test_longest_suffix_wins(config: Config) -> None:
    """ir.crowdstrike.com is Tier 1 even though crowdstrike.com is unlisted."""
    rc = ReliabilityClassifier(config.app_config.sources)
    assert rc.classify("https://ir.crowdstrike.com/news-releases/x").tier == 1


def test_domain_hint_overrides_aggregator_link(config: Config) -> None:
    """Google News links must be scored as the real publisher."""
    rc = ReliabilityClassifier(config.app_config.sources)
    aggregated = rc.classify("https://news.google.com/rss/articles/CBM123")
    resolved = rc.classify("https://news.google.com/rss/articles/CBM123", domain_hint="reuters.com")
    assert aggregated.tier != 2
    assert resolved.tier == 2
    assert resolved.domain == "reuters.com"


def test_unknown_hint_falls_back_to_link_domain(config: Config) -> None:
    rc = ReliabilityClassifier(config.app_config.sources)
    result = rc.classify("https://www.reuters.com/x", domain_hint="unknown-outlet.example")
    assert result.tier == 2


def test_declared_primary_promotes_to_tier1(config: Config) -> None:
    """An IR scraper on an unlisted domain is still a primary source."""
    rc = ReliabilityClassifier(config.app_config.sources)
    result = rc.classify("https://ir.example-company.com/press", declared_primary=True)
    assert result.tier == 1
    assert result.is_primary


def test_tier_scores_are_monotonic(config: Config) -> None:
    scores = config.app_config.sources.tier_scores
    assert scores[1] > scores[2] > scores[3] > scores[4]


def test_tier4_escalation_is_disabled_in_config(config: Config) -> None:
    assert config.app_config.sources.tier4_can_escalate is False
