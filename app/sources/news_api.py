"""Optional NewsAPI.org provider.

Entirely optional: without ``NEWS_API_KEY`` the provider is simply not
constructed and the system runs on RSS, SEC and IR sources alone. Queries are
built from each ticker's own keyword vocabulary, so adding a stock to
``thesis.yaml`` automatically extends coverage here too.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from app.models import RawItem, utcnow
from app.sources.base import FetchError, HttpClient, Source

log = logging.getLogger(__name__)


class NewsApiSource(Source):
    """One instance per ticker keeps failure isolation and health per name."""

    provider = "news_api"

    def __init__(
        self,
        ticker: str,
        query_terms: list[str],
        api_key: str,
        http: HttpClient,
        base_url: str = "https://newsapi.org/v2/everything",
        page_size: int = 40,
        lookback_hours: int = 24,
        language: str = "en",
    ) -> None:
        super().__init__(name=f"NewsAPI ({ticker})", category="news")
        self.ticker = ticker.upper()
        self.query_terms = query_terms
        self.api_key = api_key
        self.http = http
        self.base_url = base_url
        self.page_size = page_size
        self.lookback_hours = lookback_hours
        self.language = language

    def _query(self) -> str:
        terms = [f'"{t}"' if " " in t else t for t in self.query_terms[:6]]
        return " OR ".join(terms) if terms else self.ticker

    async def fetch(self) -> list[RawItem]:
        since = (utcnow() - timedelta(hours=self.lookback_hours)).strftime("%Y-%m-%dT%H:%M:%S")
        params = {
            "q": self._query(),
            "from": since,
            "language": self.language,
            "sortBy": "publishedAt",
            "pageSize": str(self.page_size),
        }
        payload = await self.http.get_json(
            self.base_url, params=params, headers={"X-Api-Key": self.api_key}
        )

        if not isinstance(payload, dict):
            raise FetchError("unexpected NewsAPI payload shape")
        if payload.get("status") != "ok":
            # Message may embed the key on some error paths; log the code only.
            raise FetchError(f"NewsAPI error: {payload.get('code', 'unknown')}")

        items: list[RawItem] = []
        for article in payload.get("articles") or []:
            url = (article.get("url") or "").strip()
            title = (article.get("title") or "").strip()
            if not url or not title:
                continue
            source_name = ((article.get("source") or {}).get("name") or "NewsAPI").strip()
            items.append(
                RawItem(
                    url=url,
                    title=title,
                    summary=(article.get("description") or article.get("content") or "")[:2000],
                    provider=self.provider,
                    source_name=source_name,
                    published_at=_parse_iso(article.get("publishedAt")),
                    hint_tickers=[self.ticker],
                    restrict_tickers=[self.ticker],
                )
            )

        log.debug("newsapi fetched", extra={"ticker": self.ticker, "items": len(items)})
        return items


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None
