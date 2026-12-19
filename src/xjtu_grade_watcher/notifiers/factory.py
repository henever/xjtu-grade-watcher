"""Notifier factory and multi-channel composite dispatcher."""

from __future__ import annotations

import logging
from typing import Sequence

from ..config import Settings
from ..models import NotificationMessage
from .base import Notifier, NotifierError
from .console import ConsoleNotifier
from .onebot import OneBotNotifier
from .webhook import WebhookNotifier

logger = logging.getLogger(__name__)


class CompositeNotifier(Notifier):
    """Dispatches messages across multiple configured notifiers."""

    name = "composite"

    def __init__(self, notifiers: Sequence[Notifier]) -> None:
        self._notifiers = tuple(notifiers)

    def send(self, message: NotificationMessage) -> None:
        if not self._notifiers:
            raise NotifierError("No notification channels are enabled.")

        errors: list[str] = []
        succeeded = 0
        for notifier in self._notifiers:
            try:
                notifier.send(message)
                succeeded += 1
            except Exception as exc:
                logger.error("Notifier %s failed: %s", notifier.name, exc)
                errors.append(f"{notifier.name}: {exc}")

        if succeeded == 0:
            raise NotifierError("All notifiers failed: " + "; ".join(errors))


def build_notifier(settings: Settings) -> Notifier:
    channels: list[Notifier] = []
    for name in settings.notifiers:
        key = name.strip().lower()
        if key == "onebot":
            channels.append(OneBotNotifier(settings))
        elif key == "webhook":
            channels.append(WebhookNotifier(settings))
        elif key == "console":
            channels.append(ConsoleNotifier())
        else:
            raise ValueError(f"Unsupported notifier channel: {name!r}")
    return CompositeNotifier(channels)
