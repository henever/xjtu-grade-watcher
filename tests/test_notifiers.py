from __future__ import annotations

import unittest

from xjtu_grade_watcher.config import Settings
from xjtu_grade_watcher.models import (
    ChangeType,
    FieldChange,
    GradeChange,
    GradeRecord,
    NotificationKind,
    NotificationMessage,
)
from xjtu_grade_watcher.notifiers.base import format_grade_changes_message
from xjtu_grade_watcher.notifiers.onebot import OneBotNotifier


class TestNotifiers(unittest.TestCase):
    def test_grade_message_privacy_mask_hides_scores(self) -> None:
        rec = GradeRecord(
            semester="2025-2026-1",
            course_code="CS301",
            course_name="编译原理",
            total_score="96",
            final_score="94",
            regular_score="100",
            gpa="4.3",
        )
        new_change = GradeChange(account_id="default", change_type=ChangeType.NEW, grade=rec)
        upd_change = GradeChange(
            account_id="default",
            change_type=ChangeType.UPDATED,
            grade=rec,
            field_changes=(FieldChange("total_score", "总评", "82", "96"),),
        )

        unmasked = format_grade_changes_message([new_change, upd_change], mask_scores=False)
        self.assertIn("96", unmasked.body)
        self.assertIn("82 -> 96", unmasked.body)

        masked = format_grade_changes_message([new_change, upd_change], mask_scores=True)
        self.assertIn("编译原理", masked.body)
        self.assertNotIn("96", masked.body)
        self.assertNotIn("94", masked.body)
        self.assertNotIn("82", masked.body)
        self.assertNotIn("4.3", masked.body)

    def test_onebot_routes_grade_and_alert_separately(self) -> None:
        settings = Settings(
            onebot_http_url="http://127.0.0.1:3000",
            onebot_access_token="secret-token",
            onebot_grade_target_type="group",
            onebot_grade_target_id="999888777",
            onebot_alert_target_type="private",
            onebot_alert_target_id="111222333",
        )
        notifier = OneBotNotifier(settings)

        grade_url, grade_payload, headers = notifier.build_request(
            NotificationMessage(kind=NotificationKind.GRADE, title="t", body="grade body")
        )
        self.assertEqual(grade_url, "http://127.0.0.1:3000/send_group_msg")
        self.assertEqual(grade_payload, {"group_id": 999888777, "message": "grade body"})
        self.assertEqual(headers["Authorization"], "Bearer secret-token")

        alert_url, alert_payload, _ = notifier.build_request(
            NotificationMessage(kind=NotificationKind.ALERT, title="a", body="alert body")
        )
        self.assertEqual(alert_url, "http://127.0.0.1:3000/send_private_msg")
        self.assertEqual(alert_payload, {"user_id": 111222333, "message": "alert body"})


if __name__ == "__main__":
    unittest.main()
