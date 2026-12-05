"""Entry point.

    python -m app.main                 run the watcher continuously (default)
    python -m app.main --once          run one scan of every category and exit
    python -m app.main --check-config  validate configuration and exit
    python -m app.main --summary       build and send the daily summary now
    python -m app.main --test-telegram send a test message and exit
    python -m app.main --healthcheck   exit 0 if healthy (used by Docker)
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

from app.config import Config, load_config
from app.logging_setup import setup_logging

log = logging.getLogger("app.main")


def _load_dotenv(root: Path) -> None:
    """Load .env for local development. In Docker, compose supplies the env."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    env_file = root / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="thesis-watcher", description=__doc__)
    parser.add_argument("--once", action="store_true", help="run one scan cycle and exit")
    parser.add_argument("--check-config", action="store_true", help="validate config and exit")
    parser.add_argument("--summary", action="store_true", help="send the daily summary now")
    parser.add_argument("--test-telegram", action="store_true", help="send a test message")
    parser.add_argument("--healthcheck", action="store_true", help="container health probe")
    parser.add_argument("--config-dir", default=None, help="override the config directory")
    return parser.parse_args(argv)


def bootstrap(args: argparse.Namespace) -> Config:
    root = Path(__file__).resolve().parent.parent
    _load_dotenv(root)
    config = load_config(config_dir=args.config_dir, root=root)
    setup_logging(
        level=config.log_level,
        log_dir=config.log_dir,
        max_bytes=config.app_config.app.log_max_bytes,
        backup_count=config.app_config.app.log_backup_count,
    )
    return config


def describe(config: Config) -> str:
    lines = [
        "Configuration OK",
        f"  tickers           : {len(config.thesis.tickers)} "
        f"({', '.join(config.thesis.symbols)})",
        f"  timezone          : {config.timezone}",
        f"  database          : {config.database_path}",
        f"  log level         : {config.log_level}",
        f"  feeds configured  : {len(config.app_config.feeds)}",
        f"  SEC enabled       : {config.app_config.sec.enabled}",
        f"  NewsAPI enabled   : {config.news_api_enabled}",
        f"  LLM enabled       : {config.llm_enabled} "
        f"({config.app_config.llm.model if config.llm_enabled else 'heuristic analyzer'})",
        f"  Telegram enabled  : {config.telegram_enabled}",
        f"  daily summary     : {config.app_config.scheduling.daily_summary_time} "
        f"{config.timezone}",
    ]
    missing = []
    if not config.telegram_enabled:
        missing.append("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (no notifications)")
    if not config.llm_enabled:
        missing.append("OPENAI_API_KEY (heuristic analysis only)")
    if not config.news_api_enabled:
        missing.append("NEWS_API_KEY (optional provider disabled)")
    if not config.env.contact_email:
        missing.append("CONTACT_EMAIL (recommended by SEC for automated access)")
    if missing:
        lines.append("  optional / missing:")
        lines += [f"    - {m}" for m in missing]
    return "\n".join(lines)


async def run_forever(config: Config) -> int:
    from app.scheduler import Watcher

    watcher = Watcher(config)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop(signame: str) -> None:
        log.info("signal received", extra={"signal": signame})
        stop_event.set()

    for signame in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signame, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, _request_stop, signame)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: _request_stop(signame))

    await watcher.start()
    log.info("thesis watcher running")
    try:
        await stop_event.wait()
    finally:
        await watcher.stop()
    return 0


async def run_once(config: Config) -> int:
    from app.scheduler import Watcher

    watcher = Watcher(config)
    watcher.db.init_schema()
    watcher.scoring.bootstrap()
    watcher.health.mark_started()
    watcher.sources = watcher.build_sources()
    await watcher.notifier.start(with_commands=False)
    try:
        await watcher.run_once()
        counts = watcher.db.counts()
        log.info("single pass complete", extra=counts)
        print("Single pass complete:", counts)
    finally:
        await watcher.stop()
    return 0


async def run_summary(config: Config) -> int:
    from app.scheduler import Watcher

    watcher = Watcher(config)
    watcher.db.init_schema()
    watcher.scoring.bootstrap()
    # One-shot: no command polling, so pending user messages are not discarded.
    await watcher.notifier.start(with_commands=False)
    try:
        await watcher.send_daily_summary()
    finally:
        await watcher.stop()
    return 0


async def run_test_telegram(config: Config) -> int:
    from app.scheduler import Watcher

    watcher = Watcher(config)
    watcher.db.init_schema()
    await watcher.notifier.start(with_commands=False)
    try:
        ok = await watcher.notifier.send(
            watcher.notifier.t("test.message"), level="INFO", kind="test"
        )
        print("Telegram test:", "sent" if ok else "FAILED (see logs)")
        return 0 if ok else 1
    finally:
        await watcher.stop()


def run_healthcheck(config: Config) -> int:
    """Container probe: the database must answer and a scan must be recent."""
    from datetime import timedelta

    from app.database import Database
    from app.health import STATE_LAST_SCAN, STATE_STARTED_AT
    from app.models import utcnow

    db = Database(config.database_path)
    try:
        if not db.healthy():
            print("unhealthy: database not responding")
            return 1

        last_scan = db.get_state_time(STATE_LAST_SCAN)
        started = db.get_state_time(STATE_STARTED_AT)
        grace = timedelta(
            minutes=config.app_config.health.stale_scan_threshold_minutes * 2
        )
        now = utcnow()

        if last_scan is None:
            # Starting up: allow the grace period before failing the container.
            if started is not None and now - started > grace:
                print("unhealthy: no successful scan since startup")
                return 1
            print("healthy: starting up")
            return 0

        if now - last_scan > grace:
            print(f"unhealthy: last scan {int((now - last_scan).total_seconds() / 60)}m ago")
            return 1

        print("healthy")
        return 0
    finally:
        db.dispose()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = bootstrap(args)
    except Exception as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.check_config:
        print(describe(config))
        return 0
    if args.healthcheck:
        return run_healthcheck(config)

    log.info(
        "starting thesis-watcher",
        extra={
            "tickers": len(config.thesis.tickers),
            "timezone": config.timezone,
            "llm": config.llm_enabled,
            "telegram": config.telegram_enabled,
        },
    )

    try:
        if args.once:
            return asyncio.run(run_once(config))
        if args.summary:
            return asyncio.run(run_summary(config))
        if args.test_telegram:
            return asyncio.run(run_test_telegram(config))
        return asyncio.run(run_forever(config))
    except KeyboardInterrupt:
        log.info("interrupted")
        return 0
    except Exception:
        log.exception("fatal error")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
