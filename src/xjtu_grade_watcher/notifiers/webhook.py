"""Generic JSON Webhook notifier (for custom NoneBot endpoints or third-party bridges)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..config import Settings
from ..models import NotificationMessage
from .base import Notifier, NotifierError

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


class WebhookNotifier(Notifier):
    name = "webhook"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._external_client = client

    def send(self, message: NotificationMessage) -> None:
        import httpx

        if not self._settings.webhook_url:
            raise NotifierError("WEBHOOK_URL is not configured.")

        headers = {"Content-Type": "application/json"}
        if self._settings.webhook_bearer_token:
            headers["Authorization"] = f"Bearer {self._settings.webhook_bearer_token}"

        payload = {
            "kind": message.kind.value,
            "title": message.title,
            "body": message.body,
            "metadata": message.metadata,
        }

        try:
            if self._external_client is not None:
                resp = self._external_client.post(
                    self._settings.webhook_url, json=payload, headers=headers
                )
            else:
                with httpx.Client(timeout=self._settings.request_timeout_seconds) as client:
                    resp = client.post(
                        self._settings.webhook_url, json=payload, headers=headers
                    )
        except httpx.HTTPError as exc:
            raise NotifierError(f"Webhook 请求失败：{exc}") from exc

        if resp.status_code >= 300:
            raise NotifierError(
                f"Webhook 返回 HTTP {resp.status_code}: {resp.text[:300]}"
            )
        logger.info("Sent %s notification via Webhook.", message.kind.value)
