"""Generic RSS/Atom source.

``feedparser`` is synchronous and CPU-bound on large feeds, so the bytes are
fetched with the shared async client and parsed in a worker thread.

Aggregators (Google News in particular) hide the real publisher behind a
redirect URL. Because source reliability is central to this system, the real
publisher is recovered from the feed's ``source`` element or from the
``... - Publisher`` title suffix and passed along as a domain hint.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

import feedparser

from app.models import RawItem
from app.sources.base import FetchError, HttpClient, Source

log = logging.getLogger(__name__)

# Publisher name -> canonical domain, for aggregator links that hide the source.
PUBLISHER_DOMAINS: dict[str, str] = {
    "reuters": "reuters.com",
    "bloomberg": "bloomberg.com",
    "financial times": "ft.com",
    "the wall street journal": "wsj.com",
    "wall street journal": "wsj.com",
    "wsj": "wsj.com",
    "cnbc": "cnbc.com",
    "marketwatch": "marketwatch.com",
    "barron's": "barrons.com",
    "barrons": "barrons.com",
    "the economist": "economist.com",
    "associated press": "apnews.com",
    "ap news": "apnews.com",
    "the new york times": "nytimes.com",
    "the information": "theinformation.com",
    "semianalysis": "semianalysis.com",
    "seeking alpha": "seekingalpha.com",
    "the motley fool": "fool.com",
    "benzinga": "benzinga.com",
    "investing.com": "investing.com",
    "yahoo finance": "finance.yahoo.com",
    "business wire": "businesswire.com",
    "globenewswire": "globenewswire.com",
    "pr newswire": "prnewswire.com",
    "spacenews": "spacenews.com",
    "utility dive": "utilitydive.com",
    "mining.com": "mining.com",
    "stat": "statnews.com",
    "endpoints news": "endpts.com",
    "fiercepharma": "fiercepharma.com",
    "bleepingcomputer": "bleepingcomputer.com",
    "the register": "theregister.com",
    "tom's hardware": "tomshardware.com",
    "ars technica": "arstechnica.com",
    "digitimes": "digitimes.com",
    "reddit": "reddit.com",
}

_TITLE_PUBLISHER = re.compile(r"\s+[-–—]\s+([^-–—]{2,40})$")
_HTML_TAG = re.compile(r"<[^>]+>")
_AGGREGATOR_HOSTS = ("news.google.com", "feedproxy.google.com", "flipboard.com")


def strip_html(text: str) -> str:
    return " ".join(_HTML_TAG.sub(" ", text or "").split())


def parse_entry_datetime(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key) if isinstance(entry, dict) else getattr(entry, key, None)
        if parsed:
            try:
                return datetime(*parsed[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
    return None


def resolve_publisher(entry: Any, link: str, title: str) -> tuple[str | None, str]:
    """Return ``(domain_hint, cleaned_title)`` for aggregator-wrapped entries."""
    is_aggregator = any(host in link for host in _AGGREGATOR_HOSTS)
    if not is_aggregator:
        return None, title

    name: str | None = None
    source = entry.get("source") if isinstance(entry, dict) else getattr(entry, "source", None)
    if source:
        href = source.get("href") if isinstance(source, dict) else getattr(source, "href", None)
        if href:
            host = href.split("//")[-1].split("/")[0].lower()
            return (host[4:] if host.startswith("www.") else host), title
        name = source.get("title") if isinstance(source, dict) else getattr(source, "title", None)

    cleaned = title
    if not name:
        match = _TITLE_PUBLISHER.search(title)
        if match:
            name = match.group(1)
            cleaned = title[: match.start()].strip()
    else:
        match = _TITLE_PUBLISHER.search(title)
        if match and match.group(1).strip().lower() == name.strip().lower():
            cleaned = title[: match.start()].strip()

    if not name:
        return None, title
    return PUBLISHER_DOMAINS.get(name.strip().lower()), cleaned


class RssSource(Source):
    """Poll one RSS or Atom feed."""

    provider = "rss"

    def __init__(
        self,
        name: str,
        url: str,
        http: HttpClient,
        category: str = "news",
        restrict_tickers: list[str] | None = None,
        hint_tickers: list[str] | None = None,
        is_primary_source: bool = False,
        max_items: int = 60,
    ) -> None:
        super().__init__(name=name, category=category)
        self.url = url
        self.http = http
        self.restrict_tickers = [t.upper() for t in (restrict_tickers or [])]
        self.hint_tickers = [t.upper() for t in (hint_tickers or [])]
        self.is_primary_source = is_primary_source
        self.max_items = max_items

    async def fetch(self) -> list[RawItem]:
        payload = await self.http.get_bytes(self.url)
        parsed = await asyncio.to_thread(feedparser.parse, payload)

        if getattr(parsed, "bozo", 0) and not parsed.entries:
            raise FetchError(f"unparseable feed: {getattr(parsed, 'bozo_exception', 'unknown')}")

        items: list[RawItem] = []
        for entry in parsed.entries[: self.max_items]:
            link = (entry.get("link") or "").strip()
            title = strip_html(entry.get("title") or "")
            if not link or not title:
                continue

            domain_hint, title = resolve_publisher(entry, link, title)
            summary = strip_html(
                entry.get("summary")
                or (entry.get("content", [{}])[0].get("value") if entry.get("content") else "")
                or ""
            )

            items.append(
                RawItem(
                    url=link,
                    title=title,
                    summary=summary[:2000],
                    provider=self.provider,
                    source_name=self.name,
                    source_domain_hint=domain_hint,
                    published_at=parse_entry_datetime(entry),
                    is_primary_source=self.is_primary_source,
                    hint_tickers=self.hint_tickers,
                    restrict_tickers=self.restrict_tickers,
                )
            )

        log.debug("rss fetched", extra={"source": self.name, "items": len(items)})
        return items
