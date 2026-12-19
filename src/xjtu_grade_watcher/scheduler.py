"""APScheduler daemon with UTC+8 quiet hours, profiles, jitter, and daily heartbeat."""

from __future__ import annotations

import logging
import random
import signal
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any, Callable

from .config import Settings
from .core.service import WatcherService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScheduleDecision:
    should_run_now: bool
    next_delay_seconds: float
    reason: str


def is_in_quiet_hours(local_time: time, start: time | None, end: time | None) -> bool:
    """Return True if `local_time` falls within `[start, end)` (supports midnight wrap)."""
    if start is None or end is None or start == end:
        return False
    if start < end:
        return start <= local_time < end
    return local_time >= start or local_time < end


def _seconds_until_local_time(now_local: datetime, target: time) -> float:
    candidate = now_local.replace(
        hour=target.hour,
        minute=target.minute,
        second=0,
        microsecond=0,
    )
    if candidate <= now_local:
        candidate = candidate + timedelta(days=1)
    return max(1.0, (candidate - now_local).total_seconds())


def _apply_jitter(base_seconds: float, jitter_ratio: float, rng: random.Random) -> float:
    if jitter_ratio <= 0:
        return max(1.0, base_seconds)
    factor = rng.uniform(1.0 - jitter_ratio, 1.0 + jitter_ratio)
    return max(1.0, base_seconds * factor)


def evaluate_schedule(
    settings: Settings,
    now: datetime,
    *,
    rng: random.Random | None = None,
) -> ScheduleDecision:
    """Determine whether to poll now and how long to wait until the next cycle."""
    r = rng or random.Random()
    now_local = now.astimezone(settings.timezone)

    # 1. Vacation profile
    if settings.schedule_profile == "vacation":
        if settings.vacation_mode == "pause":
            return ScheduleDecision(
                should_run_now=False,
                next_delay_seconds=30 * 60.0,
                reason="vacation_paused",
            )
        base_sec = settings.vacation_interval_minutes * 60.0
        return ScheduleDecision(
            should_run_now=True,
            next_delay_seconds=_apply_jitter(base_sec, settings.poll_jitter_ratio, r),
            reason="vacation_slow",
        )

    # 2. Quiet hours (evaluated strictly in configured TIMEZONE, default Asia/Shanghai)
    if is_in_quiet_hours(now_local.time(), settings.quiet_hours_start, settings.quiet_hours_end):
        if settings.quiet_hours_mode == "pause" and settings.quiet_hours_end is not None:
            until_end = _seconds_until_local_time(now_local, settings.quiet_hours_end)
            # Spread wakeup across 0-120s after quiet window ends
            return ScheduleDecision(
                should_run_now=False,
                next_delay_seconds=until_end + r.uniform(0.0, 120.0),
                reason="quiet_hours_paused",
            )
        base_sec = settings.quiet_hours_interval_minutes * 60.0
        return ScheduleDecision(
            should_run_now=True,
            next_delay_seconds=_apply_jitter(base_sec, settings.poll_jitter_ratio, r),
            reason="quiet_hours_slow",
        )

    # 3. Active daytime polling (normal vs peak)
    if settings.schedule_profile == "peak":
        base_minutes = min(settings.poll_interval_minutes, 5)
        reason = "peak"
    else:
        base_minutes = settings.poll_interval_minutes
        reason = "normal"

    base_sec = base_minutes * 60.0
    return ScheduleDecision(
        should_run_now=True,
        next_delay_seconds=_apply_jitter(base_sec, settings.poll_jitter_ratio, r),
        reason=reason,
    )


class WatcherDaemon:
    """Long-running APScheduler daemon managing jittered polling and daily heartbeats."""

    def __init__(
        self,
        *,
        settings: Settings,
        service: WatcherService,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._service = service
        self._now_fn = now_fn or (lambda: datetime.now(settings.timezone))
        self._rng = random.Random()
        from apscheduler.schedulers.blocking import BlockingScheduler

        self._scheduler: Any = BlockingScheduler(timezone=settings.timezone)

    def _schedule_next_poll(self, delay_seconds: float, reason: str) -> None:
        from apscheduler.triggers.date import DateTrigger

        run_at = self._now_fn() + timedelta(seconds=delay_seconds)
        logger.info(
            "Next poll scheduled at %s (in %.1fs, mode=%s).",
            run_at.astimezone(self._settings.timezone).strftime("%Y-%m-%d %H:%M:%S %Z"),
            delay_seconds,
            reason,
        )
        self._scheduler.add_job(
            self._poll_job,
            trigger=DateTrigger(run_date=run_at, timezone=self._settings.timezone),
            id="grade_poll",
            replace_existing=True,
            misfire_grace_time=300,
        )

    def _poll_job(self) -> None:
        now = self._now_fn()
        decision = evaluate_schedule(self._settings, now, rng=self._rng)
        if decision.should_run_now:
            report = self._service.check_once()
            logger.info(
                "Poll finished: status=%s fetched=%d changes=%d delivered=%d engine=%s",
                report.status,
                report.fetched_count,
                report.new_or_updated_count,
                report.delivered_count,
                report.engine_used or "-",
            )
        else:
            logger.info("Skipping poll due to schedule policy (%s).", decision.reason)

        self._schedule_next_poll(decision.next_delay_seconds, decision.reason)

    def _heartbeat_job(self) -> None:
        if self._service.maybe_send_heartbeat():
            logger.info("Daily heartbeat notification sent.")

    def run_forever(self) -> None:
        """Start scheduler loop and handle SIGTERM/SIGINT gracefully."""

        def _handle_signal(signum: int, _frame: object) -> None:
            logger.info("Received signal %d; shutting down scheduler...", signum)
            self._scheduler.shutdown(wait=False)

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

        if self._settings.heartbeat_time is not None:
            from apscheduler.triggers.interval import IntervalTrigger

            self._scheduler.add_job(
                self._heartbeat_job,
                trigger=IntervalTrigger(minutes=5, timezone=self._settings.timezone),
                id="daily_heartbeat",
                replace_existing=True,
            )

        # Schedule initial poll shortly after boot
        self._schedule_next_poll(2.0, "startup")
        logger.info(
            "Watcher daemon started (profile=%s, fetcher=%s, tz=%s).",
            self._settings.schedule_profile,
            self._settings.fetcher_mode,
            self._settings.timezone_name,
        )
        try:
            self._scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            logger.info("Watcher daemon stopped.")
