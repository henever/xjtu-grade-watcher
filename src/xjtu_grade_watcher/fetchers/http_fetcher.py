"""Pure-HTTP XJTU ehall fetcher supporting 2026 XJTU CAS RSA + MFA-detect + EMAP JSON."""

from __future__ import annotations

import http.cookiejar
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from ..config import Settings
from .base import (
    AuthenticationError,
    FetchResult,
    GradeFetcher,
    ManualInterventionRequiredError,
    ParseError,
    SessionExpiredError,
)
from .cookie_store import CookieStore
from .parser import filter_grades_by_scope, parse_emap_grade_payload
from .rsa_pkcs1 import rsa_encrypt_pkcs1v15_b64

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

LOGIN_HOST_HINTS = ("org.xjtu.edu.cn", "login.xjtu.edu.cn", "/cas/login", "openplatform", "amp-auth-adapter")


def _is_login_url(url: str) -> bool:
    lowered = url.lower()
    return any(hint in lowered for hint in LOGIN_HOST_HINTS)


def _detect_captcha_or_mfa_html(html: str) -> bool:
    lowered = html.lower()
    strong_markers = (
        "请输入图形验证码",
        "滑块验证",
        "请完成安全验证",
        "二次认证验证",
    )
    return any(marker in lowered for marker in strong_markers)


