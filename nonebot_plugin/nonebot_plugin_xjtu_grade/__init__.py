"""Optional NoneBot2 companion plugin for XJTU Grade Watcher.

Provides interactive QQ commands on top of the standalone core library & SQLite DB:
- `/监控状态` (`/grade-status`): inspect watcher health, course count, and failure counters.
- `/成绩刷新` (`/grade-check`): trigger an immediate on-demand check and report changes directly.
- `/查成绩` (`/grades`): list stored grades from the local SQLite snapshot (respects MASK_SCORES).
- `/查绩点` (`/绩点`, `/均分`, `/gpa`): query credit-weighted average score & GPA for current & all semesters.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from nonebot import get_driver, get_plugin_config, on_command
from nonebot.adapters.onebot.v11 import Event
from nonebot.permission import SUPERUSER
from nonebot.plugin import PluginMetadata

from xjtu_grade_watcher.config import load_settings
from xjtu_grade_watcher.core.service import WatcherService
from xjtu_grade_watcher.core.stats import format_gpa_report
from xjtu_grade_watcher.fetchers.hybrid_fetcher import HybridEhallFetcher
from xjtu_grade_watcher.models import NotificationMessage
from xjtu_grade_watcher.notifiers.base import Notifier
from xjtu_grade_watcher.storage.sqlite_store import SQLiteStore

from .config import PluginConfig

__plugin_meta__ = PluginMetadata(
    name="XJTU 成绩监控助手",
    description="配合 xjtu-grade-watcher 使用的轻量 NoneBot2 插件，支持 QQ 内查状态、均分绩点与手动刷新。",
    usage="/监控状态 | /成绩刷新 | /查成绩 | /查绩点",
    config=PluginConfig,
)

plugin_config = get_plugin_config(PluginConfig)


class _CaptureNotifier(Notifier):
    """Captures outgoing notification messages so the QQ command can reply directly."""

    name = "nonebot-capture"

    def __init__(self) -> None:
        self.messages: list[NotificationMessage] = []

    def send(self, message: NotificationMessage) -> None:
        self.messages.append(message)


def _is_authorized(event: Event) -> bool:
    user_id = str(event.get_user_id())
    if plugin_config.xjtu_grade_allowed_users:
        return user_id in set(plugin_config.xjtu_grade_allowed_users)
    superusers = {str(u) for u in get_driver().config.superusers}
    return user_id in superusers


def _make_service() -> tuple[WatcherService, _CaptureNotifier]:
    settings = load_settings(plugin_config.env_path())
    settings.ensure_directories()
    store = SQLiteStore(settings.db_path)
    fetcher = HybridEhallFetcher(settings)
    capture = _CaptureNotifier()
    service = WatcherService(
        settings=settings,
        store=store,
        fetcher=fetcher,
        notifier=capture,
    )
    return service, capture


status_cmd = on_command("监控状态", aliases={"grade-status"}, priority=10, block=True)
refresh_cmd = on_command(
    "成绩刷新", aliases={"grade-check"}, permission=SUPERUSER, priority=10, block=True
)
grades_cmd = on_command("查成绩", aliases={"grades"}, priority=10, block=True)
gpa_cmd = on_command("查绩点", aliases={"绩点", "均分", "gpa"}, priority=10, block=True)


@status_cmd.handle()
async def _handle_status(event: Event) -> None:
    if not _is_authorized(event):
        await status_cmd.finish("无权限查看成绩监控状态。")
    service, _ = _make_service()
    summary = await asyncio.to_thread(service.get_status_summary)
    await status_cmd.finish(summary)


@refresh_cmd.handle()
async def _handle_refresh() -> None:
    await refresh_cmd.send("正在拉取 XJTU ehall 最新成绩，请稍候...")
    settings = load_settings(plugin_config.env_path())
    service, capture = _make_service()
    report = await asyncio.to_thread(service.check_once, ignore_backoff=True)
    if report.status in {"ok", "baseline_initialized"}:
        if capture.messages:
            reply = "\n\n".join(m.body for m in capture.messages)
            await refresh_cmd.finish(reply)
        await refresh_cmd.finish(
            f"刷新完成：学期 {settings.semester_scope} 当前已出分 {report.fetched_count} 门，"
            f"暂无新出分或成绩变动（引擎：{report.engine_used}）。"
        )
    await refresh_cmd.finish(f"刷新失败：{report.error or report.status}")


@grades_cmd.handle()
async def _handle_grades(event: Event) -> None:
    if not _is_authorized(event):
        await grades_cmd.finish("无权限查看个人成绩快照。")
    settings = load_settings(plugin_config.env_path())
    store = SQLiteStore(settings.db_path)
    records = await asyncio.to_thread(
        store.load_grades,
        settings.account_id,
        semesters=settings.explicit_semesters or None,
    )
    if not records:
        await grades_cmd.finish(
            f"当前监控学期（{settings.semester_scope}）暂未出分。发送 /成绩刷新 可立即向教务系统拉取检查。"
        )

    sorted_rows = sorted(records.values(), key=lambda r: (r.semester, r.course_name), reverse=True)
    lines = [f"XJTU 已收录成绩（共 {len(sorted_rows)} 门）："]
    for rec in sorted_rows[:25]:
        if settings.mask_scores:
            lines.append(f"• [{rec.semester}] {rec.course_name}（已隐藏分数）")
        else:
            bits = [f"总评 {rec.total_score or '-'}"]
            if rec.final_score:
                bits.append(f"期末 {rec.final_score}")
            if rec.regular_score:
                bits.append(f"平时 {rec.regular_score}")
            if rec.credit:
                bits.append(f"学分 {rec.credit}")
            if rec.gpa:
                bits.append(f"绩点 {rec.gpa}")
            lines.append(f"• [{rec.semester}] {rec.course_name}\n  {' | '.join(bits)}")
    if len(sorted_rows) > 25:
        lines.append(f"... 仅展示最近 25 门，共 {len(sorted_rows)} 门。")
    await grades_cmd.finish("\n".join(lines))


@gpa_cmd.handle()
async def _handle_gpa(event: Event) -> None:
    if not _is_authorized(event):
        await gpa_cmd.finish("无权限查看个人均分与绩点。")
    await gpa_cmd.send("正在实时计算本学期与全部学期的均分和绩点，请稍候...")
    settings = load_settings(plugin_config.env_path())
    all_settings = replace(settings, semester_scope="all")
    fetcher = HybridEhallFetcher(all_settings)
    try:
        result = await asyncio.to_thread(fetcher.fetch_grades)
    except Exception as exc:
        await gpa_cmd.finish(f"拉取全部学期成绩失败：{exc}")
    report = format_gpa_report(
        result.grades,
        semester_scope=settings.semester_scope,
        include_breakdown=True,
        mask_scores=settings.mask_scores,
    )
    await gpa_cmd.finish(report)
