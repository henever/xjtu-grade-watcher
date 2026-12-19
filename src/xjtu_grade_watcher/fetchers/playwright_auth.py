"""Optional silent headless Playwright session refresher for XJTU ehall.

Always runs with `headless=True` so no browser window is ever opened.
Only invoked when persisted cookies are missing/expired and pure HTTP login cannot
handle frontend encryption or login page changes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..config import Settings
from .base import (
    AuthenticationError,
    ManualInterventionRequiredError,
)
from .cookie_store import CookieStore

logger = logging.getLogger(__name__)

USERNAME_SELECTORS = (
    "#fm1Input input[type='text']",
    "#fm1Input input.el-input__inner",
    "#form1 input[type='text']",
    "input[name='username']:visible",
    "input.username",
    "input[placeholder*='学号']",
    "input[placeholder*='账号']",
    "input[placeholder*='NetID']",
)

PASSWORD_SELECTORS = (
    "#fm1Input input[type='password']",
    "#form1 input[type='password']",
    "input[name='password']:visible",
    "input[type='password']",
)

SUBMIT_SELECTORS = (
    "#account_login",
    "button[type='submit']",
    "input[type='submit']",
    ".login-btn",
    "button:has-text('登录')",
)

CAPTCHA_DOM_HINTS = (
    "动态口令",
    "短信验证码",
    "二次认证",
    "滑块验证",
    "请完成安全验证",
    "请输入验证码",
)


@dataclass(frozen=True)
class PlaywrightLoginResult:
    cookie_count: int
    intercepted_grade_payload: dict[str, Any] | None = None


class PlaywrightAuthProvider:
    """Headless-only Playwright login helper that refreshes cookies and closes immediately."""

    def __init__(self, settings: Settings, cookie_store: CookieStore) -> None:
        self._settings = settings
        self._cookie_store = cookie_store

    @property
    def app_show_url(self) -> str:
        return f"{self._settings.ehall_base_url}/jwapp/sys/cjcx/*default/index.do"

    def refresh_session(self) -> PlaywrightLoginResult:
        """Silently authenticate via headless Chromium, persist cookies, and close browser."""
        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise AuthenticationError(
                "未安装 playwright 可选依赖（运行 `pip install 'xjtu-grade-watcher[playwright]' && "
                "playwright install chromium`），或将 FETCHER_MODE 设为 http 并导入 Cookie。"
            ) from exc

        if not self._settings.username or not self._settings.password:
            raise AuthenticationError("缺少 XJTU_USERNAME 或 XJTU_PASSWORD，无法通过 Playwright 登录。")

        intercepted_payload: dict[str, Any] | None = None

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                locale="zh-CN",
            )
            page = context.new_page()
            page.set_default_timeout(self._settings.playwright_timeout_ms)

            def _capture_grade_response(response: Any) -> None:
                nonlocal intercepted_payload
                if intercepted_payload is not None:
                    return
                url = str(response.url)
                if "xscjcx.do" in url or "dqxqcjcx.do" in url:
                    try:
                        data = response.json()
                        if isinstance(data, dict) and "datas" in data:
                            intercepted_payload = data
                    except Exception:
                        pass

            page.on("response", _capture_grade_response)

            try:
                logger.info("Launching silent headless Chromium to refresh ehall session.")
                page.goto(self.app_show_url, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)

                if "jwapp/sys/cjcx" not in page.url:
                    self._check_for_manual_challenge(page)
                    self._fill_and_submit_login(page)
                    page.wait_for_url(
                        lambda url: "jwapp/sys/cjcx" in url or "ehall.xjtu.edu.cn" in url,
                        timeout=self._settings.playwright_timeout_ms,
                    )
                    page.wait_for_timeout(2000)

                # Ensure we land on the cjcx app so app-level cookies are fully issued
                if "jwapp/sys/cjcx" not in page.url:
                    page.goto(self.app_show_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)

                if any(
                    marker in page.url.lower()
                    for marker in ("org.xjtu.edu.cn", "login.xjtu.edu.cn", "/cas/login")
                ):
                    self._check_for_manual_challenge(page)
                    raise AuthenticationError(
                        "无头 Playwright 登录后仍停留在统一认证页面（请检查账号密码或登录页改版）。",
                        url=page.url,
                        html=page.content()[:12000],
                        screenshot_bytes=page.screenshot(full_page=True),
                    )

                cookies = context.cookies()
                self._cookie_store.save(cookies)
                logger.info("Headless Playwright refreshed %d cookies and closed browser.", len(cookies))
                return PlaywrightLoginResult(
                    cookie_count=len(cookies),
                    intercepted_grade_payload=intercepted_payload,
                )

            except ManualInterventionRequiredError:
                raise
            except AuthenticationError:
                raise
            except PlaywrightTimeoutError as exc:
                screenshot: bytes | None = None
                html: str | None = None
                try:
                    screenshot = page.screenshot(full_page=True)
                    html = page.content()[:12000]
                except Exception:
                    pass
                raise AuthenticationError(
                    f"无头 Playwright 登录超时：{exc}",
                    url=page.url,
                    html=html,
                    screenshot_bytes=screenshot,
                ) from exc
            except Exception as exc:
                screenshot = None
                html = None
                try:
                    screenshot = page.screenshot(full_page=True)
                    html = page.content()[:12000]
                except Exception:
                    pass
                raise AuthenticationError(
                    f"无头 Playwright 登录异常：{exc}",
                    url=page.url,
                    html=html,
                    screenshot_bytes=screenshot,
                ) from exc
            finally:
                context.close()
                browser.close()

    def _fill_and_submit_login(self, page: Any) -> None:
        user_locator = self._first_visible(page, USERNAME_SELECTORS)
        pwd_locator = self._first_visible(page, PASSWORD_SELECTORS)

        if user_locator is None or pwd_locator is None:
            raise AuthenticationError(
                "登录页面未找到用户名或密码输入框（页面可能已改版）。",
                url=page.url,
                html=page.content()[:12000],
                screenshot_bytes=page.screenshot(full_page=True),
            )

        user_locator.fill(self._settings.username)
        pwd_locator.fill(self._settings.password)

        submit_locator = self._first_visible(page, SUBMIT_SELECTORS)
        if submit_locator is not None:
            submit_locator.click()
        else:
            pwd_locator.press("Enter")

    @staticmethod
    def _first_visible(page: Any, selectors: tuple[str, ...]) -> Any:
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                if locator.count() > 0 and locator.is_visible():
                    return locator
            except Exception:
                continue
        return None

    @staticmethod
    def _check_for_manual_challenge(page: Any) -> None:
        try:
            body_text = page.inner_text("body")
        except Exception:
            body_text = ""
        if any(hint in body_text for hint in CAPTCHA_DOM_HINTS):
            screenshot: bytes | None = None
            html: str | None = None
            try:
                screenshot = page.screenshot(full_page=True)
                html = page.content()[:12000]
            except Exception:
                pass
            raise ManualInterventionRequiredError(
                "统一认证页面出现验证码/滑块/MFA 二次认证，已暂停自动重试以防锁号。",
                url=page.url,
                html=html,
                screenshot_bytes=screenshot,
            )
