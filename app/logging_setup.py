"""Structured logging with rotation.

Console output stays human-readable for ``docker compose logs -f``; the file
handler writes one JSON object per line so the log is greppable and
machine-parsable. Secrets are redacted defensively even though nothing should
be logging them in the first place.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import sys
from pathlib import Path

_STANDARD = set(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime", "taskName"}

# Redact anything that looks like a bot token or an API key if it ever leaks
# into a message (for example inside an exception string from an HTTP client).
_SECRET_PATTERNS = [
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),          # Telegram bot token
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),                 # OpenAI-style key
    re.compile(r"(?i)(api[_-]?key|token|secret)=([^\s&\"']+)"),
]


def redact(text: str) -> str:
    out = text
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            out = pattern.sub(r"\1=***", out)
        else:
            out = pattern.sub("***", out)
    return out


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD and not key.startswith("_"):
                try:
                    json.dumps(value)
                    payload[key] = value
                except (TypeError, ValueError):
                    payload[key] = str(value)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.msg = redact(str(record.msg))
        return super().format(record)


def setup_logging(
    level: str = "INFO",
    log_dir: str | Path = "logs",
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 7,
    filename: str = "thesis_watcher.log",
) -> None:
    """Configure root logging. Safe to call more than once."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(
        ConsoleFormatter("%(asctime)s %(levelname)-7s %(name)-24s %(message)s", "%H:%M:%S")
    )
    root.addHandler(console)

    try:
        directory = Path(log_dir)
        directory.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            directory / filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(JsonFormatter())
        root.addHandler(file_handler)
    except OSError as exc:  # read-only volume should not stop the service
        root.warning("file logging disabled: %s", exc)

    # Third-party libraries are chatty at INFO.
    for noisy in ("httpx", "httpcore", "apscheduler", "telegram", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(
            logging.WARNING if os.environ.get("LOG_LEVEL", "INFO").upper() != "DEBUG"
            else logging.INFO
        )
