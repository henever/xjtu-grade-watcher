"""Watcher orchestration service: fetch -> diff -> persist -> notify -> circuit breaker."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..config import Settings
from ..fetchers.base import FetcherError, GradeFetcher, ManualInterventionRequiredError
from ..models import GradeChange, SyncState
from ..notifiers.base import (
    Notifier,
    NotifierError,
    format_alert_message,
    format_baseline_message,
    format_grade_changes_message,
    format_heartbeat_message,
    format_recovery_message,
)
from ..storage.sqlite_store import SQLiteStore
from .diagnostics import DiagnosticRecorder
from .diff import GuardrailViolationError, compute_grade_diff

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckReport:
    """Structured result of a single watcher cycle."""

    status: str  # ok | baseline_initialized | skipped_backoff | failed | notify_failed
    fetched_count: int = 0
    new_or_updated_count: int = 0
    delivered_count: int = 0
    engine_used: str = ""
    error: str = ""
    circuit_open: bool = False
    changes: tuple[GradeChange, ...] = ()


class WatcherService:
    """Coordinates a complete grade-check cycle with circuit-breaking and idempotent delivery."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: SQLiteStore,
        fetcher: GradeFetcher,
        notifier: Notifier,
        diagnostics: DiagnosticRecorder | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._fetcher = fetcher
        self._notifier = notifier
        self._diagnostics = diagnostics or DiagnosticRecorder(
            settings.diagnostics_dir,
            max_snapshots=settings.diagnostic_max_snapshots,
            timezone=settings.timezone,
            secrets=settings.secrets_for_redaction(),
        )
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def _now_utc(self) -> datetime:
        dt = self._now_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def check_once(
        self,
        *,
        force_relogin: bool = False,
        ignore_backoff: bool = False,
        notify_baseline: bool = True,
    ) -> CheckReport:
        account_id = self._settings.account_id
        state = self._store.get_sync_state(account_id)
        now = self._now_utc()

        # Respect circuit-breaker backoff window unless explicitly bypassed
        if state.circuit_open and state.next_retry_at and not ignore_backoff:
            next_retry = datetime.fromisoformat(state.next_retry_at)
            if next_retry > now:
                logger.info(
                    "Account %s in backoff until %s; skipping poll.",
                    account_id,
                    state.next_retry_at,
                )
                return CheckReport(
                    status="skipped_backoff",
                    circuit_open=True,
                )

        try:
            fetch_result = self._fetcher.fetch_grades(force_relogin=force_relogin)
            scoped_semesters = self._settings.explicit_semesters or None
            if (
                state.baseline_initialized
                and fetch_result.raw_count == 0
                and self._store.count_grades(account_id) > 0
            ):
                raise GuardrailViolationError(
                    "空列表保护触发：ehall 返回总原始成绩条数为 0，疑似会话异常，拒绝处理。"
                )
            existing = self._store.load_grades(account_id, semesters=scoped_semesters)
            diff_outcome = compute_grade_diff(
                account_id=account_id,
                existing=existing,
                fetched=fetch_result.grades,
                baseline_initialized=state.baseline_initialized,
                drop_guard_min_ratio=self._settings.drop_guard_min_ratio,
            )
        except (FetcherError, GuardrailViolationError, Exception) as exc:
            return self._handle_failure(state, exc, now)

        # Success path: persist grades + events atomically
        previous_failures = state.consecutive_failures
        was_circuit_open = state.circuit_open

        if diff_outcome.is_baseline_init:
            self._store.upsert_grades_and_record_events(
                account_id,
                fetch_result.grades,
                changes=(),
                mark_baseline_initialized=True,
            )
            self._mark_sync_success(state, now)
            if notify_baseline:
                try:
                    self._notifier.send(
                        format_baseline_message(
                            total_courses=diff_outcome.total_fetched,
                            semesters=diff_outcome.semesters_seen,
                            account_id=account_id,
                        )
                    )
                except NotifierError as exc:
                    logger.error("Failed to send baseline ready notification: %s", exc)
            logger.info(
                "Initialized baseline for %s with %d courses (engine=%s).",
                account_id,
                diff_outcome.total_fetched,
                fetch_result.engine_used,
            )
            return CheckReport(
                status="baseline_initialized",
                fetched_count=diff_outcome.total_fetched,
                engine_used=fetch_result.engine_used,
            )

        self._store.upsert_grades_and_record_events(
            account_id,
            fetch_result.grades,
            changes=diff_outcome.changes,
            mark_baseline_initialized=True,
        )
        self._mark_sync_success(state, now)

        # Send recovery notification if we were previously in circuit-open alert state
        if was_circuit_open:
            try:
                self._notifier.send(
                    format_recovery_message(
                        previous_failures=previous_failures,
                        account_id=account_id,
                    )
                )
            except NotifierError as exc:
                logger.error("Failed to send recovery notification: %s", exc)

        # Deliver any pending (newly recorded + previously failed) grade events idempotently
        pending_events = self._store.get_undelivered_events(account_id)
        delivered_count = 0
        if pending_events:
            msg = format_grade_changes_message(
                pending_events,
                mask_scores=self._settings.mask_scores,
                account_id=account_id,
            )
            try:
                self._notifier.send(msg)
                self._store.mark_events_delivered([e.event_key for e in pending_events])
                delivered_count = len(pending_events)
            except NotifierError as exc:
                logger.error("Grade notification failed (will retry next cycle): %s", exc)
                return CheckReport(
                    status="notify_failed",
                    fetched_count=diff_outcome.total_fetched,
                    new_or_updated_count=len(pending_events),
                    delivered_count=0,
                    engine_used=fetch_result.engine_used,
                    error=str(exc),
                    changes=tuple(pending_events),
                )

        return CheckReport(
            status="ok",
            fetched_count=diff_outcome.total_fetched,
            new_or_updated_count=len(diff_outcome.changes),
            delivered_count=delivered_count,
            engine_used=fetch_result.engine_used,
            changes=tuple(pending_events),
        )

    def maybe_send_heartbeat(self) -> bool:
        """Send at most one daily heartbeat when `HEARTBEAT_TIME` is configured."""
        if self._settings.heartbeat_time is None:
            return False

        now_local = self._now_utc().astimezone(self._settings.timezone)
        today_str = now_local.strftime("%Y-%m-%d")
        state = self._store.get_sync_state(self._settings.account_id)
        if state.last_heartbeat_date == today_str:
            return False
        if now_local.time() < self._settings.heartbeat_time:
            return False
        if state.circuit_open:
            return False

        total_courses = self._store.count_grades(
            self._settings.account_id,
            semesters=self._settings.explicit_semesters or None,
        )
        last_success_local = None
        if state.last_success_at:
            last_success_local = (
                datetime.fromisoformat(state.last_success_at)
                .astimezone(self._settings.timezone)
                .strftime("%Y-%m-%d %H:%M:%S")
            )

        msg = format_heartbeat_message(
            total_courses=total_courses,
            last_success_at=last_success_local,
            profile=self._settings.schedule_profile,
            account_id=self._settings.account_id,
        )
        try:
            self._notifier.send(msg)
        except NotifierError as exc:
            logger.error("Daily heartbeat delivery failed: %s", exc)
            return False

        state.last_heartbeat_date = today_str
        self._store.save_sync_state(state)
        return True

    def get_status_summary(self) -> str:
        account_id = self._settings.account_id
        state = self._store.get_sync_state(account_id)
        total = self._store.count_grades(
            account_id,
            semesters=self._settings.explicit_semesters or None,
        )
        pending = len(self._store.get_undelivered_events(account_id))
        tz = self._settings.timezone

        def _fmt_ts(raw: str | None) -> str:
            if not raw:
                return "无"
            return datetime.fromisoformat(raw).astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z")

        health = "退避/熔断中" if state.circuit_open else "正常"
        lines = [
            f"XJTU 成绩监控状态 [{account_id}]",
            f"- 健康状态：{health}",
            f"- 抓取引擎：{self._settings.fetcher_mode} | 调度档位：{self._settings.schedule_profile}",
            f"- 监控学期：{self._settings.semester_scope} | 已收录课程：{total} 门",
            f"- 待重试推送事件：{pending} 条 | 连续失败：{state.consecutive_failures} 次",
            f"- 最近成功：{_fmt_ts(state.last_success_at)}",
        ]
        if state.last_error:
            lines.append(f"- 最近错误：{state.last_error}")
        if state.circuit_open and state.next_retry_at:
            lines.append(f"- 下次退避重试：{_fmt_ts(state.next_retry_at)}")
        return "\n".join(lines)

    def _mark_sync_success(self, state: SyncState, now: datetime) -> None:
        state.baseline_initialized = True
        state.consecutive_failures = 0
        state.circuit_open = False
        state.last_success_at = now.isoformat()
        state.last_error = None
        state.next_retry_at = None
        self._store.save_sync_state(state)

    def _handle_failure(self, state: SyncState, exc: Exception, now: datetime) -> CheckReport:
        reason = str(exc) or exc.__class__.__name__
        logger.error("Check failed for %s: %s", state.account_id, reason)

        # Save sanitized diagnostic bundle
        url = getattr(exc, "url", "")
        html = getattr(exc, "html", None)
        response_text = getattr(exc, "response_text", None)
        screenshot = getattr(exc, "screenshot_bytes", None)
        try:
            self._diagnostics.save_failure(
                reason=reason,
                url=url,
                html=html,
                response_text=response_text,
                screenshot_bytes=screenshot,
                extra={"exception_type": exc.__class__.__name__},
            )
        except Exception as diag_exc:
            logger.warning("Failed to save diagnostic snapshot: %s", diag_exc)

        manual_required = isinstance(exc, ManualInterventionRequiredError)
        state.consecutive_failures += 1
        state.last_failure_at = now.isoformat()
        state.last_error = reason

        should_trip = manual_required or (
            state.consecutive_failures >= self._settings.failure_alert_threshold
        )
        newly_tripped = False
        if should_trip:
            backoff_minutes = self._settings.failure_backoff_minutes
            state.next_retry_at = (now + timedelta(minutes=backoff_minutes)).isoformat()
            if not state.circuit_open:
                state.circuit_open = True
                state.last_alert_at = now.isoformat()
                newly_tripped = True

        self._store.save_sync_state(state)

        if newly_tripped:
            alert_msg = format_alert_message(
                reason=reason,
                consecutive_failures=state.consecutive_failures,
                backoff_minutes=self._settings.failure_backoff_minutes,
                manual_intervention=manual_required,
                account_id=state.account_id,
            )
            try:
                self._notifier.send(alert_msg)
            except NotifierError as notify_exc:
                logger.error("Failed to send alert notification: %s", notify_exc)

        return CheckReport(
            status="failed",
            error=reason,
            circuit_open=state.circuit_open,
        )
