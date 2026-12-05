"""Pluggable data sources.

Adding a provider means subclassing :class:`app.sources.base.Source`,
implementing ``fetch()`` and registering it in
:meth:`app.scheduler.Watcher.build_sources`. Nothing else in the pipeline needs
to change — everything downstream consumes :class:`app.models.RawItem`.
"""

from app.sources.base import FetchError, HttpClient, RateLimitError, Source, SourceResult, collect_all
from app.sources.ir import IrPageSource
from app.sources.news_api import NewsApiSource
from app.sources.rss import RssSource
from app.sources.sec import CikResolver, SecSource, build_sec_source

__all__ = [
    "FetchError",
    "HttpClient",
    "RateLimitError",
    "Source",
    "SourceResult",
    "collect_all",
    "IrPageSource",
    "NewsApiSource",
    "RssSource",
    "CikResolver",
    "SecSource",
    "build_sec_source",
]
