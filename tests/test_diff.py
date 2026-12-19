from __future__ import annotations

import unittest

from xjtu_grade_watcher.core.diff import GuardrailViolationError, compute_grade_diff
from xjtu_grade_watcher.models import ChangeType, GradeRecord


def _rec(
    name: str,
    *,
    sem: str = "2025-2026-1",
    code: str = "",
    total: str = "90",
    final: str = "88",
    regular: str = "95",
    exam_type: str = "正常考试",
) -> GradeRecord:
    return GradeRecord(
        semester=sem,
        course_code=code or f"CS{abs(hash(name)) % 1000}",
        course_name=name,
        total_score=total,
        final_score=final,
        regular_score=regular,
        credit="3.0",
        gpa="3.7",
        exam_type=exam_type,
    )


class TestGradeDiff(unittest.TestCase):
    def test_first_run_initializes_baseline_silently(self) -> None:
        fetched = [_rec("高等数学", code="MATH101"), _rec("大学物理", code="PHYS101")]
        outcome = compute_grade_diff(
            account_id="stu1",
            existing={},
            fetched=fetched,
            baseline_initialized=False,
        )
        self.assertTrue(outcome.is_baseline_init)
        self.assertEqual(outcome.changes, ())
        self.assertEqual(outcome.total_fetched, 2)

    def test_detects_new_course_and_field_level_score_change(self) -> None:
        math_old = _rec("高等数学", code="MATH101", total="78", final="75", exam_type="正常考试")
        phys = _rec("大学物理", code="PHYS101", total="85")
        existing = {
            (math_old.semester, math_old.course_key): math_old,
            (phys.semester, phys.course_key): phys,
        }

        math_new = _rec("高等数学", code="MATH101", total="88", final="86", exam_type="补考")
        os_new = _rec("操作系统", code="CS301", total="94")
        outcome = compute_grade_diff(
            account_id="stu1",
            existing=existing,
            fetched=[math_new, phys, os_new],
            baseline_initialized=True,
        )

        self.assertFalse(outcome.is_baseline_init)
        self.assertEqual(len(outcome.changes), 2)
        by_name = {c.grade.course_name: c for c in outcome.changes}
        self.assertEqual(by_name["操作系统"].change_type, ChangeType.NEW)
        self.assertEqual(by_name["高等数学"].change_type, ChangeType.UPDATED)
        changed_fields = {fc.field_name: (fc.old_value, fc.new_value) for fc in by_name["高等数学"].field_changes}
        self.assertEqual(changed_fields["total_score"], ("78", "88"))
        self.assertEqual(changed_fields["final_score"], ("75", "86"))
        self.assertEqual(changed_fields["exam_type"], ("正常考试", "补考"))

    def test_empty_list_guardrail_rejects_zero_results(self) -> None:
        c1 = _rec("高等数学", code="MATH101")
        with self.assertRaises(GuardrailViolationError):
            compute_grade_diff(
                account_id="stu1",
                existing={(c1.semester, c1.course_key): c1},
                fetched=[],
                baseline_initialized=True,
            )

    def test_sudden_drop_guardrail_rejects_partial_scrape_same_semester(self) -> None:
        courses = [_rec(f"课程{i}", code=f"C{i}") for i in range(6)]
        existing = {(c.semester, c.course_key): c for c in courses}
        with self.assertRaises(GuardrailViolationError):
            compute_grade_diff(
                account_id="stu1",
                existing=existing,
                fetched=courses[:2],  # 2/6 = 33% < 50%
                baseline_initialized=True,
                drop_guard_min_ratio=0.5,
            )

    def test_semester_rollover_is_allowed_without_false_drop(self) -> None:
        old_courses = [_rec(f"旧课{i}", sem="2025-2026-1", code=f"OLD{i}") for i in range(6)]
        existing = {(c.semester, c.course_key): c for c in old_courses}
        new_course = _rec("新学期第一门课", sem="2025-2026-2", code="NEW1")

        outcome = compute_grade_diff(
            account_id="stu1",
            existing=existing,
            fetched=[new_course],
            baseline_initialized=True,
            drop_guard_min_ratio=0.5,
        )
        self.assertEqual(len(outcome.changes), 1)
        self.assertEqual(outcome.changes[0].change_type, ChangeType.NEW)
        self.assertEqual(outcome.changes[0].grade.semester, "2025-2026-2")


if __name__ == "__main__":
    unittest.main()
