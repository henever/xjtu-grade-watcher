"""Credit-weighted average score and GPA statistics across current & all semesters."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence

from ..models import GradeRecord


@dataclass(frozen=True)
class GradeStats:
    """Credit-weighted average score and GPA metrics for a set of courses."""

    total_courses: int
    total_credits: float
    score_courses: int
    score_credits: float
    weighted_average_score: float | None
    gpa_courses: int
    gpa_credits: float
    weighted_gpa: float | None


def _try_float(raw: str) -> float | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def compute_weighted_stats(records: Sequence[GradeRecord]) -> GradeStats:
    """Compute credit-weighted average score and credit-weighted GPA.

    Courses with missing or non-numeric scores/GPAs (e.g., pass/fail grades) or
    zero/missing credits are safely excluded from the corresponding weighted average.
    """
    total_courses = len(records)
    total_credits = 0.0

    score_courses = 0
    score_credits = 0.0
    score_weighted_sum = 0.0

    gpa_courses = 0
    gpa_credits = 0.0
    gpa_weighted_sum = 0.0

    for rec in records:
        credit = _try_float(rec.credit)
        if credit is None or credit <= 0:
            continue
        total_credits += credit

        score = _try_float(rec.total_score)
        if score is not None:
            score_courses += 1
            score_credits += credit
            score_weighted_sum += score * credit

        gpa = _try_float(rec.gpa)
        if gpa is not None:
            gpa_courses += 1
            gpa_credits += credit
            gpa_weighted_sum += gpa * credit

    weighted_score = (score_weighted_sum / score_credits) if score_credits > 0 else None
    weighted_gpa = (gpa_weighted_sum / gpa_credits) if gpa_credits > 0 else None

    return GradeStats(
        total_courses=total_courses,
        total_credits=total_credits,
        score_courses=score_courses,
        score_credits=score_credits,
        weighted_average_score=weighted_score,
        gpa_courses=gpa_courses,
        gpa_credits=gpa_credits,
        weighted_gpa=weighted_gpa,
    )


def _fmt_score(val: float | None) -> str:
    return f"{val:.2f}" if val is not None else "暂无"


def _fmt_gpa(val: float | None) -> str:
    return f"{val:.3f}" if val is not None else "暂无"


def _fmt_credits(val: float) -> str:
    return f"{val:g}"


def format_gpa_report(
    all_records: Sequence[GradeRecord],
    *,
    semester_scope: str = "current",
    include_breakdown: bool = True,
    mask_scores: bool = False,
) -> str:
    """Format a human-readable summary for current semester and cumulative all-semester stats."""
    scope = (semester_scope or "current").strip()
    available_semesters = sorted({r.semester for r in all_records if r.semester})

    if scope.lower() in {"current", "all", ""}:
        target_semester = available_semesters[-1] if available_semesters else "当前学期"
        current_records = [r for r in all_records if r.semester == target_semester]
    else:
        explicit = [s.strip() for s in scope.split(",") if s.strip()]
        target_semester = "、".join(explicit)
        explicit_set = set(explicit)
        current_records = [r for r in all_records if r.semester in explicit_set]

    current_stats = compute_weighted_stats(current_records)
    overall_stats = compute_weighted_stats(all_records)

    if mask_scores:
        return "\n".join(
            [
                "XJTU 均分与绩点统计（已开启隐私脱敏 MASK_SCORES=true）",
                f"- 本学期（{target_semester}）：已出分 {current_stats.total_courses} 门（学分 {_fmt_credits(current_stats.total_credits)}）",
                f"- 截止目前全部学期：累计 {overall_stats.total_courses} 门（学分 {_fmt_credits(overall_stats.total_credits)}）",
            ]
        )

    lines: list[str] = ["XJTU 均分与绩点统计（学分加权）", ""]

    # 1. Current / monitored semester
    lines.append(f"【本学期：{target_semester}】")
    if current_stats.total_courses == 0:
        lines.append("• 暂未出分（0 门）")
    else:
        lines.append(
            f"• 平均分：{_fmt_score(current_stats.weighted_average_score)} | "
            f"平均绩点：{_fmt_gpa(current_stats.weighted_gpa)}"
        )
        lines.append(
            f"• 已出分：{current_stats.total_courses} 门（有效学分 {_fmt_credits(current_stats.total_credits)}）"
        )

    lines.append("")

    # 2. Cumulative all semesters
    lines.append("【截止目前全部学期】")
    if overall_stats.total_courses == 0:
        lines.append("• 暂无已出分课程")
    else:
        lines.append(
            f"• 总平均分：{_fmt_score(overall_stats.weighted_average_score)} | "
            f"总平均绩点：{_fmt_gpa(overall_stats.weighted_gpa)}"
        )
        lines.append(
            f"• 累计课程：{overall_stats.total_courses} 门（有效学分 {_fmt_credits(overall_stats.total_credits)}）"
        )

    # 3. Per-semester breakdown
    if include_breakdown and available_semesters:
        by_sem: dict[str, list[GradeRecord]] = defaultdict(list)
        for rec in all_records:
            if rec.semester:
                by_sem[rec.semester].append(rec)
        lines.append("")
        lines.append("【各学期明细】")
        for sem in available_semesters:
            st = compute_weighted_stats(by_sem[sem])
            lines.append(
                f"• {sem}（{st.total_courses} 门 / {_fmt_credits(st.total_credits)} 学分）："
                f"均分 {_fmt_score(st.weighted_average_score)} | 绩点 {_fmt_gpa(st.weighted_gpa)}"
            )

    return "\n".join(lines)
