"""Console notifier for local dry-runs and testing."""

from __future__ import annotations

import logging

from ..models import NotificationMessage
from .base import Notifier

logger = logging.getLogger(__name__)


class ConsoleNotifier(Notifier):
    name = "console"

    def send(self, message: NotificationMessage) -> None:
        border = "=" * 48
        print(f"\n{border}\n[{message.kind.value.upper()}]\n{message.body}\n{border}\n")
        logger.info("Printed %s notification to console.", message.kind.value)
