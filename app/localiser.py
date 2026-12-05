"""Localisation backstop.

Most output is localised deterministically through :mod:`app.i18n`. Two things
cannot be: a wire headline, and text produced by the offline heuristic analyzer
after an LLM failure. Both are unpredictable free text in the source language.

This module hands exactly those strings to the same model that does the
analysis, and caches every result in the database so a given string costs one
call, once, ever.

Three rules keep the backstop safe:

* It only ever runs on text that :func:`needs_translation` says is genuinely in
  the wrong script. Names, tickers and numbers alone never trigger it.
* It never touches scores, classifications, links or the disclaimer. Those are
  rendered from structured data, not from prose.
* Any failure returns the original text. A translation problem must never cost
  you the alert.
"""

from __future__ import annotations

import hashlib
import logging
import re

from app.database import Database
from app.i18n import DEFAULT_LANGUAGE, LANGUAGE_NAMES

log = logging.getLogger(__name__)

CACHE_PREFIX = "i18n"

_CJK = re.compile(r"[一-鿿぀-ヿ가-힯]")
_LATIN_WORD = re.compile(r"[A-Za-z]{3,}")
_URL = re.compile(r"https?://\S+")


def needs_translation(text: str, language: str, min_latin_words: int = 4) -> bool:
    """True when ``text`` is prose in the wrong script.

    Deliberately conservative. "NVIDIA GB200 NVL72" is three Latin words and no
    CJK, but translating it would be wrong — those are names. Requiring several
    Latin words means only actual sentences qualify.
    """
    if not text or language == DEFAULT_LANGUAGE:
        return False
    if not language.startswith(("zh", "ja", "ko")):
        return False
    stripped = _URL.sub("", text)
    if _CJK.search(stripped):
        return False  # already localised, at least partly
    return len(_LATIN_WORD.findall(stripped)) >= min_latin_words


class Localiser:
    """Translate-and-cache for text the system did not author in the output language."""

    def __init__(self, db: Database, analyzer: object, language: str) -> None:
        self.db = db
        self.analyzer = analyzer
        self.language = language
        self.language_name = LANGUAGE_NAMES.get(language, language)
        self.hits = 0
        self.misses = 0
        self.failures = 0

    @property
    def available(self) -> bool:
        return hasattr(self.analyzer, "translate") and self.language != DEFAULT_LANGUAGE

    def _key(self, text: str) -> str:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:32]
        return f"{CACHE_PREFIX}:{self.language}:{digest}"

    def cached(self, text: str) -> str | None:
        return self.db.get_state(self._key(text))

    async def localise(self, text: str) -> str:
        """Return ``text`` in the output language, or unchanged on any problem."""
        if not text or not self.available or not needs_translation(text, self.language):
            return text

        hit = self.cached(text)
        if hit:
            self.hits += 1
            return hit

        try:
            translated = await self.analyzer.translate(text, self.language_name)  # type: ignore[attr-defined]
        except Exception as exc:
            self.failures += 1
            log.warning(
                "localisation failed, keeping the original text",
                extra={"error": f"{type(exc).__name__}: {exc}", "text": text[:80]},
            )
            return text

        # A translation that came back in the wrong script, empty, or wildly the
        # wrong length is a failed translation, not a better one.
        if not translated or not _CJK.search(translated) or len(translated) > len(text) * 3:
            self.failures += 1
            log.warning("localisation returned unusable output", extra={"text": text[:80]})
            return text

        self.misses += 1
        self.db.set_state(self._key(text), translated)
        log.debug("localised", extra={"original": text[:60], "translated": translated[:60]})
        return translated

    async def localise_all(self, *texts: str) -> list[str]:
        return [await self.localise(t) for t in texts]

    def stats(self) -> dict[str, int]:
        return {"cache_hits": self.hits, "translated": self.misses, "failures": self.failures}
