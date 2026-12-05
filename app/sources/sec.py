"""SEC EDGAR source — the highest-reliability input in the system.

Uses the public submissions API (``data.sec.gov/submissions/CIK##########.json``)
which returns the recent filing history for a company as JSON. CIKs are
resolved from the official ticker map at startup, with the value in
``thesis.yaml`` as an override/fallback so the system still works if that file
is unreachable.

SEC asks automated clients to declare a contact in the User-Agent and to stay
under 10 requests/second. Both are honoured: set ``CONTACT_EMAIL`` in ``.env``
and the client throttles per host.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from app.models import RawItem, utcnow
from app.sources.base import FetchError, HttpClient, Source

log = logging.getLogger(__name__)

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession}/{document}"
FILING_FOLDER_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession}/"

# Short, human descriptions so a filing headline is readable without opening it.
FORM_DESCRIPTIONS: dict[str, str] = {
    "8-K": "Current report (material event)",
    "6-K": "Foreign issuer current report",
    "10-Q": "Quarterly report",
    "10-K": "Annual report",
    "20-F": "Foreign issuer annual report",
    "S-1": "Registration statement",
    "S-3": "Shelf registration statement",
    "424B5": "Prospectus supplement (offering)",
    "SC 13D": "Activist / beneficial ownership",
    "DEF 14A": "Proxy statement",
    "4": "Insider transaction",
}


class CikResolver:
    """Ticker -> zero-padded CIK, cached for the process lifetime."""

    def __init__(self, http: HttpClient, ticker_map_url: str) -> None:
        self.http = http
        self.ticker_map_url = ticker_map_url
        self._map: dict[str, str] = {}
        self._loaded = False

    async def load(self) -> None:
        if self._loaded:
            return
        try:
            payload = await self.http.get_json(self.ticker_map_url)
        except FetchError as exc:
            log.warning("SEC ticker map unavailable, using configured CIKs: %s", exc)
            self._loaded = True
            return

        rows = payload.values() if isinstance(payload, dict) else payload
        for row in rows:
            try:
                self._map[str(row["ticker"]).upper()] = str(row["cik_str"]).zfill(10)
            except (KeyError, TypeError):
                continue
        self._loaded = True
        log.info("SEC ticker map loaded", extra={"entries": len(self._map)})

    def resolve(self, ticker: str, configured: str | None = None) -> str | None:
        return self._map.get(ticker.upper()) or configured


class SecSource(Source):
    """Poll recent filings for every monitored ticker."""

    provider = "sec"

    def __init__(
        self,
        http: HttpClient,
        resolver: CikResolver,
        tickers: dict[str, str | None],
        forms: list[str],
        material_forms: list[str],
        lookback_count: int = 20,
        max_age_days: int = 5,
        name: str = "SEC EDGAR",
    ) -> None:
        super().__init__(name=name, category="sec")
        self.http = http
        self.resolver = resolver
        self.tickers = {t.upper(): cik for t, cik in tickers.items()}
        self.forms = {f.upper() for f in forms} if forms else set()
        self.material_forms = {f.upper() for f in material_forms}
        self.lookback_count = lookback_count
        self.max_age_days = max_age_days

    async def fetch(self) -> list[RawItem]:
        await self.resolver.load()
        cutoff = utcnow() - timedelta(days=self.max_age_days)
        items: list[RawItem] = []
        failures: list[str] = []

        for ticker, configured_cik in self.tickers.items():
            cik = self.resolver.resolve(ticker, configured_cik)
            if not cik:
                log.warning("no CIK for %s, skipping SEC scan", ticker)
                continue
            try:
                items.extend(await self._fetch_ticker(ticker, cik, cutoff))
            except FetchError as exc:
                # One company being unavailable must not blank the whole scan.
                failures.append(f"{ticker}: {exc}")
                log.warning("SEC fetch failed", extra={"ticker": ticker, "error": str(exc)})

        if failures and not items:
            raise FetchError("; ".join(failures[:5]))
        return items

    async def _fetch_ticker(self, ticker: str, cik: str, cutoff: datetime) -> list[RawItem]:
        payload = await self.http.get_json(SUBMISSIONS_URL.format(cik=cik))
        recent = (payload.get("filings") or {}).get("recent") or {}
        company = payload.get("name") or ticker

        forms: list[str] = recent.get("form") or []
        accessions: list[str] = recent.get("accessionNumber") or []
        dates: list[str] = recent.get("filingDate") or []
        documents: list[str] = recent.get("primaryDocument") or []
        descriptions: list[str] = recent.get("primaryDocDescription") or []
        acceptance: list[str] = recent.get("acceptanceDateTime") or []
        report_dates: list[str] = recent.get("reportDate") or []

        cik_int = str(int(cik))
        items: list[RawItem] = []

        for idx in range(min(self.lookback_count, len(forms))):
            form = (forms[idx] or "").upper()
            if self.forms and form not in self.forms:
                continue

            filed_at = _parse_filing_time(
                _at(acceptance, idx), _at(dates, idx)
            )
            if filed_at and filed_at < cutoff:
                continue

            accession = (_at(accessions, idx) or "").replace("-", "")
            document = _at(documents, idx) or ""
            url = (
                FILING_INDEX_URL.format(cik_int=cik_int, accession=accession, document=document)
                if accession and document
                else FILING_FOLDER_URL.format(cik_int=cik_int, accession=accession)
            )

            description = _at(descriptions, idx) or FORM_DESCRIPTIONS.get(form, "SEC filing")
            report_date = _at(report_dates, idx)
            title = f"{company} filed {form} — {description}"
            summary_parts = [f"SEC EDGAR filing {form} by {company} ({ticker})."]
            if _at(dates, idx):
                summary_parts.append(f"Filing date: {_at(dates, idx)}.")
            if report_date:
                summary_parts.append(f"Period: {report_date}.")
            summary_parts.append(
                "Primary-source document. Treat contents as authoritative evidence."
            )

            items.append(
                RawItem(
                    url=url,
                    title=title,
                    summary=" ".join(summary_parts),
                    provider=self.provider,
                    source_name=f"SEC EDGAR ({ticker})",
                    source_domain_hint="sec.gov",
                    published_at=filed_at,
                    is_primary_source=True,
                    filing_form=form,
                    hint_tickers=[ticker],
                    restrict_tickers=[ticker],
                )
            )

        return items

    def is_material_form(self, form: str | None) -> bool:
        return bool(form) and form.upper() in self.material_forms


def _at(values: list[str], index: int) -> str | None:
    return values[index] if index < len(values) else None


def _parse_filing_time(acceptance: str | None, filing_date: str | None) -> datetime | None:
    if acceptance:
        try:
            return datetime.fromisoformat(acceptance.replace("Z", "+00:00")).astimezone(
                timezone.utc
            )
        except ValueError:
            pass
    if filing_date:
        try:
            return datetime.fromisoformat(filing_date).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def build_sec_source(
    http: HttpClient,
    sec_config: Any,
    ticker_ciks: dict[str, str | None],
) -> SecSource:
    """Factory used by the scheduler."""
    http.set_host_delay("data.sec.gov", sec_config.request_delay_seconds)
    http.set_host_delay("www.sec.gov", sec_config.request_delay_seconds)
    resolver = CikResolver(http, sec_config.ticker_map_url)
    return SecSource(
        http=http,
        resolver=resolver,
        tickers=ticker_ciks,
        forms=sec_config.forms,
        material_forms=sec_config.material_forms,
        lookback_count=sec_config.lookback_count,
    )
