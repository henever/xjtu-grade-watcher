"""Command-line interface for xjtu-grade-watcher."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import Settings, load_settings
from .core.service import WatcherService
from .core.stats import format_gpa_report
from .fetchers.cookie_store import CookieStore
from .fetchers.http_fetcher import HttpEhallFetcher
from .fetchers.hybrid_fetcher import HybridEhallFetcher
from .logging_setup import configure_logging
from .models import NotificationKind, NotificationMessage
from .notifiers.console import ConsoleNotifier
from .notifiers.factory import build_notifier
from .scheduler import WatcherDaemon
from .storage.sqlite_store import SQLiteStore


def _build_service(settings: Settings, *, dry_run: bool = False) -> WatcherService:
    settings.ensure_directories()
    store = SQLiteStore(settings.db_path)
    fetcher = HybridEhallFetcher(settings)
    notifier = ConsoleNotifier() if dry_run else build_notifier(settings)
    return WatcherService(
        settings=settings,
        store=store,
        fetcher=fetcher,
        notifier=notifier,
    )


def _cmd_run(settings: Settings, _args: argparse.Namespace) -> int:
    settings.validate(require_credentials=True)
    configure_logging(settings)
    service = _build_service(settings)
    daemon = WatcherDaemon(settings=settings, service=service)
    daemon.run_forever()
    return 0


def _cmd_check_once(settings: Settings, args: argparse.Namespace) -> int:
    settings.validate(require_credentials=True)
    configure_logging(settings)
    service = _build_service(settings, dry_run=args.dry_run)
    report = service.check_once(
        force_relogin=args.force_relogin,
        ignore_backoff=args.ignore_backoff,
    )
    print(
        f"status={report.status} fetched={report.fetched_count} "
        f"changes={report.new_or_updated_count} delivered={report.delivered_count} "
        f"engine={report.engine_used or '-'}"
    )
    if report.error:
        print(f"error={report.error}", file=sys.stderr)
    return 0 if report.status in {"ok", "baseline_initialized", "skipped_backoff"} else 1


def _cmd_init_baseline(settings: Settings, args: argparse.Namespace) -> int:
    settings.validate(require_credentials=True)
    configure_logging(settings)
    service = _build_service(settings, dry_run=args.dry_run)
    report = service.check_once(
        force_relogin=args.force_relogin,
        ignore_backoff=True,
        notify_baseline=not args.no_notify,
    )
    print(
        f"status={report.status} fetched={report.fetched_count} engine={report.engine_used or '-'}"
    )
    if report.error:
        print(f"error={report.error}", file=sys.stderr)
        return 1
    return 0


def _cmd_status(settings: Settings, _args: argparse.Namespace) -> int:
    settings.validate(require_credentials=False)
    service = _build_service(settings, dry_run=True)
    print(service.get_status_summary())
    return 0


def _cmd_test_notify(settings: Settings, args: argparse.Namespace) -> int:
    settings.validate(require_credentials=False)
    configure_logging(settings)
    notifier = build_notifier(settings)
    kind = NotificationKind.ALERT if args.kind == "alert" else NotificationKind.GRADE
    title = (
        "XJTU 成绩监控测试告警" if kind == NotificationKind.ALERT else "XJTU 成绩监控测试推送"
    )
    body = (
        f"{title}\n如果你在 QQ 中收到这条消息，说明 OneBot/NoneBot 推送链路配置成功。"
    )
    notifier.send(NotificationMessage(kind=kind, title=title, body=body))
    print(f"Test notification ({kind.value}) sent successfully.")
    return 0


def _cmd_import_cookies(settings: Settings, args: argparse.Namespace) -> int:
    settings.validate(require_credentials=False)
    settings.ensure_directories()
    cookie_header = args.cookie
    if not cookie_header:
        print("请粘贴浏览器中的 Cookie 请求头内容，回车后按 Ctrl-D 结束：", file=sys.stderr)
        cookie_header = sys.stdin.read().strip()
    store = CookieStore(settings.cookies_dir, settings.account_id)
    count = store.import_cookie_header(cookie_header, domain=args.domain)
    print(f"已导入 {count} 条 Cookie 到 {store.path} (chmod 600)。")
    return 0


def _cmd_login_mfa(settings: Settings, args: argparse.Namespace) -> int:
    """Complete XJTU CAS MFA (SMS/email) purely over HTTP and persist trusted device cookies."""
    settings.validate(require_credentials=True)
    configure_logging(settings)
    store = CookieStore(settings.cookies_dir, settings.account_id)
    fetcher = HttpEhallFetcher(settings, store)
    trust_device = not args.no_trust

    if args.step == "verify":
        if not args.code:
            print("错误：--step verify 必须提供 --code <验证码>", file=sys.stderr)
            return 2
        fetcher.complete_mfa_login(code=args.code, trust_device=trust_device)
        print("MFA 验证通过，已保存受信任设备 Cookie！")
        return 0

    result = fetcher.start_mfa_login(method=args.method)
    print(result["message"])
    if result.get("completed"):
        return 0

    if args.step == "send":
        print("请收到验证码后执行：xjtu-grade-watcher login-mfa --step verify --code <验证码>")
        return 0

    code = input("请输入收到的验证码：").strip()
    if not code:
        print("未输入验证码，已取消。", file=sys.stderr)
        return 1
    fetcher.complete_mfa_login(code=code, trust_device=trust_device)
    print("MFA 验证通过，已保存受信任设备 Cookie！")
    return 0


def _cmd_gpa(settings: Settings, args: argparse.Namespace) -> int:
    """Compute credit-weighted average score and GPA for current and all semesters."""
    from dataclasses import replace

    target_scope = args.semester or settings.semester_scope
    if args.offline:
        settings.validate(require_credentials=False)
        store = SQLiteStore(settings.db_path)
        all_records = list(store.load_grades(settings.account_id).values())
    else:
        settings.validate(require_credentials=True)
        configure_logging(settings)
        all_settings = replace(settings, semester_scope="all")
        fetcher = HybridEhallFetcher(all_settings)
        result = fetcher.fetch_grades(force_relogin=args.force_relogin)
        all_records = list(result.grades)

    print(
        format_gpa_report(
            all_records,
            semester_scope=target_scope,
            include_breakdown=not args.no_breakdown,
            mask_scores=settings.mask_scores,
        )
    )
    return 0


def _cmd_list_grades(settings: Settings, args: argparse.Namespace) -> int:
    """Fetch grades live (without mutating baseline) and print them for quick verification."""
    if args.semester:
        from dataclasses import replace

        settings = replace(settings, semester_scope=args.semester)
    settings.validate(require_credentials=True)
    configure_logging(settings)
    fetcher = HybridEhallFetcher(settings)
    result = fetcher.fetch_grades(force_relogin=args.force_relogin)
    print(
        f"拉取成功（引擎：{result.engine_used}，总原始条数：{result.raw_count}，"
        f"筛选后：{len(result.grades)} 门，当前匹配学期：{result.active_semester or '全部'}）\n"
    )
    for rec in sorted(result.grades, key=lambda r: (r.semester, r.course_name)):
        if settings.mask_scores:
            print(f"- [{rec.semester}] {rec.course_name}（已脱敏）")
        else:
            print(
                f"- [{rec.semester}] {rec.course_name} | 总评: {rec.total_score or '-'} "
                f"| 期末: {rec.final_score or '-'} | 平时: {rec.regular_score or '-'} "
                f"| 学分: {rec.credit or '-'} | 绩点: {rec.gpa or '-'}"
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xjtu-grade-watcher",
        description="XJTU ehall grade watcher with dual-engine fetching and OneBot/NoneBot QQ alerts.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Path to .env file (default: ./.env if present).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="Run the long-lived APScheduler daemon.")

    p_check = sub.add_parser("check-once", help="Run a single grade check immediately.")
    p_check.add_argument("--force-relogin", action="store_true", help="Ignore cached cookies and relogin.")
    p_check.add_argument("--ignore-backoff", action="store_true", help="Run even if circuit breaker backoff is active.")
    p_check.add_argument("--dry-run", action="store_true", help="Print notifications to console instead of sending.")

    p_init = sub.add_parser("init-baseline", help="Silently initialize local SQLite baseline.")
    p_init.add_argument("--force-relogin", action="store_true")
    p_init.add_argument("--no-notify", action="store_true", help="Do not send the 'baseline ready' notification.")
    p_init.add_argument("--dry-run", action="store_true")

    sub.add_parser("status", help="Show local SQLite watcher state and health summary.")

    p_test = sub.add_parser("test-notify", help="Send a test notification through configured notifiers.")
    p_test.add_argument("--kind", choices=("grade", "alert"), default="grade")

    p_cookie = sub.add_parser("import-cookies", help="Import browser Cookie header as fallback session.")
    p_cookie.add_argument("--cookie", default="", help="Raw `Cookie:` header string (or read from stdin).")
    p_cookie.add_argument("--domain", default="ehall.xjtu.edu.cn")

    p_mfa = sub.add_parser("login-mfa", help="Complete XJTU CAS SMS/email MFA purely over HTTP and trust this device.")
    p_mfa.add_argument("--method", choices=("securephone", "secureemail"), default="securephone")
    p_mfa.add_argument("--step", choices=("interactive", "send", "verify"), default="interactive")
    p_mfa.add_argument("--code", default="", help="Verification code (used with --step verify).")
    p_mfa.add_argument("--no-trust", action="store_true", help="Do not mark this device as trusted.")

    p_gpa = sub.add_parser("gpa", help="Show credit-weighted average score & GPA (current semester + all semesters).")
    p_gpa.add_argument(
        "--semester",
        default="",
        help="Target semester label (default: SEMESTER_SCOPE from .env).",
    )
    p_gpa.add_argument("--offline", action="store_true", help="Compute from local SQLite records without querying ehall.")
    p_gpa.add_argument("--no-breakdown", action="store_true", help="Omit per-semester breakdown.")
    p_gpa.add_argument("--force-relogin", action="store_true")

    p_list = sub.add_parser("list-grades", help="Fetch and display grades live without touching SQLite baseline.")
    p_list.add_argument(
        "--semester",
        default="",
        help="Override SEMESTER_SCOPE (e.g. 'all', 'current', or '2025-2026-2').",
    )
    p_list.add_argument("--force-relogin", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = load_settings(args.env_file)

    handlers = {
        "run": _cmd_run,
        "check-once": _cmd_check_once,
        "init-baseline": _cmd_init_baseline,
        "status": _cmd_status,
        "test-notify": _cmd_test_notify,
        "import-cookies": _cmd_import_cookies,
        "login-mfa": _cmd_login_mfa,
        "gpa": _cmd_gpa,
        "list-grades": _cmd_list_grades,
    }
    return handlers[args.command](settings, args)


if __name__ == "__main__":
    raise SystemExit(main())
