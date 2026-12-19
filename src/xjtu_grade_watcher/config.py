"""Strongly-typed configuration loaded from environment variables / `.env`."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

try:
    from dotenv import load_dotenv as _dotenv_load
except ImportError:  # pragma: no cover - fallback for stdlib-only environments
    _dotenv_load = None


def _load_dotenv_file(dotenv_path: Path, *, override: bool = False) -> None:
    if _dotenv_load is not None:
        _dotenv_load(dotenv_path=dotenv_path, override=override)
        return
    if not dotenv_path.exists():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key and (override or key not in os.environ):
            os.environ[key] = value


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int, *, minimum: int | None = None) -> int:
    if raw is None or raw.strip() == "":
        value = default
    else:
        value = int(raw.strip())
    if minimum is not None and value < minimum:
        raise ValueError(f"Expected integer >= {minimum}, got {value}")
    return value


def _parse_float(
    raw: str | None,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if raw is None or raw.strip() == "":
        value = default
    else:
        value = float(raw.strip())
    if minimum is not None and value < minimum:
        raise ValueError(f"Expected float >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Expected float <= {maximum}, got {value}")
    return value


def _parse_hhmm(raw: str | None, default: str | None = None) -> time | None:
    text = (raw if raw is not None else default) or ""
    text = text.strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time format: {text!r}")
    hour, minute = int(parts[0]), int(parts[1])
    return time(hour=hour, minute=minute)


def _parse_csv(raw: str | None, default: Sequence[str] = ()) -> tuple[str, ...]:
    if raw is None:
        return tuple(default)
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return tuple(items)


@dataclass(frozen=True)
class Settings:
    """Application settings with safe defaults and secret-aware helpers."""

    # Account (multi-account ready)
    account_id: str = "default"
    username: str = ""
    password: str = field(default="", repr=False)

    # Fetcher
    fetcher_mode: str = "hybrid"  # hybrid | http | playwright
    ehall_base_url: str = "https://ehall.xjtu.edu.cn"
    ehall_grade_app_id: str = "4768574631264620"
    request_timeout_seconds: float = 20.0
    playwright_timeout_ms: int = 30000

    # Semester scope
    semester_scope: str = "current"  # current | all | "2025-2026-1,2025-2026-2"

    # Guardrails & circuit breaker
    drop_guard_min_ratio: float = 0.5
    failure_alert_threshold: int = 3
    failure_backoff_minutes: int = 60

    # Schedule (UTC+8 by default)
    timezone_name: str = "Asia/Shanghai"
    schedule_profile: str = "normal"  # normal | peak | vacation
    poll_interval_minutes: int = 10
    poll_jitter_ratio: float = 0.20
    quiet_hours_start: time | None = time(0, 0)
    quiet_hours_end: time | None = time(7, 30)
    quiet_hours_mode: str = "pause"  # pause | slow
    quiet_hours_interval_minutes: int = 60
    vacation_mode: str = "pause"  # pause | slow
    vacation_interval_minutes: int = 120
    heartbeat_time: time | None = None

    # Notifications & privacy
    mask_scores: bool = False
    notifiers: tuple[str, ...] = ("onebot",)

    # OneBot v11
    onebot_http_url: str = "http://127.0.0.1:3000"
    onebot_access_token: str = field(default="", repr=False)
    onebot_grade_target_type: str = "private"  # private | group
    onebot_grade_target_id: str = ""
    onebot_alert_target_type: str = ""
    onebot_alert_target_id: str = ""

    # Optional webhook
    webhook_url: str = ""
    webhook_bearer_token: str = field(default="", repr=False)

    # Storage & diagnostics
    data_dir: Path = Path("./data")
    log_level: str = "INFO"
    log_retention_days: int = 14
    diagnostic_max_snapshots: int = 5

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "grades.db"

    @property
    def cookies_dir(self) -> Path:
        return self.data_dir / "cookies"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def diagnostics_dir(self) -> Path:
        return self.data_dir / "diagnostics"

    @property
    def effective_alert_target_type(self) -> str:
        return self.onebot_alert_target_type or self.onebot_grade_target_type

    @property
    def effective_alert_target_id(self) -> str:
        return self.onebot_alert_target_id or self.onebot_grade_target_id

    @property
    def explicit_semesters(self) -> tuple[str, ...]:
        scope = self.semester_scope.strip().lower()
        if scope in {"current", "all", ""}:
            return ()
        return tuple(s.strip() for s in self.semester_scope.split(",") if s.strip())

    def secrets_for_redaction(self) -> list[str]:
        candidates = [
            self.password,
            self.onebot_access_token,
            self.webhook_bearer_token,
        ]
        return [s for s in candidates if s and len(s) >= 3]

    def validate(self, *, require_credentials: bool = True) -> None:
        if self.fetcher_mode not in {"hybrid", "http", "playwright"}:
            raise ValueError(
                f"FETCHER_MODE must be one of hybrid/http/playwright, got {self.fetcher_mode!r}"
            )
        if self.schedule_profile not in {"normal", "peak", "vacation"}:
            raise ValueError(
                f"SCHEDULE_PROFILE must be normal/peak/vacation, got {self.schedule_profile!r}"
            )
        if self.quiet_hours_mode not in {"pause", "slow"}:
            raise ValueError(
                f"QUIET_HOURS_MODE must be pause/slow, got {self.quiet_hours_mode!r}"
            )
        if self.vacation_mode not in {"pause", "slow"}:
            raise ValueError(
                f"VACATION_MODE must be pause/slow, got {self.vacation_mode!r}"
            )
        # Validate timezone eagerly
        _ = self.timezone

        if require_credentials:
            if not self.username or not self.password:
                raise ValueError(
                    "XJTU_USERNAME and XJTU_PASSWORD must be configured in .env or environment."
                )

    def ensure_directories(self) -> None:
        for path in (self.data_dir, self.cookies_dir, self.logs_dir, self.diagnostics_dir):
            path.mkdir(parents=True, exist_ok=True)


def load_settings(env_file: str | Path | None = None, *, override: bool = False) -> Settings:
    """Load settings from optional `.env` file and environment variables."""
    if env_file is not None:
        _load_dotenv_file(Path(env_file), override=override)
    else:
        default_env = Path(".env")
        if default_env.exists():
            _load_dotenv_file(default_env, override=override)

    get = os.environ.get
    settings = Settings(
        account_id=(get("XJTU_ACCOUNT_ID") or "default").strip(),
        username=(get("XJTU_USERNAME") or "").strip(),
        password=(get("XJTU_PASSWORD") or ""),
        fetcher_mode=(get("FETCHER_MODE") or "hybrid").strip().lower(),
        ehall_base_url=(get("EHALL_BASE_URL") or "https://ehall.xjtu.edu.cn").strip().rstrip("/"),
        ehall_grade_app_id=(get("EHALL_GRADE_APP_ID") or "4768574631264620").strip(),
        request_timeout_seconds=_parse_float(get("REQUEST_TIMEOUT_SECONDS"), 20.0, minimum=1.0),
        playwright_timeout_ms=_parse_int(get("PLAYWRIGHT_TIMEOUT_MS"), 30000, minimum=5000),
        semester_scope=(get("SEMESTER_SCOPE") or "current").strip(),
        drop_guard_min_ratio=_parse_float(
            get("DROP_GUARD_MIN_RATIO"), 0.5, minimum=0.0, maximum=1.0
        ),
        failure_alert_threshold=_parse_int(get("FAILURE_ALERT_THRESHOLD"), 3, minimum=1),
        failure_backoff_minutes=_parse_int(get("FAILURE_BACKOFF_MINUTES"), 60, minimum=1),
        timezone_name=(get("TIMEZONE") or "Asia/Shanghai").strip(),
        schedule_profile=(get("SCHEDULE_PROFILE") or "normal").strip().lower(),
        poll_interval_minutes=_parse_int(get("POLL_INTERVAL_MINUTES"), 10, minimum=1),
        poll_jitter_ratio=_parse_float(
            get("POLL_JITTER_RATIO"), 0.20, minimum=0.0, maximum=0.9
        ),
        quiet_hours_start=_parse_hhmm(get("QUIET_HOURS_START"), "00:00"),
        quiet_hours_end=_parse_hhmm(get("QUIET_HOURS_END"), "07:30"),
        quiet_hours_mode=(get("QUIET_HOURS_MODE") or "pause").strip().lower(),
        quiet_hours_interval_minutes=_parse_int(
            get("QUIET_HOURS_INTERVAL_MINUTES"), 60, minimum=1
        ),
        vacation_mode=(get("VACATION_MODE") or "pause").strip().lower(),
        vacation_interval_minutes=_parse_int(get("VACATION_INTERVAL_MINUTES"), 120, minimum=1),
        heartbeat_time=_parse_hhmm(get("HEARTBEAT_TIME"), ""),
        mask_scores=_parse_bool(get("MASK_SCORES"), False),
        notifiers=_parse_csv(get("NOTIFIERS"), ("onebot",)),
        onebot_http_url=(get("ONEBOT_HTTP_URL") or "http://127.0.0.1:3000").strip().rstrip("/"),
        onebot_access_token=(get("ONEBOT_ACCESS_TOKEN") or "").strip(),
        onebot_grade_target_type=(get("ONEBOT_GRADE_TARGET_TYPE") or "private").strip().lower(),
        onebot_grade_target_id=(get("ONEBOT_GRADE_TARGET_ID") or "").strip(),
        onebot_alert_target_type=(get("ONEBOT_ALERT_TARGET_TYPE") or "").strip().lower(),
        onebot_alert_target_id=(get("ONEBOT_ALERT_TARGET_ID") or "").strip(),
        webhook_url=(get("WEBHOOK_URL") or "").strip(),
        webhook_bearer_token=(get("WEBHOOK_BEARER_TOKEN") or "").strip(),
        data_dir=Path(get("DATA_DIR") or "./data"),
        log_level=(get("LOG_LEVEL") or "INFO").strip().upper(),
        log_retention_days=_parse_int(get("LOG_RETENTION_DAYS"), 14, minimum=1),
        diagnostic_max_snapshots=_parse_int(get("DIAGNOSTIC_MAX_SNAPSHOTS"), 5, minimum=1),
    )
    return settings


def mask_sensitive_text(text: str, secrets: Iterable[str]) -> str:
    """Redact any configured secret values from diagnostic/log strings."""
    masked = text
    for secret in secrets:
        if secret:
            masked = masked.replace(secret, "***REDACTED***")
    return masked
