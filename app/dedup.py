"""Deduplication.

The same story arrives from Reuters, CNBC, Yahoo and a Google News redirect
within minutes. Alerting on each one would be exactly the "generic news bot"
behaviour this system exists to avoid, so every incoming item is placed in a
*dedup group*. The group — not the article — is what gets analysed and alerted
on, and extra articles joining an existing group become corroborating evidence
instead of a second alert.

Three layers, cheapest first:

1. URL identity   — normalised URL hash (drops tracking parameters).
2. Title identity — hash of the normalised, publisher-stripped title.
3. Title similarity — Jaccard overlap against recent titles.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.database import Database
from app.models import RawItem, utcnow

log = logging.getLogger(__name__)

_TRACKING_PREFIXES = ("utm_", "ref_", "at_", "cmp", "icid", "ito")
_TRACKING_PARAMS = {
    "ref", "source", "src", "cmpid", "smid", "fbclid", "gclid", "mc_cid", "mc_eid",
    "guccounter", "guce_referrer", "guce_referrer_sig", "taid", "yptr", "ncid",
    "__source", "partner", "sh",
}

# Publisher furniture that appears in RSS titles.
_PUBLISHER_SUFFIX = re.compile(
    r"\s*[-|–—]\s*(reuters|bloomberg|cnbc|financial times|ft|the wall street journal|wsj|"
    r"marketwatch|yahoo finance|barron'?s|the register|seeking alpha|benzinga|investing\.com|"
    r"business wire|globenewswire|pr newswire|spacenews|utility dive|mining\.com)\s*$",
    re.IGNORECASE,
)

_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "for", "with", "at",
    "by", "from", "as", "is", "are", "was", "were", "be", "been", "it", "its", "that",
    "this", "these", "those", "will", "says", "say", "said", "after", "over", "amid",
    "into", "than", "then", "new", "more", "most", "up", "down", "out", "about",
}

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9.\-']*")


def normalize_url(url: str) -> str:
    """Strip tracking parameters, fragments and trailing slashes."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return url.strip().lower()
    if not parsed.scheme:
        return url.strip().lower()

    query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
        and not any(k.lower().startswith(p) for p in _TRACKING_PREFIXES)
    ]
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme.lower(), netloc, path, "", urlencode(sorted(query)), ""))


def domain_of(url: str) -> str:
    try:
        netloc = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return netloc.split(":")[0]


def normalize_title(title: str) -> str:
    """Lowercase, de-accent, drop the publisher suffix and squeeze whitespace."""
    text = unicodedata.normalize("NFKD", title or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("’", "'").replace("‘", "'")
    text = _PUBLISHER_SUFFIX.sub("", text.strip())
    text = re.sub(r"[^\w\s'.-]", " ", text.lower())
    return " ".join(text.split())


def title_tokens(title: str) -> set[str]:
    return {
        w for w in _WORD_RE.findall(normalize_title(title))
        if w not in _STOPWORDS and len(w) > 1
    }


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def url_hash(url: str) -> str:
    return sha1(normalize_url(url))


def content_hash(title: str) -> str:
    """Fingerprint of the story itself, independent of the publisher."""
    return sha1(normalize_title(title))


@dataclass
class DedupDecision:
    dedup_group: str
    is_exact_duplicate: bool = False   # same URL already stored, skip entirely
    is_new_group: bool = True          # first article of a story
    matched_via: str = "new"           # url | title | similarity | new
    hashes: list[tuple[str, str]] = field(default_factory=list)


class Deduplicator:
    """Assigns incoming items to dedup groups against the stored history."""

    def __init__(
        self,
        db: Database,
        lookback_hours: int = 96,
        similarity_threshold: float = 0.80,
        min_token_overlap: int = 4,
    ) -> None:
        self.db = db
        self.lookback_hours = lookback_hours
        self.similarity_threshold = similarity_threshold
        self.min_token_overlap = min_token_overlap
        # In-cycle cache so two items fetched in the same batch collapse even
        # before either has been written.
        self._batch: list[tuple[set[str], str]] = []

    def reset_batch(self) -> None:
        self._batch.clear()

    def assess(self, item: RawItem) -> DedupDecision:
        uhash = url_hash(item.url)
        chash = content_hash(item.title)

        if self.db.article_exists(uhash):
            group = self.db.find_dedup_group([(uhash, "url")]) or chash
            return DedupDecision(
                dedup_group=group,
                is_exact_duplicate=True,
                is_new_group=False,
                matched_via="url",
                hashes=[(uhash, "url"), (chash, "title")],
            )

        hashes = [(uhash, "url"), (chash, "title")]
        existing = self.db.find_dedup_group([(chash, "title")])
        if existing:
            return DedupDecision(
                dedup_group=existing, is_new_group=False, matched_via="title", hashes=hashes
            )

        tokens = title_tokens(item.title)
        match = self._similar_group(tokens)
        if match:
            return DedupDecision(
                dedup_group=match, is_new_group=False, matched_via="similarity", hashes=hashes
            )

        self._batch.append((tokens, chash))
        return DedupDecision(dedup_group=chash, is_new_group=True, matched_via="new", hashes=hashes)

    def _similar_group(self, tokens: set[str]) -> str | None:
        if len(tokens) < self.min_token_overlap:
            return None

        for other_tokens, group in self._batch:
            if self._is_match(tokens, other_tokens):
                return group

        since = utcnow() - timedelta(hours=self.lookback_hours)
        for article in self.db.recent_articles(since):
            if not article.dedup_group:
                continue
            other = title_tokens(article.title)
            if self._is_match(tokens, other):
                log.debug(
                    "fuzzy dedup match",
                    extra={"group": article.dedup_group, "title": article.title[:80]},
                )
                return article.dedup_group
        return None

    def _is_match(self, left: set[str], right: set[str]) -> bool:
        if len(right) < self.min_token_overlap:
            return False
        if len(left & right) < self.min_token_overlap:
            return False
        return jaccard(left, right) >= self.similarity_threshold

    def commit(self, decision: DedupDecision) -> None:
        """Persist the fingerprints once the article has been stored."""
        self.db.register_hashes(decision.hashes, decision.dedup_group)
