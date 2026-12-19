from __future__ import annotations

import unittest

from xjtu_grade_watcher.core.stats import compute_weighted_stats, format_gpa_report
from xjtu_grade_watcher.models import GradeRecord


class TestGradeStats(unittest.TestCase):
    def test_credit_weighted_average_score_and_gpa(self) -> None:
        records = [
            GradeRecord(
                semester="2025-2026-2",
                course_code="C1",
                course_name="高数",
                total_score="90.0",
                credit="4.0",
                gpa="4.0",
            ),
            GradeRecord(
                semester="2025-2026-2",
                course_code="C2",
                course_name="电路",
                total_score="80.0",
                credit="2.0",
                gpa="3.0",
            ),
            # Pass/fail course with non-numeric score/gpa should not crash or skew averages
            GradeRecord(
                semester="2025-2026-2",
                course_code="C3",
                course_name="实践",
                total_score="通过",
                credit="1.0",
                gpa="",
            ),
        ]
        stats = compute_weighted_stats(records)
        self.assertEqual(stats.total_courses, 3)
        self.assertAlmostEqual(stats.total_credits, 7.0)
        self.assertEqual(stats.score_courses, 2)
        self.assertAlmostEqual(stats.score_credits, 6.0)
        # (90*4 + 80*2) / 6 = 520 / 6 = 86.6667
        self.assertAlmostEqual(stats.weighted_average_score or 0.0, 520.0 / 6.0, places=4)
        # (4.0*4 + 3.0*2) / 6 = 22 / 6 = 3.6667
        self.assertAlmostEqual(stats.weighted_gpa or 0.0, 22.0 / 6.0, places=4)

    def test_format_gpa_report_handles_empty_current_semester_and_overall(self) -> None:
        all_records = [
            GradeRecord(
                semester="2025-2026-1",
                course_code="A1",
                course_name="线代",
                total_score="92",
                credit="4.0",
                gpa="4.0",
            ),
            GradeRecord(
                semester="2025-2026-2",
                course_code="B1",
                course_name="高数",
                total_score="88",
                credit="4.0",
                gpa="3.7",
            ),
        ]
        report = format_gpa_report(all_records, semester_scope="2026-2027-1")
        self.assertIn("本学期：2026-2027-1", report)
        self.assertIn("暂未出分", report)
        self.assertIn("总平均分：90.00", report)
        self.assertIn("总平均绩点：3.850", report)
        self.assertIn("2025-2026-1", report)
        self.assertIn("2025-2026-2", report)

    def test_format_gpa_report_respects_mask_scores(self) -> None:
        records = [
            GradeRecord(
                semester="2025-2026-2",
                course_code="B1",
                course_name="高数",
                total_score="91",
                credit="6.5",
                gpa="4.0",
            )
        ]
        masked = format_gpa_report(records, semester_scope="2025-2026-2", mask_scores=True)
        self.assertNotIn("91", masked)
        self.assertNotIn("4.000", masked)


if __name__ == "__main__":
    unittest.main()
