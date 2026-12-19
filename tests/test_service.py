from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from xjtu_grade_watcher.config import Settings
from xjtu_grade_watcher.core.service import WatcherService
from xjtu_grade_watcher.fetchers.base import (
    AuthenticationError,
    FetchResult,
    GradeFetcher,
    ManualInterventionRequiredError,
)
from xjtu_grade_watcher.models import GradeRecord, NotificationKind, NotificationMessage
from xjtu_grade_watcher.notifiers.base import Notifier, NotifierError
from xjtu_grade_watcher.storage.sqlite_store import SQLiteStore


class _StubFetcher(GradeFetcher):
    def __init__(self) -> None:
        self.records: list[GradeRecord] = []
        self.error: Exception | None = None

    def fetch_grades(self, *, force_relogin: bool = False) -> FetchResult:
        if self.error is not None:
            raise self.error
        return FetchResult(
            grades=tuple(self.records),
            engine_used="http",
            raw_count=len(self.records),
            active_semester="2025-2026-1",
        )


class _RecordingNotifier(Notifier):
    name = "recording"

    def __init__(self) -> None:
        self.sent: list[NotificationMessage] = []
        self.should_fail = False

    def send(self, message: NotificationMessage) -> None:
        if self.should_fail:
            raise NotifierError("simulated onebot offline")
        self.sent.append(message)


