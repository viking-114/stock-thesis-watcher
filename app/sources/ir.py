"""Company investor-relations page source.

IR pages are Tier 1: press releases, guidance updates and earnings releases
appear here before the wires pick them up. There is no standard markup, so this
is a deliberately conservative scraper — it extracts candidate press-release
links and lets deduplication absorb the repetition rather than trying to parse
each site's layout.

A layout change degrades this source to "returns nothing", never to a crash.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.models import RawItem
from app.sources.base import FetchError, HttpClient, Source

log = logging.getLogger(__name__)

# Href fragments that indicate a press release rather than site furniture.
_RELEASE_HINTS = (
    "press-release", "press_release", "news-release", "news_release", "/news/",
    "/press/", "/releases/", "article", "/news-details", "newsroom", "/story/",
)
_SKIP_HINTS = (
    "javascript:", "mailto:", "#", "/rss", ".pdf?", "/search", "/subscribe",
    "/email-alerts", "/contact", "/privacy", "/terms", "/cookie",
)

_DATE_PATTERNS = [
    re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"),
    re.compile(
        r"\b(January|February|March|April|May|June|July|August|September|October|"
        r"November|December)\s+(\d{1,2}),?\s+(\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"),
]
_MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        [
            "January", "February", "March", "April", "May", "June", "July",
            "August", "September", "October", "November", "December",
        ],
        start=1,
    )
}


class IrPageSource(Source):
    """Scrape one company's investor-relations press-release listing."""

    provider = "ir"

    def __init__(
        self,
        name: str,
        url: str,
        ticker: str,
        http: HttpClient,
        max_items: int = 25,
        min_title_length: int = 25,
    ) -> None:
        super().__init__(name=name, category="ir")
        self.url = url
        self.ticker = ticker.upper()
        self.http = http
        self.max_items = max_items
        self.min_title_length = min_title_length

    async def fetch(self) -> list[RawItem]:
        html = await self.http.get_text(self.url)
        if not html or len(html) < 200:
            raise FetchError(f"empty IR page: {self.url}")

        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception as exc:  # malformed markup
            raise FetchError(f"unparseable IR page {self.url}: {exc}") from exc

        base_domain = urlparse(self.url).netloc.lower()
        seen: set[str] = set()
        items: list[RawItem] = []

        for anchor in soup.find_all("a", href=True):
            if len(items) >= self.max_items:
                break

            href = anchor["href"].strip()
            if not href or any(skip in href.lower() for skip in _SKIP_HINTS):
                continue

            title = " ".join(anchor.get_text(" ", strip=True).split())
            if len(title) < self.min_title_length:
                continue

            absolute = urljoin(self.url, href)
            if urlparse(absolute).scheme not in ("http", "https"):
                continue
            if not any(hint in absolute.lower() for hint in _RELEASE_HINTS):
                continue
            if absolute in seen:
                continue
            seen.add(absolute)

            items.append(
                RawItem(
                    url=absolute,
                    title=title,
                    summary=f"Investor relations release from {self.name}.",
                    provider=self.provider,
                    source_name=self.name,
                    source_domain_hint=base_domain,
                    published_at=_nearby_date(anchor),
                    is_primary_source=True,
                    hint_tickers=[self.ticker],
                    restrict_tickers=[self.ticker],
                )
            )

        log.debug("ir page scraped", extra={"source": self.name, "items": len(items)})
        return items


def _nearby_date(anchor) -> datetime | None:  # type: ignore[no-untyped-def]
    """Look for a date in the link's own text or its immediate ancestors."""
    node = anchor
    for _ in range(3):
        if node is None:
            break
        text = node.get_text(" ", strip=True)[:400]
        parsed = parse_loose_date(text)
        if parsed:
            return parsed
        node = node.parent
    return None


def parse_loose_date(text: str) -> datetime | None:
    """Best-effort date extraction from free text. Returns UTC midnight."""
    for pattern in _DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        try:
            groups = match.groups()
            if pattern is _DATE_PATTERNS[0]:
                year, month, day = int(groups[0]), int(groups[1]), int(groups[2])
            elif pattern is _DATE_PATTERNS[1]:
                month = _MONTHS[groups[0].lower()]
                day, year = int(groups[1]), int(groups[2])
            else:
                month, day, year = int(groups[0]), int(groups[1]), int(groups[2])
            return datetime(year, month, day, tzinfo=timezone.utc)
        except (ValueError, KeyError):
            continue
    return None
