"""Shared fixtures.

Tests run against the real ``config/`` files — a broken thesis.yaml should fail
the suite, not just production. Only the database path is redirected to a temp
directory, and no test performs network I/O.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Config, load_config  # noqa: E402
from app.database import Database  # noqa: E402
from app.llm.analyzer import HeuristicAnalyzer  # noqa: E402
from app.llm.prompts import SourceDescriptor  # noqa: E402
from app.models import RawItem  # noqa: E402
from app.scoring import ScoringEngine  # noqa: E402
from app.thesis_engine import ThesisEngine  # noqa: E402


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """Real configuration, temp database, no credentials."""
    for var in (
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "OPENAI_API_KEY",
        "NEWS_API_KEY", "LLM_BASE_URL", "CONTACT_EMAIL", "LOG_LEVEL",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("APP_TIMEZONE", "UTC")
    return load_config(config_dir=ROOT / "config", root=ROOT)


@pytest.fixture
def db(config: Config) -> Database:
    database = Database(config.database_path)
    database.init_schema()
    yield database
    database.dispose()


@pytest.fixture
def scoring(db: Database, config: Config) -> ScoringEngine:
    engine = ScoringEngine(db, config.app_config.scoring, config.thesis, "UTC")
    engine.bootstrap()
    return engine


@pytest.fixture
def engine(config: Config, db: Database, scoring: ScoringEngine) -> ThesisEngine:
    return ThesisEngine(config, db, HeuristicAnalyzer(), scoring)


@pytest.fixture
def now() -> datetime:
    return datetime.now(timezone.utc)


def make_item(
    url: str,
    title: str,
    summary: str = "",
    source_name: str = "Test Source",
    published_at: datetime | None = None,
    is_primary_source: bool = False,
    filing_form: str | None = None,
    hint_tickers: list[str] | None = None,
    restrict_tickers: list[str] | None = None,
    domain_hint: str | None = None,
) -> RawItem:
    return RawItem(
        url=url,
        title=title,
        summary=summary,
        provider="test",
        source_name=source_name,
        source_domain_hint=domain_hint,
        published_at=published_at or datetime.now(timezone.utc),
        is_primary_source=is_primary_source,
        filing_form=filing_form,
        hint_tickers=hint_tickers or [],
        restrict_tickers=restrict_tickers or [],
    )


def descriptor(
    domain: str, tier: int, score: int, name: str = "", is_primary: bool = False,
    filing_form: str | None = None,
) -> SourceDescriptor:
    return SourceDescriptor(
        name=name or domain,
        domain=domain,
        tier=tier,
        score=score,
        url=f"https://{domain}/story",
        is_primary=is_primary,
        filing_form=filing_form,
    )
