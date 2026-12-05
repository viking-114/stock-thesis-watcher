"""Source abstraction and the shared async HTTP client.

Every provider implements :class:`Source.fetch` and returns provider-neutral
:class:`~app.models.RawItem` objects. :meth:`Source.collect` is the method the
scheduler calls: it never raises. A source that times out, returns HTML instead
of XML, or gets rate-limited is recorded as a failure and the cycle carries on
with whatever the other sources returned.
"""

from __future__ import annotations

import abc
import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx

from app.models import RawItem

log = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """Raised inside a source when an upstream fetch cannot be completed."""


class RateLimitError(FetchError):
    """Upstream asked us to slow down (HTTP 429 / 503)."""


@dataclass
class SourceResult:
    """Outcome of one source poll."""

    source_name: str
    provider: str
    items: list[RawItem] = field(default_factory=list)
    ok: bool = True
    error: str | None = None
    duration_seconds: float = 0.0


class HttpClient:
    """Shared httpx client with retry, backoff and per-host politeness delays.

    Retries are implemented here rather than with a decorator because the delay
    has to be per-host: SEC in particular wants a steady trickle rather than a
    burst, and a 429 from one host should not slow the others down.
    """

    def __init__(
        self,
        user_agent: str,
        timeout_seconds: int = 25,
        connect_timeout_seconds: int = 10,
        max_retries: int = 3,
        backoff_base_seconds: float = 2.0,
        backoff_max_seconds: float = 30.0,
        verify_ssl: bool = True,
        max_concurrency: int = 6,
    ) -> None:
        self.max_retries = max_retries
        self.backoff_base = backoff_base_seconds
        self.backoff_max = backoff_max_seconds
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._host_delays: dict[str, float] = {}
        self._host_last_call: dict[str, float] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds),
            follow_redirects=True,
            verify=verify_ssl,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/rss+xml, application/atom+xml, application/xml, "
                          "application/json, text/html;q=0.9, */*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    def set_host_delay(self, host: str, seconds: float) -> None:
        """Enforce a minimum gap between requests to one host."""
        self._host_delays[host.lower()] = seconds

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _throttle(self, host: str) -> None:
        delay = self._host_delays.get(host)
        if not delay:
            return
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            last = self._host_last_call.get(host, 0.0)
            wait = delay - (time.monotonic() - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_last_call[host] = time.monotonic()

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        """GET with bounded exponential backoff. Raises :class:`FetchError`."""
        return await self.request("GET", url, **kwargs)

    async def request(
        self, method: str, url: str, allow_client_errors: bool = False, **kwargs: Any
    ) -> httpx.Response:
        """HTTP request with bounded exponential backoff and per-host throttling.

        ``allow_client_errors`` returns 4xx responses instead of raising, so a
        caller that can *act* on the error body (the LLM client adapting to a
        rejected parameter) can read it.
        """
        host = httpx.URL(url).host or ""
        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                await self._throttle(host)
                async with self._semaphore:
                    response = await self._client.request(method, url, **kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                log.warning(
                    "http transport error",
                    extra={"url": url, "attempt": attempt, "error": str(exc)},
                )
            else:
                if response.status_code in (429, 503):
                    retry_after = _retry_after_seconds(response)
                    last_error = RateLimitError(f"{response.status_code} from {host}")
                    log.warning(
                        "rate limited",
                        extra={"url": url, "attempt": attempt, "retry_after": retry_after},
                    )
                    if attempt < self.max_retries:
                        await asyncio.sleep(retry_after or self._backoff(attempt))
                    continue
                if 500 <= response.status_code < 600:
                    last_error = FetchError(f"HTTP {response.status_code} from {host}")
                    log.warning(
                        "http server error",
                        extra={"url": url, "attempt": attempt,
                               "status": response.status_code},
                    )
                elif response.status_code >= 400:
                    # Client errors are not worth retrying.
                    if allow_client_errors:
                        return response
                    raise FetchError(f"HTTP {response.status_code} from {url}")
                else:
                    return response

            if attempt < self.max_retries:
                await asyncio.sleep(self._backoff(attempt))

        raise FetchError(f"giving up on {url}: {last_error}")

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        response = await self.get(url, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise FetchError(f"malformed JSON from {url}: {exc}") from exc

    async def post_json(self, url: str, **kwargs: Any) -> Any:
        """POST and decode JSON. Used by the LLM client."""
        response = await self.request("POST", url, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise FetchError(f"malformed JSON from {url}: {exc}") from exc

    async def get_text(self, url: str, **kwargs: Any) -> str:
        response = await self.get(url, **kwargs)
        return response.text

    async def get_bytes(self, url: str, **kwargs: Any) -> bytes:
        response = await self.get(url, **kwargs)
        return response.content

    def _backoff(self, attempt: int) -> float:
        delay = min(self.backoff_base ** attempt, self.backoff_max)
        return delay * (0.7 + random.random() * 0.6)  # jitter


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return min(float(raw), 60.0)
    except ValueError:
        return None


class Source(abc.ABC):
    """One pollable provider.

    ``category`` decides which scheduled job polls it:
    ``sec`` | ``ir`` | ``news`` | ``industry``.
    """

    provider: str = "base"

    def __init__(self, name: str, category: str = "news") -> None:
        self.name = name
        self.category = category

    @abc.abstractmethod
    async def fetch(self) -> list[RawItem]:
        """Return the current items. May raise; :meth:`collect` handles it."""

    async def collect(self) -> SourceResult:
        """Never-raising wrapper used by the scheduler."""
        started = time.monotonic()
        try:
            items = await self.fetch()
        except FetchError as exc:
            return SourceResult(
                source_name=self.name, provider=self.provider, ok=False, error=str(exc),
                duration_seconds=time.monotonic() - started,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # malformed feed, unexpected shape, anything
            log.exception("source raised", extra={"source": self.name})
            return SourceResult(
                source_name=self.name, provider=self.provider, ok=False,
                error=f"{type(exc).__name__}: {exc}",
                duration_seconds=time.monotonic() - started,
            )
        return SourceResult(
            source_name=self.name,
            provider=self.provider,
            items=list(items),
            ok=True,
            duration_seconds=time.monotonic() - started,
        )


async def collect_all(sources: Iterable[Source]) -> list[SourceResult]:
    """Poll sources concurrently. One failure never affects the others."""
    tasks = [asyncio.create_task(src.collect()) for src in sources]
    if not tasks:
        return []
    return list(await asyncio.gather(*tasks))
