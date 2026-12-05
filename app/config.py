"""Configuration loading and validation.

Two YAML files plus the environment make up the whole configuration surface:

    config/config.yaml   runtime behaviour (schedules, thresholds, sources)
    config/thesis.yaml   the investment theses themselves
    .env                 secrets and machine-specific paths

Nothing ticker-specific lives in code. Adding a stock means adding a block to
``thesis.yaml``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

# --------------------------------------------------------------------------- #
# Environment (secrets and machine-specific values)
# --------------------------------------------------------------------------- #


class EnvSettings(BaseModel):
    """Values that must never appear in a committed YAML file."""

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    openai_api_key: str | None = None
    llm_base_url: str | None = None
    news_api_key: str | None = None
    contact_email: str | None = None
    app_timezone: str | None = None
    app_language: str | None = None
    log_level: str | None = None
    database_path: str | None = None

    @classmethod
    def from_environ(cls) -> "EnvSettings":
        def get(name: str) -> str | None:
            value = os.environ.get(name, "").strip()
            return value or None

        return cls(
            telegram_bot_token=get("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=get("TELEGRAM_CHAT_ID"),
            openai_api_key=get("OPENAI_API_KEY"),
            llm_base_url=get("LLM_BASE_URL"),
            news_api_key=get("NEWS_API_KEY"),
            contact_email=get("CONTACT_EMAIL"),
            app_timezone=get("APP_TIMEZONE"),
            app_language=get("APP_LANGUAGE"),
            log_level=get("LOG_LEVEL"),
            database_path=get("DATABASE_PATH"),
        )

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def llm_configured(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def news_api_configured(self) -> bool:
        return bool(self.news_api_key)


# --------------------------------------------------------------------------- #
# config.yaml
# --------------------------------------------------------------------------- #


class AppSection(BaseModel):
    name: str = "thesis-watcher"
    timezone: str = "Asia/Shanghai"
    # Output language for every Telegram message AND for the free text the
    # analyzer writes. See app/i18n.py for the supported values.
    language: str = "en"
    log_level: str = "INFO"
    log_dir: str = "logs"
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 7
    user_agent: str = "thesis-watcher/1.0"


class DatabaseSection(BaseModel):
    path: str = "data/thesis_watcher.db"
    retention_days: int = 400
    prune_hour: int = 4


class SchedulingSection(BaseModel):
    sec_interval_minutes: int = 5
    ir_interval_minutes: int = 5
    news_interval_minutes: int = 10
    industry_interval_minutes: int = 15
    health_check_interval_minutes: int = 5
    daily_summary_time: str = "08:00"
    jitter_seconds: int = 30
    max_concurrent_fetches: int = 6

    @field_validator("daily_summary_time")
    @classmethod
    def _valid_time(cls, v: str) -> str:
        hour, _, minute = v.partition(":")
        if not (hour.isdigit() and minute.isdigit()):
            raise ValueError("daily_summary_time must look like HH:MM")
        if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
            raise ValueError("daily_summary_time out of range")
        return v

    @property
    def daily_summary_hour(self) -> int:
        return int(self.daily_summary_time.split(":")[0])

    @property
    def daily_summary_minute(self) -> int:
        return int(self.daily_summary_time.split(":")[1])


class SourcesSection(BaseModel):
    tier_scores: dict[int, int] = Field(default_factory=lambda: {1: 98, 2: 85, 3: 65, 4: 30})
    unknown_tier: int = 3
    unknown_tier_score: int = 55
    tier4_can_escalate: bool = False
    domains: dict[str, int] = Field(default_factory=dict)

    @field_validator("tier_scores", mode="before")
    @classmethod
    def _int_keys(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return {int(k): int(val) for k, val in v.items()}
        return v

    @field_validator("domains", mode="before")
    @classmethod
    def _lower_domains(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return {str(k).lower().lstrip("."): int(val) for k, val in v.items()}
        return v


class FeedConfig(BaseModel):
    name: str
    url: str
    category: Literal["news", "industry", "regulator"] = "news"
    enabled: bool = True
    tickers: list[str] = Field(default_factory=list)

    @field_validator("tickers")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [t.strip().upper() for t in v]


class SecSection(BaseModel):
    enabled: bool = True
    base_url: str = "https://www.sec.gov"
    ticker_map_url: str = "https://www.sec.gov/files/company_tickers.json"
    request_delay_seconds: float = 0.4
    lookback_count: int = 20
    forms: list[str] = Field(default_factory=list)
    material_forms: list[str] = Field(default_factory=list)


class NewsApiSection(BaseModel):
    enabled: bool = True
    base_url: str = "https://newsapi.org/v2/everything"
    page_size: int = 40
    lookback_hours: int = 24
    language: str = "en"


class DedupSection(BaseModel):
    lookback_hours: int = 96
    title_similarity_threshold: float = 0.80
    min_token_overlap: int = 4


class AlertsSection(BaseModel):
    enforce_critical_evidence: bool = True
    critical_min_confidence: int = 70
    critical_min_severity: int = 65
    independent_tier2_sources_required: int = 2
    rule_c_min_source_score: int = 88
    rule_c_min_severity: int = 80
    material_event_types: list[str] = Field(default_factory=list)
    positive_immediate_min_severity: int = 80
    positive_immediate_min_confidence: int = 80
    per_ticker_cooldown_minutes: int = 45
    max_alerts_per_hour: int = 10
    max_sources_in_alert: int = 4


class ScoringSection(BaseModel):
    min_score: int = 0
    max_score: int = 100
    max_change_per_event: int = 12
    max_daily_decrease: int = 20
    max_daily_increase: int = 12
    min_source_score_for_change: int = 70
    min_confidence_for_change: int = 60
    score_changing_classifications: list[str] = Field(
        default_factory=lambda: ["CRITICAL", "POSITIVE", "WATCH"]
    )
    watch_max_abs_change: int = 4
    bands: dict[str, int] = Field(
        default_factory=lambda: {"strong": 80, "normal": 70, "watch": 55, "review": 40}
    )


class LlmSection(BaseModel):
    enabled: bool = True
    provider: str = "openai"
    model: str = "gpt-4o-mini"
    base_url: str = "https://api.openai.com/v1"
    temperature: float = 0.1
    max_output_tokens: int = 900
    timeout_seconds: int = 60
    max_retries: int = 3
    max_events_per_cycle: int = 30
    min_prefilter_relevance: int = 25
    related_events_lookback_days: int = 14
    related_events_limit: int = 6


class TelegramSection(BaseModel):
    enabled: bool = True
    commands_enabled: bool = True
    # Append the command cheat-sheet to the daily summary.
    help_footer_in_summary: bool = True
    parse_mode: str = "HTML"
    send_retries: int = 4
    allowed_chat_ids: list[str] = Field(default_factory=list)

    @field_validator("allowed_chat_ids", mode="before")
    @classmethod
    def _stringify(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [str(x) for x in v]
        return v


class HealthSection(BaseModel):
    stale_scan_threshold_minutes: int = 45
    stale_sec_threshold_minutes: int = 60
    alert_cooldown_minutes: int = 180
    recovery_notice: bool = True
    source_failure_threshold: int = 5
    source_backoff_minutes: int = 30


class HttpSection(BaseModel):
    timeout_seconds: int = 25
    connect_timeout_seconds: int = 10
    max_retries: int = 3
    backoff_base_seconds: float = 2.0
    backoff_max_seconds: float = 30.0
    verify_ssl: bool = True


class AppConfig(BaseModel):
    """Parsed ``config/config.yaml``."""

    app: AppSection = Field(default_factory=AppSection)
    database: DatabaseSection = Field(default_factory=DatabaseSection)
    scheduling: SchedulingSection = Field(default_factory=SchedulingSection)
    sources: SourcesSection = Field(default_factory=SourcesSection)
    feeds: list[FeedConfig] = Field(default_factory=list)
    sec: SecSection = Field(default_factory=SecSection)
    news_api: NewsApiSection = Field(default_factory=NewsApiSection)
    dedup: DedupSection = Field(default_factory=DedupSection)
    alerts: AlertsSection = Field(default_factory=AlertsSection)
    scoring: ScoringSection = Field(default_factory=ScoringSection)
    llm: LlmSection = Field(default_factory=LlmSection)
    telegram: TelegramSection = Field(default_factory=TelegramSection)
    health: HealthSection = Field(default_factory=HealthSection)
    http: HttpSection = Field(default_factory=HttpSection)


# --------------------------------------------------------------------------- #
# thesis.yaml
# --------------------------------------------------------------------------- #


class ThesisSource(BaseModel):
    """A Tier-1 source attached to one ticker.

    ``attribution`` decides how items from it are assigned:
      direct   — everything from this feed belongs to the ticker (company IR).
      keyword  — the feed covers a whole sector (FDA, NRC, NASA), so items are
                 only attributed if the ticker's own keywords match.
    """

    name: str
    type: Literal["sec", "ir", "rss"] = "rss"
    url: str | None = None
    attribution: Literal["direct", "keyword"] = "direct"

    @model_validator(mode="after")
    def _url_required_for_non_sec(self) -> "ThesisSource":
        if self.type != "sec" and not self.url:
            raise ValueError(f"source '{self.name}' of type '{self.type}' needs a url")
        return self


class Keywords(BaseModel):
    """Entity-resolution vocabulary for one ticker.

    ``strong`` terms attribute an article on their own. ``weak`` terms need a
    second signal. ``exclude`` terms veto the match outright (they exist to
    keep "Marvel Studios" out of MRVL and "Constellation Brands" out of CEG).
    """

    strong: list[str] = Field(default_factory=list)
    weak: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)


class TickerThesis(BaseModel):
    ticker: str
    company_name: str
    cik: str | None = None
    portfolio_role: str = ""
    investment_thesis: str = ""
    key_growth_drivers: list[str] = Field(default_factory=list)
    critical_assumptions: list[str] = Field(default_factory=list)
    positive_signals: list[str] = Field(default_factory=list)
    warning_signals: list[str] = Field(default_factory=list)
    thesis_breaking_conditions: list[str] = Field(default_factory=list)
    primary_sources: list[ThesisSource] = Field(default_factory=list)
    trusted_industry_sources: list[str] = Field(default_factory=list)
    keywords: Keywords = Field(default_factory=Keywords)
    thesis_score_initial: int = 75
    next_earnings_date: str | None = None

    @field_validator("ticker")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("cik")
    @classmethod
    def _pad_cik(cls, v: str | None) -> str | None:
        if v is None:
            return None
        digits = "".join(ch for ch in str(v) if ch.isdigit())
        return digits.zfill(10) if digits else None

    @field_validator("thesis_score_initial")
    @classmethod
    def _in_range(cls, v: int) -> int:
        if not 0 <= v <= 100:
            raise ValueError("thesis_score_initial must be between 0 and 100")
        return v


class ScoreBand(BaseModel):
    min: int
    max: int
    label: str
    meaning: str


class ThesisConfig(BaseModel):
    """Parsed ``config/thesis.yaml``."""

    version: int = 1
    score_bands: list[ScoreBand] = Field(default_factory=list)
    tickers: list[TickerThesis] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_tickers(self) -> "ThesisConfig":
        seen: set[str] = set()
        for t in self.tickers:
            if t.ticker in seen:
                raise ValueError(f"duplicate ticker in thesis.yaml: {t.ticker}")
            seen.add(t.ticker)
        return self

    @property
    def symbols(self) -> list[str]:
        return [t.ticker for t in self.tickers]

    def get(self, ticker: str) -> TickerThesis | None:
        target = ticker.strip().upper()
        for t in self.tickers:
            if t.ticker == target:
                return t
        return None

    def band_for(self, score: int) -> str:
        for band in self.score_bands:
            if band.min <= score <= band.max:
                return band.label
        return "UNKNOWN"


# --------------------------------------------------------------------------- #
# Bundle
# --------------------------------------------------------------------------- #


class Config(BaseModel):
    """Everything the application needs, resolved and merged."""

    app_config: AppConfig
    thesis: ThesisConfig
    env: EnvSettings
    root: Path

    model_config = {"arbitrary_types_allowed": True}

    # -- resolved values (env wins over YAML) -------------------------------
    @property
    def timezone(self) -> str:
        return self.env.app_timezone or self.app_config.app.timezone

    @property
    def language(self) -> str:
        return self.env.app_language or self.app_config.app.language

    @property
    def log_level(self) -> str:
        return (self.env.log_level or self.app_config.app.log_level).upper()

    @property
    def database_path(self) -> Path:
        raw = self.env.database_path or self.app_config.database.path
        path = Path(raw)
        return path if path.is_absolute() else self.root / path

    @property
    def log_dir(self) -> Path:
        path = Path(self.app_config.app.log_dir)
        return path if path.is_absolute() else self.root / path

    @property
    def user_agent(self) -> str:
        base = self.app_config.app.user_agent
        if self.env.contact_email:
            return f"thesis-watcher/1.0 ({self.env.contact_email})"
        return base

    @property
    def llm_enabled(self) -> bool:
        return self.app_config.llm.enabled and self.env.llm_configured

    @property
    def telegram_enabled(self) -> bool:
        return self.app_config.telegram.enabled and self.env.telegram_configured

    @property
    def news_api_enabled(self) -> bool:
        return self.app_config.news_api.enabled and self.env.news_api_configured

    @property
    def llm_base_url(self) -> str:
        return self.env.llm_base_url or self.app_config.llm.base_url


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping at the top level")
    return data


def load_config(config_dir: str | Path | None = None, root: str | Path | None = None) -> Config:
    """Load and validate both YAML files plus the environment.

    Raises on malformed configuration — a bad config should stop the process at
    startup rather than produce silently wrong monitoring.
    """
    root_path = Path(root) if root else Path(__file__).resolve().parent.parent
    cfg_dir = Path(config_dir) if config_dir else root_path / "config"

    app_config = AppConfig.model_validate(_read_yaml(cfg_dir / "config.yaml"))
    thesis = ThesisConfig.model_validate(_read_yaml(cfg_dir / "thesis.yaml"))

    if not thesis.tickers:
        raise ValueError("thesis.yaml contains no tickers — nothing to monitor")

    return Config(
        app_config=app_config,
        thesis=thesis,
        env=EnvSettings.from_environ(),
        root=root_path,
    )


@lru_cache(maxsize=1)
def get_config() -> Config:
    """Process-wide cached configuration."""
    return load_config()
