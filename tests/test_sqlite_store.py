from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from xjtu_grade_watcher.models import ChangeType, GradeChange, GradeRecord, SyncState
from xjtu_grade_watcher.storage.sqlite_store import SQLiteStore


class TestSQLiteStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "grades.db"
        self.store = SQLiteStore(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_idempotent_event_recording_and_delivery_tracking(self) -> None:
        rec = GradeRecord(semester="2025-2026-1", course_code="CS101", course_name="程序设计", total_score="95")
        change = GradeChange(account_id="acc1", change_type=ChangeType.NEW, grade=rec)

        first = self.store.upsert_grades_and_record_events("acc1", [rec], [change])
        second = self.store.upsert_grades_and_record_events("acc1", [rec], [change])
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 0)

        pending = self.store.get_undelivered_events("acc1")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].event_key, change.event_key)

        self.store.mark_events_delivered([pending[0].event_key])
        self.assertEqual(self.store.get_undelivered_events("acc1"), [])

    def test_multi_account_isolation(self) -> None:
        r1 = GradeRecord(semester="2025-2026-1", course_code="CS101", course_name="A课程", total_score="90")
        r2 = GradeRecord(semester="2025-2026-1", course_code="CS102", course_name="B课程", total_score="80")
        self.store.upsert_grades_and_record_events("acc_a", [r1], [])
        self.store.upsert_grades_and_record_events("acc_b", [r2], [])

        self.assertEqual(self.store.count_grades("acc_a"), 1)
        self.assertEqual(self.store.count_grades("acc_b"), 1)
        loaded_a = self.store.load_grades("acc_a")
        self.assertEqual(list(loaded_a.values())[0].course_name, "A课程")

    def test_sync_state_persists_across_instances(self) -> None:
        state = SyncState(
            account_id="acc1",
            baseline_initialized=True,
            consecutive_failures=3,
            circuit_open=True,
            last_error="timeout",
        )
        self.store.save_sync_state(state)

        reopened = SQLiteStore(self.db_path)
        loaded = reopened.get_sync_state("acc1")
        self.assertTrue(loaded.baseline_initialized)
        self.assertEqual(loaded.consecutive_failures, 3)
        self.assertTrue(loaded.circuit_open)
        self.assertEqual(loaded.last_error, "timeout")


if __name__ == "__main__":
    unittest.main()
