"""The localisation backstop.

The backstop exists so that text this system did not author in the output
language — a wire headline, or heuristic output after an LLM failure — still
reaches the user in their language. It must be conservative about *what* it
translates and completely safe when translation fails.
"""

from __future__ import annotations

import pytest

from app.config import Config
from app.database import Database
from app.localiser import Localiser, needs_translation


class FakeTranslator:
    """Stands in for the LLM. Records calls so caching can be asserted."""

    def __init__(self, reply: str | None = None, fail: bool = False) -> None:
        self.reply = reply
        self.fail = fail
        self.calls: list[str] = []

    async def translate(self, text: str, language_name: str) -> str:
        self.calls.append(text)
        if self.fail:
            raise RuntimeError("upstream is down")
        return self.reply if self.reply is not None else f"【译】{text}"


# --- what qualifies --------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Microsoft slows data center leasing amid capacity review", True),
        ("英伟达提示数据中心增长放缓", False),
        ("NVIDIA 宣布 Rubin CPX 加速器", False),   # already partly localised
        ("NVIDIA GB200 NVL72", False),             # names and part numbers only
        ("Q3 2026", False),
        ("", False),
        ("https://www.reuters.com/technology/some-long-english-slug-here", False),
    ],
)
def test_needs_translation(text: str, expected: bool) -> None:
    assert needs_translation(text, "zh-CN") is expected


def test_english_output_never_triggers_translation() -> None:
    assert needs_translation("Microsoft slows data center leasing plans", "en") is False


# --- behaviour -------------------------------------------------------------


@pytest.mark.asyncio
async def test_translates_and_caches(db: Database) -> None:
    fake = FakeTranslator()
    loc = Localiser(db, fake, "zh-CN")
    text = "Microsoft slows data center leasing amid a capacity review"

    first = await loc.localise(text)
    second = await loc.localise(text)

    assert first == second == f"【译】{text}"
    assert len(fake.calls) == 1, "the same string must only cost one call, ever"
    assert loc.stats() == {"cache_hits": 1, "translated": 1, "failures": 0}


@pytest.mark.asyncio
async def test_cache_survives_a_new_localiser(db: Database) -> None:
    """The cache lives in the database, so a restart does not re-pay for it."""
    text = "Microsoft slows data center leasing amid a capacity review"
    await Localiser(db, FakeTranslator(), "zh-CN").localise(text)

    fake = FakeTranslator()
    assert await Localiser(db, fake, "zh-CN").localise(text) == f"【译】{text}"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_failure_returns_the_original(db: Database) -> None:
    """A translation problem must never cost the user the alert."""
    fake = FakeTranslator(fail=True)
    loc = Localiser(db, fake, "zh-CN")
    text = "Microsoft slows data center leasing amid a capacity review"

    assert await loc.localise(text) == text
    assert loc.stats()["failures"] == 1


@pytest.mark.asyncio
async def test_untranslated_reply_is_rejected(db: Database) -> None:
    """A model that echoes the English back has not translated anything."""
    fake = FakeTranslator(reply="Microsoft slows data center leasing")
    loc = Localiser(db, fake, "zh-CN")
    text = "Microsoft slows data center leasing amid a capacity review"

    assert await loc.localise(text) == text
    assert loc.stats()["failures"] == 1
    assert loc.cached(text) is None, "a rejected translation must not be cached"


@pytest.mark.asyncio
async def test_absurdly_long_reply_is_rejected(db: Database) -> None:
    fake = FakeTranslator(reply="译" * 500)
    loc = Localiser(db, fake, "zh-CN")
    text = "Microsoft slows data center leasing amid a capacity review"
    assert await loc.localise(text) == text


@pytest.mark.asyncio
async def test_already_chinese_text_is_left_alone(db: Database) -> None:
    fake = FakeTranslator()
    loc = Localiser(db, fake, "zh-CN")
    text = "英伟达提示数据中心增长放缓。"
    assert await loc.localise(text) == text
    assert fake.calls == []


@pytest.mark.asyncio
async def test_english_configuration_disables_the_backstop(db: Database) -> None:
    fake = FakeTranslator()
    loc = Localiser(db, fake, "en")
    assert loc.available is False
    assert await loc.localise("Microsoft slows data center leasing plans") == (
        "Microsoft slows data center leasing plans"
    )
    assert fake.calls == []


@pytest.mark.asyncio
async def test_backstop_is_inert_without_a_translating_analyzer(db: Database) -> None:
    """The offline analyzer cannot translate; the backstop must not crash."""
    loc = Localiser(db, object(), "zh-CN")
    assert loc.available is False
    assert await loc.localise("Microsoft slows data center leasing plans") == (
        "Microsoft slows data center leasing plans"
    )


# --- pipeline integration --------------------------------------------------


@pytest.mark.asyncio
async def test_heuristic_output_is_localised_before_storage(
    config: Config, db: Database, scoring
) -> None:
    """This is the leak the backstop exists to close."""
    from app.models import AnalysisResult, Classification
    from app.thesis_engine import ThesisEngine

    from tests.conftest import make_item

    class HeuristicLikeAnalyzer(FakeTranslator):
        name = "heuristic"

        async def analyze(self, ctx):  # type: ignore[no-untyped-def]
            return AnalysisResult(
                ticker="NVDA",
                classification=Classification.WATCH,
                severity_score=60,
                confidence_score=70,
                event_summary="NVIDIA customers slow data center leasing amid a capacity review",
                affected_assumption="Hyperscaler AI capital expenditure continues to grow",
                reasoning_summary="Pattern matched against a monitored warning signal",
                analyzer="heuristic",
            )

    analyzer = HeuristicLikeAnalyzer()
    engine = ThesisEngine(config, db, analyzer, scoring)
    stored, result = engine.ingest(
        [make_item("https://www.reuters.com/a",
                   "NVIDIA customers slow data center leasing amid a broad capacity review",
                   domain_hint="reuters.com")]
    )
    await engine.analyse(stored, result)

    event = db.recent_events(ticker="NVDA")[0]
    assert event.event_summary.startswith("【译】")
    assert event.affected_assumption.startswith("【译】")
    assert event.reasoning_summary.startswith("【译】")