class _FormExtractor(HTMLParser):
    """Lightweight stdlib HTML form extractor (no bs4 required for fallback)."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "form":
            self._current = {
                "id": attr_map.get("id", ""),
                "action": attr_map.get("action", ""),
                "inputs": {},
            }
            self.forms.append(self._current)
        elif tag.lower() == "input" and self._current is not None:
            name = attr_map.get("name", "")
            inp_type = attr_map.get("type", "").lower()
            if not name or inp_type in {"submit", "button", "reset"}:
                return
            if inp_type == "checkbox" and "checked" not in attr_map:
                return
            self._current["inputs"][name] = attr_map.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form":
            self._current = None


@dataclass
class _SimpleResponse:
    status_code: int
    url: str
    text: str

    def json(self) -> Any:
        return json.loads(self.text)


class _HttpSession:
    """Thin session adapter backed by httpx when available, or stdlib urllib otherwise."""

    def __init__(self, timeout: float, initial_cookies: list[dict[str, Any]], default_host: str) -> None:
        self._timeout = timeout
        self._default_host = default_host
        self._httpx_client: Any = None
        self._jar: http.cookiejar.CookieJar | None = None
        self._opener: urllib.request.OpenerDirector | None = None

        try:
            import httpx

            self._httpx_client = httpx.Client(
                headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                },
                follow_redirects=True,
                timeout=timeout,
            )
            for item in initial_cookies:
                domain = item.get("domain") or default_host
                path = item.get("path") or "/"
                self._httpx_client.cookies.set(item["name"], item["value"], domain=domain, path=path)
        except ImportError:
            self._jar = http.cookiejar.CookieJar()
            for item in initial_cookies:
                domain = item.get("domain") or default_host
                path = item.get("path") or "/"
                cookie = http.cookiejar.Cookie(
                    version=0,
                    name=item["name"],
                    value=item["value"],
                    port=None,
                    port_specified=False,
                    domain=domain,
                    domain_specified=bool(domain),
                    domain_initial_dot=domain.startswith("."),
                    path=path,
                    path_specified=True,
                    secure=bool(item.get("secure", False)),
                    expires=item.get("expires"),
                    discard=item.get("expires") is None,
                    comment=None,
                    comment_url=None,
                    rest={},
                )
                self._jar.set_cookie(cookie)
            self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))

    def __enter__(self) -> _HttpSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._httpx_client is not None:
            self._httpx_client.close()

    def get(self, url: str, *, headers: dict[str, str] | None = None) -> _SimpleResponse:
        if self._httpx_client is not None:
            resp = self._httpx_client.get(url, headers=headers)
            return _SimpleResponse(status_code=resp.status_code, url=str(resp.url), text=resp.text)
        return self._urllib_request("GET", url, data=None, headers=headers)

    def post(
        self,
        url: str,
        *,
        data: dict[str, str],
        headers: dict[str, str] | None = None,
    ) -> _SimpleResponse:
        if self._httpx_client is not None:
            resp = self._httpx_client.post(url, data=data, headers=headers)
            return _SimpleResponse(status_code=resp.status_code, url=str(resp.url), text=resp.text)
        return self._urllib_request("POST", url, data=data, headers=headers)

    def post_json(
        self,
        url: str,
        *,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> _SimpleResponse:
        merged_headers = {"Content-Type": "application/json; charset=UTF-8"}
        if headers:
            merged_headers.update(headers)
        if self._httpx_client is not None:
            resp = self._httpx_client.post(url, json=payload, headers=merged_headers)
            return _SimpleResponse(status_code=resp.status_code, url=str(resp.url), text=resp.text)
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._urllib_request("POST", url, data=None, raw_body=raw_body, headers=merged_headers)

    def _urllib_request(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None,
        headers: dict[str, str] | None,
        raw_body: bytes | None = None,
    ) -> _SimpleResponse:
        assert self._opener is not None
        req_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if headers:
            req_headers.update(headers)
        if raw_body is not None:
            encoded: bytes | None = raw_body
        elif data is not None:
            encoded = urllib.parse.urlencode(data).encode("utf-8")
            if "Content-Type" not in req_headers:
                req_headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        else:
            encoded = None
        req = urllib.request.Request(url, data=encoded, headers=req_headers, method=method)
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return _SimpleResponse(status_code=resp.status, url=resp.geturl(), text=raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            return _SimpleResponse(status_code=exc.code, url=exc.geturl(), text=raw)

    def export_cookies(self) -> list[dict[str, Any]]:
        jar = self._httpx_client.cookies.jar if self._httpx_client is not None else self._jar
        if jar is None:
            return []
        exported: list[dict[str, Any]] = []
        for cookie in jar:
            exported.append(
                {
                    "name": cookie.name,
                    "value": cookie.value or "",
                    "domain": cookie.domain or "",
                    "path": cookie.path or "/",
                    "secure": bool(cookie.secure),
                    "httpOnly": False,
                    "expires": cookie.expires,
                }
            )
        return exported


class HttpEhallFetcher(GradeFetcher):
    """Fetches XJTU undergraduate grades purely over HTTP JSON (`xscjcx.do`)."""

    def __init__(self, settings: Settings, cookie_store: CookieStore) -> None:
        self._settings = settings
        self._cookie_store = cookie_store

    @property
    def grade_index_url(self) -> str:
        return f"{self._settings.ehall_base_url}/jwapp/sys/cjcx/*default/index.do"

    @property
    def app_config_url(self) -> str:
        return (
            f"{self._settings.ehall_base_url}/jwapp/sys/funauthapp/api/getAppConfig/"
            f"cjcx-{self._settings.ehall_grade_app_id}.do"
        )

    @property
    def grade_api_url(self) -> str:
        return f"{self._settings.ehall_base_url}/jwapp/sys/cjcx/modules/cjcx/xscjcx.do"

    @property
    def current_semester_api_url(self) -> str:
        return f"{self._settings.ehall_base_url}/jwapp/sys/cjcx/modules/cjcx/dqxnxq.do"

    @property
    def grade_referer_url(self) -> str:
        return self.grade_index_url

    def _open_session(
        self,
        *,
        load_cookies: bool = True,
        allowed_domains: tuple[str, ...] | None = None,
    ) -> _HttpSession:
        host = urlparse(self._settings.ehall_base_url).hostname or "ehall.xjtu.edu.cn"
        cookies = self._cookie_store.load() if load_cookies else []
        if allowed_domains is not None:
            cookies = [
                c
                for c in cookies
                if any(dom in str(c.get("domain") or "").lower() for dom in allowed_domains)
            ]
        return _HttpSession(self._settings.request_timeout_seconds, cookies, host)

    def fetch_grades_with_cookies(self) -> FetchResult:
        """Query EMAP JSON API directly using persisted cookies (zero browser usage)."""
        if not self._cookie_store.exists():
            raise SessionExpiredError("本地暂无持久化 Cookie，需要先登录建立会话。")

        with self._open_session(load_cookies=True) as session:
            payload = self._query_grade_json(session, allow_app_warmup=True)
            current_sem = self._query_current_semester(session)
            cookies = session.export_cookies()
            if cookies:
                self._cookie_store.save(cookies)

        all_records = parse_emap_grade_payload(payload)
        filtered, active_semester = filter_grades_by_scope(
            all_records,
            semester_scope=self._settings.semester_scope,
            reported_current_semester=current_sem,
        )
        return FetchResult(
            grades=tuple(filtered),
            engine_used="http",
            raw_count=len(all_records),
            active_semester=active_semester,
        )

    def _try_complete_sso_landing(self, session: _HttpSession, landing_url: str) -> bool:
        """If CAS TGC auto-SSO landed on ehall portal (e.g. `/new/index.html?browser=no`),
        enter `cjcx`, activate the student role, and persist refreshed cookies."""
        if _is_login_url(landing_url):
            return False
        if "jwapp/sys/cjcx" not in landing_url:
            app_resp = session.get(self.grade_index_url)
            if _is_login_url(app_resp.url) or "jwapp/sys/cjcx" not in app_resp.url:
                return False
        if not self._activate_cjcx_role(session):
            return False
        self._cookie_store.save(session.export_cookies())
        logger.info("Refreshed ehall session via existing CAS SSO without re-submitting password.")
        return True

    def _fetch_cas_login_page(
        self,
        session: _HttpSession,
    ) -> tuple[str, str, dict[str, Any] | None]:
        """Navigate to ehall login and return `(final_url, html, target_form)`."""
        for entry_url in (self.grade_index_url, f"{self._settings.ehall_base_url}/login"):
            resp = session.get(entry_url)
            if self._try_complete_sso_landing(session, resp.url):
                return resp.url, "", None
            extractor = _FormExtractor()
            extractor.feed(resp.text)
            target_form = next(
                (f for f in extractor.forms if f["id"] == "fm1"),
                next((f for f in extractor.forms if "execution" in f["inputs"]), None),
            )
            if target_form is not None or _detect_captcha_or_mfa_html(resp.text):
                return resp.url, resp.text, target_form
        return resp.url, resp.text, None

    def login_and_save_cookies(self) -> None:
        """Pure-HTTP login against live XJTU CAS (RSA `__RSA__` + `/cas/mfa/detect` + `#fm1`)."""
        if not self._settings.username or not self._settings.password:
            raise AuthenticationError("缺少 XJTU_USERNAME 或 XJTU_PASSWORD，无法登录。")

        fp_visitor_id = self._cookie_store.get_or_create_fp_visitor_id()
        # Keep CAS trust/TGC cookies (`login.xjtu.edu.cn` / `org.xjtu.edu.cn`) while dropping stale ehall app cookies
        with self._open_session(
            load_cookies=True,
            allowed_domains=("login.xjtu.edu.cn", "org.xjtu.edu.cn"),
        ) as session:
            final_url, html, target_form = self._fetch_cas_login_page(session)
            if target_form is None and html == "":
                # Completed cleanly via existing CAS SSO
                return

            if _detect_captcha_or_mfa_html(html):
                raise ManualInterventionRequiredError(
                    "统一身份认证页面触发验证码/滑块/二次认证，已停止自动重试。",
                    url=final_url,
                    html=html[:12000],
                )

            if target_form is None:
                raise AuthenticationError(
                    "HTTP 登录页未发现密码登录表单（#fm1），将交由无头 Playwright 兜底。",
                    url=final_url,
                    html=html[:12000],
                )

            password_to_send = self._encrypt_password_if_needed(session, final_url, html)

            # Call `/cas/mfa/detect` when present on XJTU CAS login page (note JS escapes `/` as `\/`)
            mfa_state = target_form["inputs"].get("mfaState", "")
            if "/cas/mfa/detect" in html or r"\/cas\/mfa\/detect" in html:
                mfa_data = self._call_mfa_detect(session, final_url, password_to_send, fp_visitor_id)
                if mfa_data.get("need") is True:
                    methods = [
                        label
                        for key, label in (
                            ("mfaTypeSecurePhone", "手机验证码"),
                            ("mfaTypeSecureEmail", "安全邮箱验证码"),
                            ("mfaTypeAppPush", "App推送"),
                            ("mfaTypeQrCode", "扫码"),
                        )
                        if mfa_data.get(key)
                    ]
                    method_hint = f"（可选：{'/'.join(methods)}）" if methods else ""
                    raise ManualInterventionRequiredError(
                        f"统一身份认证检测到新设备需要 MFA 二次验证{method_hint}，已停止自动重试以防锁号。"
                        "请运行 `xjtu-grade-watcher login-mfa` 完成一次验证码验证并信任设备。",
                        url=final_url,
                    )
                mfa_state = str(mfa_data.get("state") or "")

            self._submit_cas_form_and_save(
                session=session,
                final_url=final_url,
                target_form=target_form,
                password_to_send=password_to_send,
                mfa_state=mfa_state,
                fp_visitor_id=fp_visitor_id,
                trust_agent=True,
            )
            logger.info("Pure-HTTP XJTU CAS login succeeded and cookies persisted.")

    def start_mfa_login(self, *, method: str = "securephone") -> dict[str, Any]:
        """Begin interactive/2-step MFA login: send SMS/email code and persist pending state.

        Returns a dict describing either `{"completed": True}` (no MFA needed) or
        `{"completed": False, "method": ..., "target": ...}` when awaiting the 6-digit code.
        """
        if method not in {"securephone", "secureemail"}:
            raise ValueError("MFA method must be 'securephone' or 'secureemail'.")
        if not self._settings.username or not self._settings.password:
            raise AuthenticationError("缺少 XJTU_USERNAME 或 XJTU_PASSWORD，无法登录。")

        fp_visitor_id = self._cookie_store.get_or_create_fp_visitor_id()
        with self._open_session(
            load_cookies=True,
            allowed_domains=("login.xjtu.edu.cn", "org.xjtu.edu.cn"),
        ) as session:
            final_url, html, target_form = self._fetch_cas_login_page(session)
            if target_form is None and html == "":
                return {"completed": True, "message": "现有 CAS 会话仍有效，已自动续期无需重新验证。"}

            if target_form is None:
                raise AuthenticationError("登录页未发现 #fm1 密码表单。", url=final_url, html=html[:8000])

            password_to_send = self._encrypt_password_if_needed(session, final_url, html)
            mfa_data = self._call_mfa_detect(session, final_url, password_to_send, fp_visitor_id)
            mfa_state = str(mfa_data.get("state") or "")

            if not mfa_data.get("need"):
                self._submit_cas_form_and_save(
                    session=session,
                    final_url=final_url,
                    target_form=target_form,
                    password_to_send=password_to_send,
                    mfa_state=mfa_state,
                    fp_visitor_id=fp_visitor_id,
                    trust_agent=True,
                )
                return {"completed": True, "message": "无需 MFA，已直接完成登录。"}

            parsed = urlparse(final_url)
            init_url = f"{parsed.scheme}://{parsed.netloc}/cas/mfa/initByType/{method}?state={urllib.parse.quote(mfa_state)}"
            init_resp = session.get(
                init_url,
                headers={"Referer": final_url, "X-Requested-With": "XMLHttpRequest"},
            )
            init_json = init_resp.json()
            if not isinstance(init_json, dict) or str(init_json.get("code")) != "0":
                raise AuthenticationError(
                    f"初始化 MFA（{method}）失败：{init_resp.text[:300]}",
                    url=init_url,
                    response_text=init_resp.text[:1000],
                )
            init_data = init_json.get("data") or {}
            attest_url = str(init_data.get("attestServerUrl") or "").rstrip("/")
            gid = str(init_data.get("gid") or "")
            masked_target = str(
                init_data.get("securePhone") if method == "securephone" else init_data.get("secureEmail")
            )
            if not attest_url or not gid:
                raise AuthenticationError(
                    f"MFA 初始化未返回 attestServerUrl 或 gid：{init_resp.text[:300]}",
                    url=init_url,
                )

            send_url = f"{attest_url}/api/guard/{method}/send"
            send_resp = session.post_json(
                send_url,
                payload={"gid": gid},
                headers={"Referer": final_url, "Origin": f"{parsed.scheme}://{parsed.netloc}"},
            )
            send_json = send_resp.json()
            if not isinstance(send_json, dict) or str(send_json.get("code")) != "0":
                raise AuthenticationError(
                    f"发送 MFA 验证码失败：{send_resp.text[:300]}",
                    url=send_url,
                    response_text=send_resp.text[:1000],
                )

            # Persist pending MFA context so verify can run in a separate CLI invocation
            self._cookie_store.save_pending_mfa(
                {
                    "method": method,
                    "target": masked_target,
                    "attest_url": attest_url,
                    "gid": gid,
                    "final_url": final_url,
                    "target_form": target_form,
                    "password_to_send": password_to_send,
                    "mfa_state": mfa_state,
                    "fp_visitor_id": fp_visitor_id,
                    "cookies": session.export_cookies(),
                }
            )
            return {
                "completed": False,
                "method": method,
                "target": masked_target,
                "message": f"验证码已发送至 {masked_target}（方式：{method}）。",
            }

    def complete_mfa_login(self, *, code: str, trust_device: bool = True) -> None:
        """Verify the user-supplied MFA code, submit CAS login with trustAgent, and save cookies."""
        pending = self._cookie_store.load_pending_mfa()
        if not pending:
            raise AuthenticationError("未找到待验证的 MFA 会话，请先运行 `login-mfa --step send`。")

        method = str(pending["method"])
        attest_url = str(pending["attest_url"]).rstrip("/")
        gid = str(pending["gid"])
        final_url = str(pending["final_url"])
        parsed = urlparse(final_url)

        host = urlparse(self._settings.ehall_base_url).hostname or "ehall.xjtu.edu.cn"
        with _HttpSession(
            self._settings.request_timeout_seconds,
            pending.get("cookies") or [],
            host,
        ) as session:
            valid_url = f"{attest_url}/api/guard/{method}/valid"
            valid_resp = session.post_json(
                valid_url,
                payload={"gid": gid, "code": code.strip()},
                headers={"Referer": final_url, "Origin": f"{parsed.scheme}://{parsed.netloc}"},
            )
            try:
                valid_json = valid_resp.json()
            except ValueError as exc:
                raise AuthenticationError(
                    f"MFA 校验接口返回非 JSON（HTTP {valid_resp.status_code}）。",
                    url=valid_url,
                    response_text=valid_resp.text[:500],
                ) from exc

            status_val = (valid_json.get("data") or {}).get("status") if isinstance(valid_json, dict) else None
            if not isinstance(valid_json, dict) or str(valid_json.get("code")) != "0" or str(status_val) != "2":
                raise AuthenticationError(
                    f"MFA 验证码校验未通过：{valid_resp.text[:300]}",
                    url=valid_url,
                    response_text=valid_resp.text[:500],
                )

            self._submit_cas_form_and_save(
                session=session,
                final_url=final_url,
                target_form=pending["target_form"],
                password_to_send=str(pending["password_to_send"]),
                mfa_state=str(pending["mfa_state"]),
                fp_visitor_id=str(pending["fp_visitor_id"]),
                trust_agent=trust_device,
            )
            self._cookie_store.clear_pending_mfa()
            logger.info("MFA login completed (trust_device=%s) and cookies persisted.", trust_device)

    def _encrypt_password_if_needed(self, session: _HttpSession, final_url: str, html: str) -> str:
        if (
            "encryptEnabled = true" in html
            or "/cas/jwt/publicKey" in html
            or r"\/cas\/jwt\/publicKey" in html
        ):
            parsed = urlparse(final_url)
            pk_url = f"{parsed.scheme}://{parsed.netloc}/cas/jwt/publicKey"
            pk_resp = session.get(pk_url, headers={"Referer": final_url})
            if pk_resp.status_code != 200 or "BEGIN PUBLIC KEY" not in pk_resp.text:
                raise AuthenticationError(
                    f"获取统一认证 RSA 公钥失败（HTTP {pk_resp.status_code}）。",
                    url=pk_url,
                    response_text=pk_resp.text[:1000],
                )
            return "__RSA__" + rsa_encrypt_pkcs1v15_b64(pk_resp.text, self._settings.password)
        return self._settings.password

    def _call_mfa_detect(
        self,
        session: _HttpSession,
        final_url: str,
        password_to_send: str,
        fp_visitor_id: str,
    ) -> dict[str, Any]:
        parsed = urlparse(final_url)
        mfa_url = f"{parsed.scheme}://{parsed.netloc}/cas/mfa/detect"
        mfa_resp = session.post(
            mfa_url,
            data={
                "loginType": "passwordLogin",
                "username": self._settings.username,
                "password": password_to_send,
                "fpVisitorId": fp_visitor_id,
            },
            headers={"Referer": final_url, "X-Requested-With": "XMLHttpRequest"},
        )
        try:
            mfa_json = mfa_resp.json()
        except ValueError as exc:
            raise AuthenticationError(
                f"MFA 检测接口返回非 JSON（HTTP {mfa_resp.status_code}）。",
                url=mfa_url,
                response_text=mfa_resp.text[:1000],
            ) from exc

        if isinstance(mfa_json, dict) and str(mfa_json.get("code")) == "0":
            return dict(mfa_json.get("data") or {})
        msg = mfa_json.get("message") if isinstance(mfa_json, dict) else mfa_resp.text[:200]
        raise AuthenticationError(
            f"统一认证预检失败：{msg}",
            url=mfa_url,
            response_text=mfa_resp.text[:1000],
        )

    def _submit_cas_form_and_save(
        self,
        *,
        session: _HttpSession,
        final_url: str,
        target_form: dict[str, Any],
        password_to_send: str,
        mfa_state: str,
        fp_visitor_id: str,
        trust_agent: bool,
    ) -> None:
        form_data = dict(target_form["inputs"])
        # Drop empty checkbox fields (Spring WebFlow CAS rejects rememberMe="" with typeMismatch)
        if form_data.get("rememberMe", "") == "":
            form_data.pop("rememberMe", None)
        form_data["username"] = self._settings.username
        form_data["password"] = password_to_send
        form_data.setdefault("_eventId", "submit")
        form_data.setdefault("currentMenu", "1")
        form_data["fpVisitorId"] = fp_visitor_id
        form_data["trustAgent"] = "true" if trust_agent else ""
        if mfa_state:
            form_data["mfaState"] = mfa_state

        raw_action = (target_form.get("action") or "").strip()
        post_url = final_url if (not raw_action or raw_action == "login") else urljoin(final_url, raw_action)

        post_resp = session.post(post_url, data=form_data, headers={"Referer": final_url})
        post_final_url = post_resp.url
        post_html = post_resp.text

        if _detect_captcha_or_mfa_html(post_html):
            raise ManualInterventionRequiredError(
                "提交登录后触发验证码/滑块/MFA，已停止自动重试。",
                url=post_final_url,
                html=post_html[:12000],
            )

        if _is_login_url(post_final_url):
            err_hint = self._extract_cas_error_hint(post_html)
            raise AuthenticationError(
                f"纯 HTTP 登录后仍停留在认证页{f'（{err_hint}）' if err_hint else '（请检查账号密码或验证码）'}。",
                url=post_final_url,
                html=post_html[:12000],
            )

        app_resp = session.get(self.grade_index_url)
        if _is_login_url(app_resp.url):
            raise AuthenticationError(
                "登录后访问成绩应用仍被重定向至登录页。",
                url=app_resp.url,
                html=app_resp.text[:12000],
            )
        self._activate_cjcx_role(session)
        self._cookie_store.save(session.export_cookies())

    def _activate_cjcx_role(self, session: _HttpSession) -> bool:
        """Activate Wisedu EMAP cjcx app role via `getAppConfig` (and `changeAppRole` if needed)."""
        cfg_resp = session.get(
            self.app_config_url,
            headers={"Referer": self.grade_index_url, "X-Requested-With": "XMLHttpRequest"},
        )
        if cfg_resp.status_code != 200 or _is_login_url(cfg_resp.url):
            return False
        try:
            cfg = cfg_resp.json()
        except ValueError:
            return False
        if not isinstance(cfg, dict):
            return False
        header = cfg.get("HEADER") or (cfg.get("data") or {}).get("HEADER") or {}
        drop_menu = header.get("dropMenu") or []
        if isinstance(drop_menu, list) and drop_menu:
            active_item = next(
                (item for item in drop_menu if isinstance(item, dict) and item.get("active")),
                drop_menu[0],
            )
            role_id = str(active_item.get("id") or "") if isinstance(active_item, dict) else ""
            if role_id and not active_item.get("active"):
                session.post(
                    f"{self._settings.ehall_base_url}/jwapp/sys/funauthapp/api/changeAppRole/cjcx/{role_id}.do",
                    data={},
                    headers={"Referer": self.grade_index_url, "X-Requested-With": "XMLHttpRequest"},
                )
                session.post(
                    f"{self._settings.ehall_base_url}/jwapp/sys/jwpubapp/pub/setJwCommonAppRole.do",
                    data={"ROLEID": role_id},
                    headers={"Referer": self.grade_index_url, "X-Requested-With": "XMLHttpRequest"},
                )
        return True

    def fetch_grades(self, *, force_relogin: bool = False) -> FetchResult:
        if force_relogin:
            self.login_and_save_cookies()
            return self.fetch_grades_with_cookies()

        try:
            return self.fetch_grades_with_cookies()
        except SessionExpiredError:
            logger.info("Persisted session expired; attempting pure-HTTP relogin.")
            self.login_and_save_cookies()
            return self.fetch_grades_with_cookies()

    def _query_grade_json(
        self,
        session: _HttpSession,
        *,
        allow_app_warmup: bool,
    ) -> dict[str, Any]:
        payload = {
            "querySetting": json.dumps(
                [
                    {
                        "name": "SFYX",
                        "value": "1",
                        "linkOpt": "and",
                        "builder": "m_value_equal",
                    }
                ],
                ensure_ascii=False,
            ),
            "*order": "+XNXQDM,KCH,KXH",
            "pageSize": "500",
            "pageNumber": "1",
        }
        headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Referer": self.grade_referer_url,
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }

        resp = session.post(self.grade_api_url, data=payload, headers=headers)
        final_url = resp.url

        if resp.status_code in {401, 403} or _is_login_url(final_url):
            if allow_app_warmup:
                logger.debug("Grade API returned %s (%s); trying cjcx warmup & role activation.", resp.status_code, final_url)
                warmup = session.get(self.grade_index_url)
                if not _is_login_url(warmup.url):
                    self._activate_cjcx_role(session)
                    return self._query_grade_json(session, allow_app_warmup=False)
            raise SessionExpiredError(
                f"成绩接口未授权或重定向到登录页（HTTP {resp.status_code}）。",
                url=final_url,
                response_text=resp.text[:4000],
            )

        if resp.status_code != 200:
            raise ParseError(
                f"成绩接口返回异常状态码 HTTP {resp.status_code}。",
                url=final_url,
                response_text=resp.text[:4000],
            )

        try:
            data = resp.json()
        except ValueError as exc:
            if allow_app_warmup:
                warmup = session.get(self.grade_index_url)
                if not _is_login_url(warmup.url):
                    return self._query_grade_json(session, allow_app_warmup=False)
            raise SessionExpiredError(
                "成绩接口未返回 JSON（疑似会话失效返回了登录 HTML）。",
                url=final_url,
                html=resp.text[:8000],
            ) from exc

        if not isinstance(data, dict) or "datas" not in data:
            raise ParseError(
                "成绩接口返回的 JSON 缺少 datas 字段。",
                url=final_url,
                response_text=resp.text[:4000],
            )
        return data

    def _query_current_semester(self, session: _HttpSession) -> str:
        """Best-effort query for the portal's active semester code (`XNXQDM`)."""
        try:
            resp = session.post(
                self.current_semester_api_url,
                data={},
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": self.grade_referer_url,
                },
            )
            if resp.status_code != 200:
                return ""
            data = resp.json()
            rows = data.get("datas", {}).get("dqxnxq", {}).get("rows", [])
            if rows and isinstance(rows[0], dict):
                return str(rows[0].get("DM") or rows[0].get("XNXQDM") or "").strip()
        except Exception:
            logger.debug("Could not query dqxnxq.do; will infer latest semester from grade rows.")
        return ""

    @staticmethod
    def _extract_cas_error_hint(html: str) -> str:
        match = re.search(r"loginError1[^>]*>\s*([^<]{2,120})", html)
        if match:
            return match.group(1).strip()
        match2 = re.search(r"用户名或密码错误|验证码错误|账号已锁定", html)
        if match2:
            return match2.group(0)
        return ""
