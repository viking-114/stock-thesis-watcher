"""Source parsing and failure isolation. No network access."""

from __future__ import annotations

import feedparser
import pytest

from app.sources.base import FetchError, Source, SourceResult, collect_all
from app.sources.ir import parse_loose_date
from app.sources.rss import parse_entry_datetime, resolve_publisher, strip_html
from app.sources.sec import FORM_DESCRIPTIONS, _parse_filing_time

GOOGLE_NEWS_FEED = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<item>
  <title>NVIDIA cuts data center outlook - Reuters</title>
  <link>https://news.google.com/rss/articles/CBMiXYZ</link>
  <pubDate>Tue, 05 Aug 2026 12:00:00 GMT</pubDate>
  <source url="https://www.reuters.com">Reuters</source>
</item>
</channel></rss>"""

PLAIN_FEED = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<item>
  <title>Marvell announces 1.6T design win</title>
  <link>https://www.reuters.com/tech/marvell-1-6t</link>
  <description>&lt;p&gt;Marvell &lt;b&gt;announced&lt;/b&gt; a win.&lt;/p&gt;</description>
  <pubDate>Tue, 05 Aug 2026 12:00:00 GMT</pubDate>
</item>
</channel></rss>"""


class FailingSource(Source):
    provider = "test"

    async def fetch(self):
        raise FetchError("upstream is down")


class ExplodingSource(Source):
    provider = "test"

    async def fetch(self):
        raise ValueError("unexpected shape")


class WorkingSource(Source):
    provider = "test"

    async def fetch(self):
        return []


# --- failure isolation -----------------------------------------------------


async def test_fetch_error_becomes_a_failed_result() -> None:
    result = await FailingSource("Bad Feed").collect()
    assert isinstance(result, SourceResult)
    assert result.ok is False
    assert "upstream is down" in (result.error or "")


async def test_unexpected_exception_is_contained() -> None:
    result = await ExplodingSource("Broken Feed").collect()
    assert result.ok is False
    assert "ValueError" in (result.error or "")


async def test_one_bad_source_does_not_stop_the_others() -> None:
    results = await collect_all(
        [FailingSource("bad"), WorkingSource("good"), ExplodingSource("worse")]
    )
    assert len(results) == 3
    assert sum(1 for r in results if r.ok) == 1


# --- RSS parsing -----------------------------------------------------------


def test_google_news_publisher_is_resolved() -> None:
    parsed = feedparser.parse(GOOGLE_NEWS_FEED)
    entry = parsed.entries[0]
    domain, title = resolve_publisher(entry, entry.link, entry.title)
    assert domain == "reuters.com"


def test_publisher_suffix_removed_when_source_element_missing() -> None:
    entry = {"title": "NVIDIA cuts outlook - Reuters"}
    domain, title = resolve_publisher(
        entry, "https://news.google.com/rss/articles/X", entry["title"]
    )
    assert domain == "reuters.com"
    assert title == "NVIDIA cuts outlook"


def test_direct_links_are_left_alone() -> None:
    domain, title = resolve_publisher({}, "https://www.reuters.com/x", "A headline - Reuters")
    assert domain is None
    assert title == "A headline - Reuters"


def test_entry_dates_are_utc() -> None:
    entry = feedparser.parse(PLAIN_FEED).entries[0]
    published = parse_entry_datetime(entry)
    assert published is not None and published.tzinfo is not None
    assert published.year == 2026


def test_missing_dates_return_none() -> None:
    assert parse_entry_datetime({}) is None


def test_html_is_stripped_from_summaries() -> None:
    entry = feedparser.parse(PLAIN_FEED).entries[0]
    assert strip_html(entry.summary) == "Marvell announced a win."


# --- SEC -------------------------------------------------------------------


def test_filing_time_prefers_acceptance_datetime() -> None:
    parsed = _parse_filing_time("2026-08-05T16:31:12.000Z", "2026-08-05")
    assert parsed is not None and parsed.hour == 16


def test_filing_time_falls_back_to_filing_date() -> None:
    parsed = _parse_filing_time(None, "2026-08-05")
    assert parsed is not None and parsed.day == 5


def test_filing_time_handles_garbage() -> None:
    assert _parse_filing_time("nonsense", None) is None


def test_material_forms_have_descriptions() -> None:
    for form in ("8-K", "10-Q", "10-K"):
        assert form in FORM_DESCRIPTIONS


# --- IR --------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Posted 2026-08-05 in Press Releases", (2026, 8, 5)),
        ("August 5, 2026 - Company announces", (2026, 8, 5)),
        ("8/5/2026 press release", (2026, 8, 5)),
    ],
)
def test_loose_date_parsing(text: str, expected: tuple[int, int, int]) -> None:
    parsed = parse_loose_date(text)
    assert parsed is not None
    assert (parsed.year, parsed.month, parsed.day) == expected


def test_loose_date_returns_none_without_a_date() -> None:
    assert parse_loose_date("no date here at all") is None
