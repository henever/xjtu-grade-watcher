"""OneBot v11 HTTP notifier (compatible with NapCatQQ / Lagrange.OneBot / LLOneBot / NoneBot)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ..config import Settings
from ..models import NotificationKind, NotificationMessage
from .base import Notifier, NotifierError

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


class OneBotNotifier(Notifier):
    """Sends messages to QQ private chats or groups via OneBot v11 HTTP API.

    Supports separate target routing for `GRADE` notifications vs `ALERT/RECOVERY/HEARTBEAT`.
    """

    name = "onebot"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._external_client = client

    def _resolve_target(self, kind: NotificationKind) -> tuple[str, int]:
        if kind == NotificationKind.GRADE:
            target_type = self._settings.onebot_grade_target_type
            target_id_str = self._settings.onebot_grade_target_id
        else:
            target_type = self._settings.effective_alert_target_type
            target_id_str = self._settings.effective_alert_target_id

        if target_type not in {"private", "group"}:
            raise NotifierError(
                f"ONEBOT target_type must be 'private' or 'group', got {target_type!r}"
            )
        if not target_id_str:
            raise NotifierError("ONEBOT_GRADE_TARGET_ID is not configured.")
        try:
            target_id = int(target_id_str)
        except ValueError as exc:
            raise NotifierError(f"Invalid OneBot numeric target ID: {target_id_str!r}") from exc
        return target_type, target_id

    def build_request(self, message: NotificationMessage) -> tuple[str, dict[str, Any], dict[str, str]]:
        target_type, target_id = self._resolve_target(message.kind)
        if target_type == "private":
            endpoint = f"{self._settings.onebot_http_url}/send_private_msg"
            payload: dict[str, Any] = {"user_id": target_id, "message": message.body}
        else:
            endpoint = f"{self._settings.onebot_http_url}/send_group_msg"
            payload = {"group_id": target_id, "message": message.body}

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._settings.onebot_access_token:
            headers["Authorization"] = f"Bearer {self._settings.onebot_access_token}"
        return endpoint, payload, headers

    def send(self, message: NotificationMessage) -> None:
        import httpx

        endpoint, payload, headers = self.build_request(message)

        try:
            if self._external_client is not None:
                resp = self._external_client.post(endpoint, json=payload, headers=headers)
            else:
                with httpx.Client(timeout=self._settings.request_timeout_seconds) as client:
                    resp = client.post(endpoint, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise NotifierError(f"OneBot HTTP 请求失败：{exc}") from exc

        if resp.status_code != 200:
            raise NotifierError(
                f"OneBot HTTP 返回状态码 {resp.status_code}: {resp.text[:300]}"
            )

        try:
            body = resp.json()
        except ValueError:
            return

        if isinstance(body, dict):
            retcode = body.get("retcode", 0)
            status = body.get("status", "ok")
            if retcode != 0 or (status not in {"ok", "async"}):
                raise NotifierError(f"OneBot 接口返回失败：{body}")

        logger.info("Sent %s notification via OneBot (%s).", message.kind.value, endpoint)