class TestWatcherService(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 1, 10, 4, 0, tzinfo=timezone.utc)  # 12:00 UTC+8
        self.settings = Settings(
            account_id="stu1",
            username="2200000001",
            password="MySuperSecretPassword",
            failure_alert_threshold=3,
            failure_backoff_minutes=60,
            diagnostic_max_snapshots=2,
            heartbeat_time=time(9, 0),
            data_dir=Path(self._tmp.name),
        )
        self.settings.ensure_directories()
        self.store = SQLiteStore(self.settings.db_path)
        self.fetcher = _StubFetcher()
        self.notifier = _RecordingNotifier()
        self.service = WatcherService(
            settings=self.settings,
            store=self.store,
            fetcher=self.fetcher,
            notifier=self.notifier,
            now_fn=lambda: self.now,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_baseline_new_grade_retry_and_idempotency(self) -> None:
        c1 = GradeRecord(semester="2025-2026-1", course_code="CS101", course_name="软件工程", total_score="90")
        self.fetcher.records = [c1]

        # 1. Baseline init
        r1 = self.service.check_once()
        self.assertEqual(r1.status, "baseline_initialized")
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.notifier.sent[0].kind, NotificationKind.BASELINE)

        # 2. New grade arrives while notifier is temporarily down
        c2 = GradeRecord(semester="2025-2026-1", course_code="CS102", course_name="计算机网络", total_score="92")
        self.fetcher.records = [c1, c2]
        self.notifier.should_fail = True
        r2 = self.service.check_once()
        self.assertEqual(r2.status, "notify_failed")
        self.assertEqual(r2.delivered_count, 0)

        # 3. Notifier recovers -> pending event is delivered once
        self.notifier.should_fail = False
        r3 = self.service.check_once()
        self.assertEqual(r3.status, "ok")
        self.assertEqual(r3.delivered_count, 1)
        self.assertEqual(self.notifier.sent[-1].kind, NotificationKind.GRADE)
        self.assertIn("计算机网络", self.notifier.sent[-1].body)

        # 4. Subsequent identical poll does not re-send
        r4 = self.service.check_once()
        self.assertEqual(r4.status, "ok")
        self.assertEqual(r4.delivered_count, 0)
        self.assertEqual(len(self.notifier.sent), 2)

    def test_circuit_breaker_backoff_recovery_and_diagnostic_redaction(self) -> None:
        self.fetcher.records = [
            GradeRecord(semester="2025-2026-1", course_code="CS101", course_name="软件工程", total_score="90")
        ]
        self.service.check_once(notify_baseline=False)

        # 3 consecutive failures -> alert sent once on the 3rd failure
        self.fetcher.error = AuthenticationError(
            "login failed for MySuperSecretPassword",
            url="https://login.xjtu.edu.cn",
            html="<html>MySuperSecretPassword</html>",
        )
        self.assertEqual(self.service.check_once().status, "failed")
        self.assertEqual(self.service.check_once().status, "failed")
        self.assertEqual(len(self.notifier.sent), 0)

        r3 = self.service.check_once()
        self.assertEqual(r3.status, "failed")
        self.assertTrue(r3.circuit_open)
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.notifier.sent[0].kind, NotificationKind.ALERT)

        # Diagnostic snapshots capped at 2 and redacted
        bundles = list(self.settings.diagnostics_dir.glob("failure_*"))
        self.assertEqual(len(bundles), 2)
        meta_text = (bundles[-1] / "meta.json").read_text(encoding="utf-8")
        html_text = (bundles[-1] / "page.html").read_text(encoding="utf-8")
        self.assertNotIn("MySuperSecretPassword", meta_text)
        self.assertNotIn("MySuperSecretPassword", html_text)

        # Within 60-minute backoff -> skipped cleanly
        self.now += timedelta(minutes=15)
        self.assertEqual(self.service.check_once().status, "skipped_backoff")

        # After backoff expires and fetch succeeds -> recovery notification sent
        self.now += timedelta(minutes=50)
        self.fetcher.error = None
        r_ok = self.service.check_once()
        self.assertEqual(r_ok.status, "ok")
        self.assertFalse(r_ok.circuit_open)
        self.assertEqual(self.notifier.sent[-1].kind, NotificationKind.RECOVERY)

    def test_manual_intervention_trips_circuit_immediately(self) -> None:
        self.fetcher.error = ManualInterventionRequiredError("检测到滑块验证码")
        r = self.service.check_once()
        self.assertEqual(r.status, "failed")
        self.assertTrue(r.circuit_open)
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.notifier.sent[0].kind, NotificationKind.ALERT)

    def test_daily_heartbeat_fires_once_per_day(self) -> None:
        self.fetcher.records = [
            GradeRecord(semester="2025-2026-1", course_code="CS101", course_name="软件工程", total_score="90")
        ]
        self.service.check_once(notify_baseline=False)

        self.assertTrue(self.service.maybe_send_heartbeat())
        self.assertFalse(self.service.maybe_send_heartbeat())
        self.assertEqual(self.notifier.sent[-1].kind, NotificationKind.HEARTBEAT)

    def test_explicit_new_semester_starts_empty_and_notifies_first_grade(self) -> None:
        # Existing historical grades from previous semester exist in DB
        self.store.upsert_grades_and_record_events(
            "stu1",
            [GradeRecord(semester="2025-2026-2", course_code="OLD1", course_name="旧学期课", total_score="90")],
            changes=(),
            mark_baseline_initialized=True,
        )
        new_sem_settings = Settings(
            account_id="stu1",
            semester_scope="2026-2027-1",
            data_dir=Path(self._tmp.name),
        )

        class _NewSemFetcher(GradeFetcher):
            def __init__(self) -> None:
                self.new_rows: list[GradeRecord] = []

            def fetch_grades(self, *, force_relogin: bool = False) -> FetchResult:
                return FetchResult(
                    grades=tuple(self.new_rows),
                    engine_used="http",
                    raw_count=46 + len(self.new_rows),
                    active_semester="2026-2027-1",
                )

        nf = _NewSemFetcher()
        svc = WatcherService(
            settings=new_sem_settings,
            store=self.store,
            fetcher=nf,
            notifier=self.notifier,
            now_fn=lambda: self.now,
        )

        # 0 grades out yet in 2026-2027-1 -> clean OK, no false guardrail alert
        r0 = svc.check_once()
        self.assertEqual(r0.status, "ok")
        self.assertEqual(r0.fetched_count, 0)
        self.assertEqual(len(self.notifier.sent), 0)

        # 1st grade drops in 2026-2027-1 -> immediate notification!
        nf.new_rows = [
            GradeRecord(semester="2026-2027-1", course_code="EE301", course_name="信号与系统", total_score="95")
        ]
        r1 = svc.check_once()
        self.assertEqual(r1.status, "ok")
        self.assertEqual(r1.delivered_count, 1)
        self.assertEqual(self.notifier.sent[-1].kind, NotificationKind.GRADE)
        self.assertIn("信号与系统", self.notifier.sent[-1].body)


if __name__ == "__main__":
    unittest.main()
