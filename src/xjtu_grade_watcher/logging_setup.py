"""Rotating logging configuration with automatic secret redaction."""

from __future__ import annotations

import logging
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

from .config import Settings, mask_sensitive_text


class SecretRedactingFilter(logging.Filter):
    """Filter that scrubs sensitive secrets from formatted log records."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        if isinstance(record.msg, str):
            record.msg = mask_sensitive_text(record.msg, self._secrets)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: mask_sensitive_text(str(v), self._secrets) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    mask_sensitive_text(v, self._secrets) if isinstance(v, str) else v
                    for v in record.args
                )
        return True


class TimezoneFormatter(logging.Formatter):
    """Formatter displaying timestamps in the configured timezone (default UTC+8)."""

    def __init__(self, fmt: str, tz: ZoneInfo) -> None:
        super().__init__(fmt)
        self._tz = tz

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=self._tz)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.strftime("%Y-%m-%d %H:%M:%S %Z")


def configure_logging(settings: Settings) -> logging.Logger:
    """Configure root logger with stdout + daily rotating file handler."""
    settings.ensure_directories()
    log_path: Path = settings.logs_dir / "watcher.log"

    root = logging.getLogger()
    root.setLevel(getattr(logging, settings.log_level, logging.INFO))
    root.handlers.clear()

    formatter = TimezoneFormatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        tz=settings.timezone,
    )
    redactor = SecretRedactingFilter(settings.secrets_for_redaction())

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(redactor)
    root.addHandler(console_handler)

    file_handler = TimedRotatingFileHandler(
        filename=str(log_path),
        when="midnight",
        interval=1,
        backupCount=settings.log_retention_days,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redactor)
    root.addHandler(file_handler)

    # Reduce third-party chatter
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.INFO)

    return logging.getLogger("xjtu_grade_watcher")
