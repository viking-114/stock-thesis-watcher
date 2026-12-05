"""Ticker attribution.

Wrong attribution is expensive in both directions: a missed match means a
blind spot, a false match means noise and possibly a bogus score change.
"""

from __future__ import annotations

from app.config import Config
from app.thesis_engine import TickerMatcher

from tests.conftest import make_item


def tickers(matcher: TickerMatcher, title: str, summary: str = "", **kwargs) -> set[str]:
    return {m.ticker for m in matcher.match(make_item("https://reuters.com/x", title, summary, **kwargs))}


def test_strong_keyword_matches(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    assert "NVDA" in tickers(matcher, "NVIDIA reports record data center revenue")
    assert "LLY" in tickers(matcher, "Eli Lilly wins approval for new indication")
    assert "RKLB" in tickers(matcher, "Rocket Lab completes Neutron stage test")


def test_company_name_matches(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    assert "CRWD" in tickers(matcher, "CrowdStrike Holdings, Inc. announces quarterly results")


def test_ampersand_variants_match(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    assert "PG" in tickers(matcher, "Procter & Gamble lifts organic sales guidance")
    assert "PG" in tickers(matcher, "Procter and Gamble lifts organic sales guidance")


def test_exclude_terms_block_false_positives(config: Config) -> None:
    """The classic traps: Marvel/Marvell and Constellation Brands/Energy."""
    matcher = TickerMatcher(config.thesis.tickers)
    assert "MRVL" not in tickers(
        matcher, "Marvel Studios announces new film slate", "Marvel Comics characters return"
    )
    assert "CEG" not in tickers(
        matcher, "Constellation Brands reports beer depletion growth"
    )


def test_exclude_is_overridden_by_strong_match(config: Config) -> None:
    """An article about both should still be attributed."""
    matcher = TickerMatcher(config.thesis.tickers)
    assert "MRVL" in tickers(
        matcher,
        "Marvell Technology supplies silicon photonics as Marvel Studios streams in 4K",
    )


def test_single_weak_keyword_in_body_does_not_match(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    result = tickers(matcher, "A look at consumer brands", "Shoppers still reach for Tide.")
    assert "PG" not in result


def test_two_weak_keywords_match(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    result = tickers(
        matcher,
        "Household staples update",
        "Tide and Pampers volumes improved in the quarter.",
    )
    assert "PG" in result


def test_short_symbol_requires_exchange_context(config: Config) -> None:
    """'PM' must not match ordinary prose like '3 PM'."""
    matcher = TickerMatcher(config.thesis.tickers)
    assert "PM" not in tickers(matcher, "Market closes lower at 4 PM in New York")
    assert "PM" in tickers(matcher, "Shares of (NYSE: PM) closed higher on volume")


def test_ticker_symbol_matches(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    assert "AVGO" in tickers(matcher, "$AVGO extends its custom accelerator roadmap")


def test_source_hint_attributes_directly(config: Config) -> None:
    """SEC and IR sources know their ticker without keyword matching."""
    matcher = TickerMatcher(config.thesis.tickers)
    item = make_item(
        "https://www.sec.gov/Archives/edgar/data/1045810/x.htm",
        "Company filed 8-K — Current report",
        hint_tickers=["NVDA"],
        restrict_tickers=["NVDA"],
    )
    matches = matcher.match(item)
    assert [m.ticker for m in matches] == ["NVDA"]
    assert matches[0].via == "hint"


def test_restrict_tickers_limits_candidates(config: Config) -> None:
    """A ticker-scoped feed cannot attribute to another ticker."""
    matcher = TickerMatcher(config.thesis.tickers)
    item = make_item(
        "https://spacenews.com/x",
        "NVIDIA and Rocket Lab discuss on-orbit compute",
        restrict_tickers=["RKLB"],
    )
    assert {m.ticker for m in matcher.match(item)} == {"RKLB"}


def test_multiple_tickers_in_one_article(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    result = tickers(
        matcher,
        "NVIDIA and Broadcom split hyperscaler AI budgets",
        "Arista Networks also benefits from Ethernet back-end demand.",
    )
    assert {"NVDA", "AVGO", "ANET"} <= result


def test_relevance_is_higher_for_headline_matches(config: Config) -> None:
    matcher = TickerMatcher(config.thesis.tickers)
    headline = matcher.match(make_item("https://reuters.com/a", "NVIDIA cuts outlook"))[0]
    body_only = matcher.match(
        make_item("https://reuters.com/b", "Chip sector update", "NVIDIA was mentioned.")
    )[0]
    assert headline.relevance > body_only.relevance
