from __future__ import annotations

import unittest

from xjtu_grade_watcher.fetchers.base import ParseError
from xjtu_grade_watcher.fetchers.parser import (
    filter_grades_by_scope,
    parse_emap_grade_payload,
)


SAMPLE_EMAP_PAYLOAD = {
    "code": "0",
    "datas": {
        "xscjcx": {
            "totalSize": 3,
            "rows": [
                {
                    "XNXQDM": "2024-2025-2",
                    "KCH": "MATH102",
                    "KXH": "01",
                    "KCM": "线性代数",
                    "ZCJ": "89",
                    "QMCJ": "86",
                    "PSCJ": "95",
                    "XF": "3.0",
                    "XFJD": "3.7",
                    "KSXZDM_DISPLAY": "正常考试",
                    "SFJG_DISPLAY": "及格",
                },
                {
                    "XNXQDM": "2025-2026-1",
                    "KCH": "CS201",
                    "KXH": "02",
                    "KCM": "数据结构",
                    "ZCJ": "93",
                    "QMCJ": "91",
                    "PSCJ": "98",
                    "SYCJ": "96",
                    "XF": "4.0",
                    "XFJD": "4.0",
                    "KSXZDM_DISPLAY": "正常考试",
                    "SFJG_DISPLAY": "及格",
                },
                {
                    "XNXQDM": "2025-2026-1",
                    "KCH": "CS202",
                    "KXH": "01",
                    "KCM": "计算机组成原理",
                    "ZCJ": "87",
                    "XF": "3.5",
                },
            ],
        }
    },
}


class TestEmapParser(unittest.TestCase):
    def test_parses_emap_rows_and_filters_current_semester(self) -> None:
        records = parse_emap_grade_payload(SAMPLE_EMAP_PAYLOAD)
        self.assertEqual(len(records), 3)

        current, active = filter_grades_by_scope(records, semester_scope="current")
        self.assertEqual(active, "2025-2026-1")
        self.assertEqual(len(current), 2)
        self.assertEqual({r.course_name for r in current}, {"数据结构", "计算机组成原理"})

    def test_current_scope_falls_back_when_new_semester_has_no_rows_yet(self) -> None:
        records = parse_emap_grade_payload(SAMPLE_EMAP_PAYLOAD)
        current, active = filter_grades_by_scope(
            records,
            semester_scope="current",
            reported_current_semester="2025-2026-2",
        )
        self.assertEqual(active, "2025-2026-1")
        self.assertEqual(len(current), 2)

    def test_all_and_explicit_semester_scopes(self) -> None:
        records = parse_emap_grade_payload(SAMPLE_EMAP_PAYLOAD)
        all_rows, _ = filter_grades_by_scope(records, semester_scope="all")
        self.assertEqual(len(all_rows), 3)

        explicit, active = filter_grades_by_scope(records, semester_scope="2024-2025-2")
        self.assertEqual(active, "2024-2025-2")
        self.assertEqual(len(explicit), 1)
        self.assertEqual(explicit[0].course_name, "线性代数")

    def test_rejects_invalid_payload(self) -> None:
        with self.assertRaises(ParseError):
            parse_emap_grade_payload({"code": "500", "datas": {}})
        with self.assertRaises(ParseError):
            parse_emap_grade_payload({"code": "0"})


if __name__ == "__main__":
    unittest.main()
