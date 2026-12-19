"""Abstract Notifier interface and message formatters with score privacy masking."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

from ..models import ChangeType, GradeChange, NotificationKind, NotificationMessage


class NotifierError(RuntimeError):
    """Raised when a notification channel fails to deliver a message."""


class Notifier(ABC):
    """Base class for all notification channels."""

    name: str = "base"

    @abstractmethod
    def send(self, message: NotificationMessage) -> None:
        """Deliver a notification message, raising NotifierError on failure."""


def format_grade_changes_message(
    changes: Sequence[GradeChange],
    *,
    mask_scores: bool = False,
    account_id: str = "default",
) -> NotificationMessage:
    """Format new/updated grades into a readable notification with optional privacy masking."""
    new_count = sum(1 for c in changes if c.change_type == ChangeType.NEW)
    upd_count = sum(1 for c in changes if c.change_type == ChangeType.UPDATED)

    parts: list[str] = []
    if new_count:
        parts.append(f"新出分 {new_count} 门")
    if upd_count:
        parts.append(f"更新 {upd_count} 门")
    summary = "，".join(parts) or f"变更 {len(changes)} 门"

    account_tag = f"[{account_id}] " if account_id and account_id != "default" else ""
    title = f"{account_tag}XJTU 成绩变动提醒（{summary}）"

    lines: list[str] = [title, ""]
    for change in changes:
        g = change.grade
        sem_suffix = f"（{g.semester}）" if g.semester else ""
        if change.change_type == ChangeType.NEW:
            if mask_scores:
                lines.append(f"• 【新出分】《{g.course_name}》{sem_suffix} 已出分，请前往 ehall 查看。")
            else:
                detail_bits: list[str] = []
                if g.total_score:
                    detail_bits.append(f"总评 {g.total_score}")
                if g.final_score:
                    detail_bits.append(f"期末 {g.final_score}")
                if g.regular_score:
                    detail_bits.append(f"平时 {g.regular_score}")
                if g.lab_score:
                    detail_bits.append(f"实验 {g.lab_score}")
                if g.credit:
                    detail_bits.append(f"学分 {g.credit}")
                if g.gpa:
                    detail_bits.append(f"绩点 {g.gpa}")
                if g.exam_type:
                    detail_bits.append(g.exam_type)
                detail_str = " | ".join(detail_bits) if detail_bits else "暂无明细"
                lines.append(f"• 【新出分】《{g.course_name}》{sem_suffix}")
                lines.append(f"  {detail_str}")
        else:
            if mask_scores:
                labels = "、".join(fc.label for fc in change.field_changes) or "成绩项"
                lines.append(
                    f"• 【成绩更新】《{g.course_name}》{sem_suffix} 的{labels}有变动，请前往 ehall 查看。"
                )
            else:
                diff_bits = [
                    f"{fc.label}: {fc.old_value or '空'} -> {fc.new_value or '空'}"
                    for fc in change.field_changes
                ]
                lines.append(f"• 【成绩更新】《{g.course_name}》{sem_suffix}")
                lines.append(f"  {'; '.join(diff_bits)}")

    return NotificationMessage(
        kind=NotificationKind.GRADE,
        title=title,
        body="\n".join(lines),
        metadata={
            "account_id": account_id,
            "new_count": new_count,
            "updated_count": upd_count,
            "masked": mask_scores,
        },
    )


def format_alert_message(
    *,
    reason: str,
    consecutive_failures: int,
    backoff_minutes: int,
    manual_intervention: bool = False,
    account_id: str = "default",
) -> NotificationMessage:
    account_tag = f"[{account_id}] " if account_id and account_id != "default" else ""
    if manual_intervention:
        title = f"{account_tag}XJTU 成绩监控告警：需要人工处理（验证码/MFA）"
        hint = "检测到统一身份认证触发验证码/滑块/二次认证，已暂停高频重试以防锁号，请手动登录或使用 import-cookies 刷新会话。"
    else:
        title = f"{account_tag}XJTU 成绩监控告警：连续失败 {consecutive_failures} 次"
        hint = f"已进入退避模式（每 {backoff_minutes} 分钟重试一次），恢复后将自动通知。"

    body = "\n".join(
        [
            title,
            f"原因：{reason}",
            hint,
        ]
    )
    return NotificationMessage(
        kind=NotificationKind.ALERT,
        title=title,
        body=body,
        metadata={
            "account_id": account_id,
            "consecutive_failures": consecutive_failures,
            "manual_intervention": manual_intervention,
        },
    )


def format_recovery_message(
    *,
    previous_failures: int,
    account_id: str = "default",
) -> NotificationMessage:
    account_tag = f"[{account_id}] " if account_id and account_id != "default" else ""
    title = f"{account_tag}XJTU 成绩监控已恢复正常"
    body = f"{title}\n此前连续失败 {previous_failures} 次，现已重新拉取成功并退出退避模式。"
    return NotificationMessage(
        kind=NotificationKind.RECOVERY,
        title=title,
        body=body,
        metadata={"account_id": account_id, "previous_failures": previous_failures},
    )


def format_baseline_message(
    *,
    total_courses: int,
    semesters: Sequence[str],
    account_id: str = "default",
) -> NotificationMessage:
    account_tag = f"[{account_id}] " if account_id and account_id != "default" else ""
    sem_text = "、".join(semesters) if semesters else "当前范围"
    title = f"{account_tag}XJTU 成绩监控已就绪"
    body = (
        f"{title}\n"
        f"首次运行已静默建基线，共收录 {total_courses} 门课程（学期：{sem_text}）。\n"
        f"后续出现新出分或成绩变更时将第一时间推送。"
    )
    return NotificationMessage(
        kind=NotificationKind.BASELINE,
        title=title,
        body=body,
        metadata={"account_id": account_id, "total_courses": total_courses},
    )


def format_heartbeat_message(
    *,
    total_courses: int,
    last_success_at: str | None,
    profile: str,
    account_id: str = "default",
) -> NotificationMessage:
    account_tag = f"[{account_id}] " if account_id and account_id != "default" else ""
    title = f"{account_tag}XJTU 成绩监控每日心跳"
    body = (
        f"{title}\n"
        f"运行状态：正常（档位：{profile}）\n"
        f"当前监控收录：{total_courses} 门课程\n"
        f"最近成功同步：{last_success_at or '暂无'}"
    )
    return NotificationMessage(
        kind=NotificationKind.HEARTBEAT,
        title=title,
        body=body,
        metadata={"account_id": account_id, "total_courses": total_courses},
    )
