"""Parser and semester-scope filter for XJTU ehall (Wisedu EMAP) grade JSON."""

from __future__ import annotations

from typing import Any, Sequence

from ..models import GradeRecord
from .base import ParseError


def _first_non_empty(row: dict[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        val = row.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return ""


def parse_emap_grade_payload(payload: dict[str, Any]) -> list[GradeRecord]:
    """Parse EMAP JSON returned by `xscjcx.do` or `dqxqcjcx.do` into GradeRecords."""
    if not isinstance(payload, dict):
        raise ParseError("EMAP grade payload must be a JSON object.")

    code = payload.get("code")
    if code is not None and str(code) not in {"0", "200", ""}:
        raise ParseError(f"EMAP API returned non-zero code: {code!r}")

    datas = payload.get("datas")
    if not isinstance(datas, dict):
        raise ParseError("EMAP grade payload missing 'datas' object.")

    rows: list[Any] | None = None
    for preferred_key in ("xscjcx", "dqxqcjcx"):
        section = datas.get(preferred_key)
        if isinstance(section, dict) and isinstance(section.get("rows"), list):
            rows = section["rows"]
            break

    if rows is None:
        for section in datas.values():
            if isinstance(section, dict) and isinstance(section.get("rows"), list):
                rows = section["rows"]
                break

    if rows is None:
        raise ParseError("EMAP grade payload missing 'rows' list under 'datas'.")

    records: list[GradeRecord] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        course_name = _first_non_empty(item, ("KCM", "XSKCM", "KCMC"))
        if not course_name:
            continue
        semester = _first_non_empty(item, ("XNXQDM", "XNXQDM_DISPLAY"))
        total_score = _first_non_empty(item, ("ZCJ", "ZCJ_DISPLAY", "DJCJMC", "XSZCJMC"))
        records.append(
            GradeRecord(
                semester=semester,
                course_code=_first_non_empty(item, ("KCH", "KCDM")),
                course_seq=_first_non_empty(item, ("KXH", "JXBID")),
                course_name=course_name,
                total_score=total_score,
                final_score=_first_non_empty(item, ("QMCJ", "QMCJ_DISPLAY")),
                regular_score=_first_non_empty(item, ("PSCJ", "PSCJ_DISPLAY")),
                lab_score=_first_non_empty(item, ("SYCJ", "SYCJ_DISPLAY")),
                credit=_first_non_empty(item, ("XF",)),
                gpa=_first_non_empty(item, ("XFJD", "JD")),
                exam_type=_first_non_empty(
                    item,
                    ("KSXZDM_DISPLAY", "CXCKDM_DISPLAY", "XDFSDM_DISPLAY"),
                ),
                status=_first_non_empty(item, ("SFJG_DISPLAY", "DJCJMC")),
            )
        )
    return records


def filter_grades_by_scope(
    records: Sequence[GradeRecord],
    *,
    semester_scope: str,
    reported_current_semester: str = "",
) -> tuple[list[GradeRecord], str]:
    """Filter parsed grades according to `SEMESTER_SCOPE` (`current` | `all` | CSV list).

    Returns `(filtered_records, active_semester)`.
    For `current`, if the portal's current semester has grades we return those;
    otherwise we select the latest semester present in `records` so semester transitions
    before the first new grade arrives never cause false empty-list errors.
    """
    scope = (semester_scope or "current").strip()
    scope_lower = scope.lower()

    if scope_lower == "all":
        latest = max((r.semester for r in records if r.semester), default=reported_current_semester)
        return list(records), latest

    if scope_lower == "current":
        if not records:
            return [], reported_current_semester
        available_semesters = sorted({r.semester for r in records if r.semester})
        if reported_current_semester and reported_current_semester in available_semesters:
            target = reported_current_semester
        elif available_semesters:
            target = available_semesters[-1]
        else:
            return list(records), reported_current_semester
        return [r for r in records if r.semester == target], target

    allowed = {part.strip() for part in scope.split(",") if part.strip()}
    filtered = [r for r in records if r.semester in allowed]
    latest = max((r.semester for r in filtered if r.semester), default="")
    return filtered, latest
