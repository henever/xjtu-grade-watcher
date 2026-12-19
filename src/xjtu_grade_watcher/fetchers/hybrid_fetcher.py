"""Dual-engine grade fetcher coordinating pure HTTP polling + silent Playwright fallback."""

from __future__ import annotations

import logging

from ..config import Settings
from .base import (
    AuthenticationError,
    FetchResult,
    GradeFetcher,
    ManualInterventionRequiredError,
    SessionExpiredError,
)
from .cookie_store import CookieStore
from .http_fetcher import HttpEhallFetcher
from .parser import filter_grades_by_scope, parse_emap_grade_payload
from .playwright_auth import PlaywrightAuthProvider

logger = logging.getLogger(__name__)


class HybridEhallFetcher(GradeFetcher):
    """Orchestrates cookie reuse, pure-HTTP login, and silent headless Playwright fallback.

    Modes:
    - `http`: cookie+HTTP -> pure-HTTP relogin -> HTTP JSON (zero browser dependency).
    - `hybrid` (default): cookie+HTTP -> pure-HTTP relogin -> headless Playwright fallback -> HTTP JSON.
    - `playwright`: cookie+HTTP -> headless Playwright relogin -> HTTP JSON.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        cookie_store: CookieStore | None = None,
        http_fetcher: HttpEhallFetcher | None = None,
        playwright_auth: PlaywrightAuthProvider | None = None,
    ) -> None:
        self._settings = settings
        self._cookie_store = cookie_store or CookieStore(settings.cookies_dir, settings.account_id)
        self._http = http_fetcher or HttpEhallFetcher(settings, self._cookie_store)
        self._playwright = playwright_auth or PlaywrightAuthProvider(settings, self._cookie_store)

    def fetch_grades(self, *, force_relogin: bool = False) -> FetchResult:
        mode = self._settings.fetcher_mode

        if not force_relogin:
            try:
                return self._http.fetch_grades_with_cookies()
            except SessionExpiredError:
                logger.info("Saved session missing or expired; starting refresh (mode=%s).", mode)

        if mode == "http":
            self._http.login_and_save_cookies()
            return self._http.fetch_grades_with_cookies()

        if mode == "playwright":
            return self._refresh_with_playwright_and_fetch()

        # Default: hybrid (try pure HTTP login first, fall back to silent headless Playwright)
        try:
            self._http.login_and_save_cookies()
            return self._http.fetch_grades_with_cookies()
        except ManualInterventionRequiredError:
            raise
        except AuthenticationError as exc:
            logger.warning(
                "Pure-HTTP login could not complete (%s); falling back to headless Playwright.",
                exc,
            )
            return self._refresh_with_playwright_and_fetch()

    def _refresh_with_playwright_and_fetch(self) -> FetchResult:
        pw_result = self._playwright.refresh_session()
        if pw_result.intercepted_grade_payload is not None:
            all_records = parse_emap_grade_payload(pw_result.intercepted_grade_payload)
            filtered, active_sem = filter_grades_by_scope(
                all_records,
                semester_scope=self._settings.semester_scope,
            )
            return FetchResult(
                grades=tuple(filtered),
                engine_used="playwright-intercept",
                raw_count=len(all_records),
                active_semester=active_sem,
            )
        result = self._http.fetch_grades_with_cookies()
        return FetchResult(
            grades=result.grades,
            engine_used="hybrid-playwright+http",
            raw_count=result.raw_count,
            active_semester=result.active_semester,
        )
