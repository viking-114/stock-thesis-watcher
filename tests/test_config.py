"""Configuration loading — a bad config must fail loudly at startup."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.config import Config, ThesisConfig, load_config

# The portfolio is user-managed configuration, so this asserts the shape of a
# valid portfolio rather than a fixed list — otherwise adding a ticker would
# fail the build for no good reason.
MIN_PORTFOLIO_SIZE = 5


def test_loads_both_yaml_files(config: Config) -> None:
    assert config.thesis.tickers
    assert config.app_config.feeds
    assert config.app_config.sources.domains


def test_portfolio_is_well_formed(config: Config) -> None:
    symbols = config.thesis.symbols
    assert len(symbols) >= MIN_PORTFOLIO_SIZE
    assert len(set(symbols)) == len(symbols), "duplicate ticker"
    for s in symbols:
        assert s.isupper() and s.isalpha() and 1 <= len(s) <= 5, f"odd symbol: {s}"


def test_every_thesis_is_complete(config: Config) -> None:
    """Every field the analysis pipeline depends on must be populated."""
    for thesis in config.thesis.tickers:
        assert thesis.company_name, f"{thesis.ticker} missing company_name"
        assert len(thesis.investment_thesis) > 100, f"{thesis.ticker} thesis too thin"
        assert thesis.portfolio_role, f"{thesis.ticker} missing portfolio_role"
        assert thesis.critical_assumptions, f"{thesis.ticker} has no critical assumptions"
        assert thesis.thesis_breaking_conditions, f"{thesis.ticker} has no breaking conditions"
        assert thesis.warning_signals, f"{thesis.ticker} has no warning signals"
        assert thesis.positive_signals, f"{thesis.ticker} has no positive signals"
        assert thesis.keywords.strong, f"{thesis.ticker} has no strong keywords"
        assert 0 <= thesis.thesis_score_initial <= 100
        assert any(s.type == "sec" for s in thesis.primary_sources), (
            f"{thesis.ticker} has no SEC source"
        )


def test_ciks_are_ten_digits(config: Config) -> None:
    for thesis in config.thesis.tickers:
        if thesis.cik:
            assert len(thesis.cik) == 10 and thesis.cik.isdigit()


def test_score_bands_cover_zero_to_hundred(config: Config) -> None:
    for score, expected in [(95, "STRONG"), (75, "NORMAL"), (60, "WATCH"),
                            (45, "REVIEW"), (10, "POSSIBLE_FAILURE")]:
        assert config.thesis.band_for(score) == expected


def test_duplicate_tickers_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate ticker"):
        ThesisConfig.model_validate(
            {
                "tickers": [
                    {"ticker": "NVDA", "company_name": "A"},
                    {"ticker": "nvda", "company_name": "B"},
                ]
            }
        )


def test_invalid_score_rejected() -> None:
    with pytest.raises(ValueError):
        ThesisConfig.model_validate(
            {"tickers": [{"ticker": "X", "company_name": "X", "thesis_score_initial": 140}]}
        )


def test_missing_config_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(config_dir=tmp_path / "nope", root=tmp_path)


def test_env_overrides_yaml(config: Config) -> None:
    # conftest sets APP_TIMEZONE=UTC while config.yaml says Asia/Shanghai.
    assert config.timezone == "UTC"
    assert config.app_config.app.timezone == "Asia/Shanghai"


def test_optional_providers_disabled_without_keys(config: Config) -> None:
    assert config.llm_enabled is False
    assert config.telegram_enabled is False
    assert config.news_api_enabled is False


def test_daily_summary_time_validated() -> None:
    from app.config import SchedulingSection

    assert SchedulingSection(daily_summary_time="08:00").daily_summary_hour == 8
    with pytest.raises(ValueError):
        SchedulingSection(daily_summary_time="25:00")
    with pytest.raises(ValueError):
        SchedulingSection(daily_summary_time="eight")


def test_thesis_yaml_is_valid_yaml(project_root: Path) -> None:
    for name in ("thesis.yaml", "config.yaml"):
        with (project_root / "config" / name).open(encoding="utf-8") as handle:
            assert isinstance(yaml.safe_load(handle), dict)


def test_no_secrets_in_config_files(project_root: Path) -> None:
    """Config is committed; credentials must never live there."""
    suspicious = ("sk-", "bot123", "TELEGRAM_BOT_TOKEN=", "api_key:")
    for name in ("thesis.yaml", "config.yaml"):
        text = (project_root / "config" / name).read_text(encoding="utf-8")
        for token in suspicious:
            assert token not in text, f"{name} appears to contain a secret ({token})"


def test_language_is_configured_and_supported(config: Config) -> None:
    from app.i18n import supported_languages

    assert config.language in supported_languages()


def test_language_env_override(monkeypatch: pytest.MonkeyPatch, project_root: Path) -> None:
    monkeypatch.setenv("APP_LANGUAGE", "en")
    assert load_config(config_dir=project_root / "config", root=project_root).language == "en"
