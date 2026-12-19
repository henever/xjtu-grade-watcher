"""Domain models for grades, diffs, sync state, and notifications."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ChangeType(str, Enum):
    NEW = "new"
    UPDATED = "updated"


class NotificationKind(str, Enum):
    GRADE = "grade"
    ALERT = "alert"
    RECOVERY = "recovery"
    HEARTBEAT = "heartbeat"
    BASELINE = "baseline"


TRACKED_SCORE_FIELDS: tuple[tuple[str, str], ...] = (
    ("total_score", "总评"),
    ("final_score", "期末"),
    ("regular_score", "平时"),
    ("lab_score", "实验"),
    ("credit", "学分"),
    ("gpa", "绩点"),
    ("exam_type", "性质"),
    ("status", "状态"),
)


def _norm(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"none", "null"}:
        return ""
    return text


@dataclass(frozen=True)
class GradeRecord:
    """Normalized representation of a single course grade entry."""

    semester: str
    course_name: str
    course_code: str = ""
    course_seq: str = ""
    total_score: str = ""
    final_score: str = ""
    regular_score: str = ""
    lab_score: str = ""
    credit: str = ""
    gpa: str = ""
    exam_type: str = ""
    status: str = ""

    def __post_init__(self) -> None:
        for attr in (
            "semester",
            "course_name",
            "course_code",
            "course_seq",
            "total_score",
            "final_score",
            "regular_score",
            "lab_score",
            "credit",
            "gpa",
            "exam_type",
            "status",
        ):
            object.__setattr__(self, attr, _norm(getattr(self, attr)))

    @property
    def course_key(self) -> str:
        """Stable key within a semester for matching grades across polls."""
        if self.course_code:
            if self.course_seq:
                return f"{self.course_code}::{self.course_seq}"
            return f"{self.course_code}::{self.course_name}"
        return f"name::{self.course_name}"

    def tracked_values(self) -> dict[str, str]:
        return {field_name: getattr(self, field_name) for field_name, _ in TRACKED_SCORE_FIELDS}

    def content_hash(self) -> str:
        payload = json.dumps(self.tracked_values(), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, str]:
        return {
            "semester": self.semester,
            "course_key": self.course_key,
            "course_code": self.course_code,
            "course_seq": self.course_seq,
            "course_name": self.course_name,
            "total_score": self.total_score,
            "final_score": self.final_score,
            "regular_score": self.regular_score,
            "lab_score": self.lab_score,
            "credit": self.credit,
            "gpa": self.gpa,
            "exam_type": self.exam_type,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GradeRecord:
        return cls(
            semester=str(data.get("semester", "")),
            course_name=str(data.get("course_name", "")),
            course_code=str(data.get("course_code", "")),
            course_seq=str(data.get("course_seq", "")),
            total_score=str(data.get("total_score", "")),
            final_score=str(data.get("final_score", "")),
            regular_score=str(data.get("regular_score", "")),
            lab_score=str(data.get("lab_score", "")),
            credit=str(data.get("credit", "")),
            gpa=str(data.get("gpa", "")),
            exam_type=str(data.get("exam_type", "")),
            status=str(data.get("status", "")),
        )


@dataclass(frozen=True)
class FieldChange:
    field_name: str
    label: str
    old_value: str
    new_value: str


@dataclass(frozen=True)
class GradeChange:
    account_id: str
    change_type: ChangeType
    grade: GradeRecord
    field_changes: tuple[FieldChange, ...] = ()

    @property
    def event_key(self) -> str:
        raw = (
            f"{self.account_id}|{self.grade.semester}|{self.grade.course_key}|"
            f"{self.change_type.value}|{self.grade.content_hash()}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DiffOutcome:
    is_baseline_init: bool
    changes: tuple[GradeChange, ...] = ()
    total_fetched: int = 0
    semesters_seen: tuple[str, ...] = ()


@dataclass
class SyncState:
    account_id: str
    baseline_initialized: bool = False
    consecutive_failures: int = 0
    circuit_open: bool = False
    last_success_at: str | None = None
    last_failure_at: str | None = None
    last_error: str | None = None
    next_retry_at: str | None = None
    last_alert_at: str | None = None
    last_heartbeat_date: str | None = None


@dataclass(frozen=True)
class NotificationMessage:
    kind: NotificationKind
    title: str
    body: str
    metadata: dict[str, Any] = field(default_factory=dict)
