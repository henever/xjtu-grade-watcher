"""Field-level grade diff engine with anti-false-positive guardrails."""

from __future__ import annotations

from collections import defaultdict
from typing import Mapping, Sequence

from ..models import (
    TRACKED_SCORE_FIELDS,
    ChangeType,
    DiffOutcome,
    FieldChange,
    GradeChange,
    GradeRecord,
)


class GuardrailViolationError(RuntimeError):
    """Raised when fetched data fails sanity checks and must not overwrite baseline."""


def compute_grade_diff(
    *,
    account_id: str,
    existing: Mapping[tuple[str, str], GradeRecord],
    fetched: Sequence[GradeRecord],
    baseline_initialized: bool,
    drop_guard_min_ratio: float = 0.5,
) -> DiffOutcome:
    """Compute exact field-level changes while enforcing safety guardrails.

    Guardrails:
    1. Silent baseline initialization: on first run (`baseline_initialized=False`),
       ingest records without emitting per-course change notifications.
    2. Empty / sudden-drop protection: once a non-empty baseline exists, reject empty
       fetches or abnormal per-semester count drops so broken parses never corrupt state.
       Note: rolling over to a brand-new semester (e.g. 2025-2026-2 > 2025-2026-1) is
       explicitly allowed and NOT treated as a drop.
    3. Field-level precision: detects new courses as well as updates to total, final,
       regular, lab scores, credit, GPA, exam_type (makeup/retake), and status.
    """
    deduped_fetched: dict[tuple[str, str], GradeRecord] = {}
    for record in fetched:
        key = (record.semester, record.course_key)
        deduped_fetched[key] = record

    semesters_seen = tuple(sorted({rec.semester for rec in deduped_fetched.values() if rec.semester}))

    if not baseline_initialized:
        return DiffOutcome(
            is_baseline_init=True,
            changes=(),
            total_fetched=len(deduped_fetched),
            semesters_seen=semesters_seen,
        )

    # Guardrail 2a: Empty list protection once we already have baseline data.
    if existing and not deduped_fetched:
        raise GuardrailViolationError(
            f"空列表保护触发：已有 {len(existing)} 条基线成绩，但本次仅抓取到 0 条，拒绝覆盖基线。"
        )

    # Guardrail 2b: Per-semester sudden-drop protection (safe across semester rollover).
    existing_by_sem: dict[str, int] = defaultdict(int)
    for sem, _ in existing:
        existing_by_sem[sem] += 1

    fetched_by_sem: dict[str, int] = defaultdict(int)
    for sem, _ in deduped_fetched:
        fetched_by_sem[sem] += 1

    for sem, fetched_count in fetched_by_sem.items():
        prev_count = existing_by_sem.get(sem, 0)
        if prev_count >= 3 and (fetched_count / prev_count) < drop_guard_min_ratio:
            raise GuardrailViolationError(
                f"异常骤降保护触发：学期 {sem} 基线有 {prev_count} 门课，"
                f"本次仅抓到 {fetched_count} 门（低于阈值 {drop_guard_min_ratio:.0%}），拒绝覆盖基线。"
            )

    # Compute exact field-level diff.
    changes: list[GradeChange] = []
    for key in sorted(deduped_fetched.keys()):
        new_rec = deduped_fetched[key]
        old_rec = existing.get(key)
        if old_rec is None:
            changes.append(
                GradeChange(
                    account_id=account_id,
                    change_type=ChangeType.NEW,
                    grade=new_rec,
                )
            )
            continue

        field_diffs: list[FieldChange] = []
        for field_name, label in TRACKED_SCORE_FIELDS:
            old_val = getattr(old_rec, field_name)
            new_val = getattr(new_rec, field_name)
            if old_val != new_val:
                field_diffs.append(
                    FieldChange(
                        field_name=field_name,
                        label=label,
                        old_value=old_val,
                        new_value=new_val,
                    )
                )

        if field_diffs:
            changes.append(
                GradeChange(
                    account_id=account_id,
                    change_type=ChangeType.UPDATED,
                    grade=new_rec,
                    field_changes=tuple(field_diffs),
                )
            )

    return DiffOutcome(
        is_baseline_init=False,
        changes=tuple(changes),
        total_fetched=len(deduped_fetched),
        semesters_seen=semesters_seen,
    )
