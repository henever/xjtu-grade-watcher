"""SQLite-backed state store (WAL mode, atomic transactions, multi-account ready)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from ..models import ChangeType, FieldChange, GradeChange, GradeRecord, SyncState


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteStore:
    """Single-file SQLite store for grade snapshots, idempotent events, and sync state."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self._db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS grades (
                    account_id TEXT NOT NULL,
                    semester TEXT NOT NULL,
                    course_key TEXT NOT NULL,
                    course_code TEXT NOT NULL DEFAULT '',
                    course_seq TEXT NOT NULL DEFAULT '',
                    course_name TEXT NOT NULL,
                    total_score TEXT NOT NULL DEFAULT '',
                    final_score TEXT NOT NULL DEFAULT '',
                    regular_score TEXT NOT NULL DEFAULT '',
                    lab_score TEXT NOT NULL DEFAULT '',
                    credit TEXT NOT NULL DEFAULT '',
                    gpa TEXT NOT NULL DEFAULT '',
                    exam_type TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, semester, course_key)
                );

                CREATE INDEX IF NOT EXISTS idx_grades_account_semester
                    ON grades (account_id, semester);

                CREATE TABLE IF NOT EXISTS grade_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_key TEXT NOT NULL UNIQUE,
                    account_id TEXT NOT NULL,
                    semester TEXT NOT NULL,
                    course_key TEXT NOT NULL,
                    course_name TEXT NOT NULL,
                    change_type TEXT NOT NULL,
                    diff_json TEXT NOT NULL,
                    grade_json TEXT NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_grade_events_pending
                    ON grade_events (account_id, delivered);

                CREATE TABLE IF NOT EXISTS sync_state (
                    account_id TEXT PRIMARY KEY,
                    baseline_initialized INTEGER NOT NULL DEFAULT 0,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    circuit_open INTEGER NOT NULL DEFAULT 0,
                    last_success_at TEXT,
                    last_failure_at TEXT,
                    last_error TEXT,
                    next_retry_at TEXT,
                    last_alert_at TEXT,
                    last_heartbeat_date TEXT
                );
                """
            )

    def get_sync_state(self, account_id: str) -> SyncState:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sync_state WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if row is None:
                return SyncState(account_id=account_id)
            return SyncState(
                account_id=row["account_id"],
                baseline_initialized=bool(row["baseline_initialized"]),
                consecutive_failures=int(row["consecutive_failures"]),
                circuit_open=bool(row["circuit_open"]),
                last_success_at=row["last_success_at"],
                last_failure_at=row["last_failure_at"],
                last_error=row["last_error"],
                next_retry_at=row["next_retry_at"],
                last_alert_at=row["last_alert_at"],
                last_heartbeat_date=row["last_heartbeat_date"],
            )

    def save_sync_state(self, state: SyncState) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_state (
                    account_id, baseline_initialized, consecutive_failures, circuit_open,
                    last_success_at, last_failure_at, last_error, next_retry_at,
                    last_alert_at, last_heartbeat_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    baseline_initialized = excluded.baseline_initialized,
                    consecutive_failures = excluded.consecutive_failures,
                    circuit_open = excluded.circuit_open,
                    last_success_at = excluded.last_success_at,
                    last_failure_at = excluded.last_failure_at,
                    last_error = excluded.last_error,
                    next_retry_at = excluded.next_retry_at,
                    last_alert_at = excluded.last_alert_at,
                    last_heartbeat_date = excluded.last_heartbeat_date
                """,
                (
                    state.account_id,
                    int(state.baseline_initialized),
                    state.consecutive_failures,
                    int(state.circuit_open),
                    state.last_success_at,
                    state.last_failure_at,
                    state.last_error,
                    state.next_retry_at,
                    state.last_alert_at,
                    state.last_heartbeat_date,
                ),
            )

    def load_grades(
        self,
        account_id: str,
        *,
        semesters: Sequence[str] | None = None,
    ) -> dict[tuple[str, str], GradeRecord]:
        with self._connect() as conn:
            if semesters:
                placeholders = ",".join("?" for _ in semesters)
                rows = conn.execute(
                    f"SELECT * FROM grades WHERE account_id = ? AND semester IN ({placeholders})",
                    (account_id, *semesters),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM grades WHERE account_id = ?",
                    (account_id,),
                ).fetchall()

        result: dict[tuple[str, str], GradeRecord] = {}
        for row in rows:
            rec = GradeRecord(
                semester=row["semester"],
                course_name=row["course_name"],
                course_code=row["course_code"],
                course_seq=row["course_seq"],
                total_score=row["total_score"],
                final_score=row["final_score"],
                regular_score=row["regular_score"],
                lab_score=row["lab_score"],
                credit=row["credit"],
                gpa=row["gpa"],
                exam_type=row["exam_type"],
                status=row["status"],
            )
            result[(rec.semester, rec.course_key)] = rec
        return result

    def upsert_grades_and_record_events(
        self,
        account_id: str,
        grades: Sequence[GradeRecord],
        changes: Sequence[GradeChange],
        *,
        mark_baseline_initialized: bool = True,
    ) -> list[GradeChange]:
        """Atomically upsert grade snapshots and insert unseen idempotent events.

        Returns only the newly inserted (not previously seen) changes.
        """
        now = _utc_now_iso()
        newly_recorded: list[GradeChange] = []

        with self._connect() as conn:
            for rec in grades:
                conn.execute(
                    """
                    INSERT INTO grades (
                        account_id, semester, course_key, course_code, course_seq, course_name,
                        total_score, final_score, regular_score, lab_score, credit, gpa,
                        exam_type, status, content_hash, first_seen_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, semester, course_key) DO UPDATE SET
                        course_code = excluded.course_code,
                        course_seq = excluded.course_seq,
                        course_name = excluded.course_name,
                        total_score = excluded.total_score,
                        final_score = excluded.final_score,
                        regular_score = excluded.regular_score,
                        lab_score = excluded.lab_score,
                        credit = excluded.credit,
                        gpa = excluded.gpa,
                        exam_type = excluded.exam_type,
                        status = excluded.status,
                        content_hash = excluded.content_hash,
                        updated_at = excluded.updated_at
                    """,
                    (
                        account_id,
                        rec.semester,
                        rec.course_key,
                        rec.course_code,
                        rec.course_seq,
                        rec.course_name,
                        rec.total_score,
                        rec.final_score,
                        rec.regular_score,
                        rec.lab_score,
                        rec.credit,
                        rec.gpa,
                        rec.exam_type,
                        rec.status,
                        rec.content_hash(),
                        now,
                        now,
                    ),
                )

            for change in changes:
                diff_payload = [
                    {
                        "field_name": fc.field_name,
                        "label": fc.label,
                        "old_value": fc.old_value,
                        "new_value": fc.new_value,
                    }
                    for fc in change.field_changes
                ]
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO grade_events (
                        event_key, account_id, semester, course_key, course_name,
                        change_type, diff_json, grade_json, delivered, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        change.event_key,
                        account_id,
                        change.grade.semester,
                        change.grade.course_key,
                        change.grade.course_name,
                        change.change_type.value,
                        json.dumps(diff_payload, ensure_ascii=False),
                        json.dumps(change.grade.to_dict(), ensure_ascii=False),
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    newly_recorded.append(change)

            if mark_baseline_initialized:
                conn.execute(
                    """
                    INSERT INTO sync_state (account_id, baseline_initialized)
                    VALUES (?, 1)
                    ON CONFLICT(account_id) DO UPDATE SET baseline_initialized = 1
                    """,
                    (account_id,),
                )

        return newly_recorded

    def get_undelivered_events(self, account_id: str) -> list[GradeChange]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM grade_events
                WHERE account_id = ? AND delivered = 0
                ORDER BY id ASC
                """,
                (account_id,),
            ).fetchall()

        events: list[GradeChange] = []
        for row in rows:
            grade_dict = json.loads(row["grade_json"])
            diff_list = json.loads(row["diff_json"])
            field_changes = tuple(
                FieldChange(
                    field_name=item["field_name"],
                    label=item["label"],
                    old_value=item["old_value"],
                    new_value=item["new_value"],
                )
                for item in diff_list
            )
            events.append(
                GradeChange(
                    account_id=row["account_id"],
                    change_type=ChangeType(row["change_type"]),
                    grade=GradeRecord.from_dict(grade_dict),
                    field_changes=field_changes,
                )
            )
        return events

    def mark_events_delivered(self, event_keys: Sequence[str]) -> None:
        if not event_keys:
            return
        now = _utc_now_iso()
        placeholders = ",".join("?" for _ in event_keys)
        with self._connect() as conn:
            conn.execute(
                f"""
                UPDATE grade_events
                SET delivered = 1, delivered_at = ?
                WHERE event_key IN ({placeholders})
                """,
                (now, *event_keys),
            )

    def count_grades(self, account_id: str, *, semesters: Sequence[str] | None = None) -> int:
        with self._connect() as conn:
            if semesters:
                placeholders = ",".join("?" for _ in semesters)
                row = conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM grades WHERE account_id = ? AND semester IN ({placeholders})",
                    (account_id, *semesters),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM grades WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
            return int(row["cnt"]) if row else 0
