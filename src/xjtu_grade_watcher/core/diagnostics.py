"""Failure diagnostic snapshot storage with automatic secret redaction and retention."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

from ..config import mask_sensitive_text

logger = logging.getLogger(__name__)


class DiagnosticRecorder:
    """Persists the latest N sanitized diagnostic bundles when scraping fails."""

    def __init__(
        self,
        diagnostics_dir: Path,
        *,
        max_snapshots: int = 5,
        timezone: ZoneInfo | None = None,
        secrets: Iterable[str] = (),
    ) -> None:
        self._dir = diagnostics_dir
        self._max_snapshots = max(1, max_snapshots)
        self._tz = timezone or ZoneInfo("Asia/Shanghai")
        self._secrets = tuple(s for s in secrets if s)

    def save_failure(
        self,
        *,
        reason: str,
        url: str = "",
        html: str | None = None,
        response_text: str | None = None,
        screenshot_bytes: bytes | None = None,
        extra: dict[str, object] | None = None,
    ) -> Path:
        self._dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(self._tz).strftime("%Y%m%d_%H%M%S_%f")
        bundle_dir = self._dir / f"failure_{stamp}"
        bundle_dir.mkdir(parents=True, exist_ok=True)

        meta = {
            "timestamp": datetime.now(self._tz).isoformat(),
            "reason": mask_sensitive_text(reason, self._secrets),
            "url": mask_sensitive_text(url, self._secrets),
            "extra": extra or {},
        }
        (bundle_dir / "meta.json").write_text(
            mask_sensitive_text(json.dumps(meta, ensure_ascii=False, indent=2), self._secrets),
            encoding="utf-8",
        )

        if html:
            (bundle_dir / "page.html").write_text(
                mask_sensitive_text(html, self._secrets),
                encoding="utf-8",
            )
        if response_text:
            (bundle_dir / "response.txt").write_text(
                mask_sensitive_text(response_text, self._secrets),
                encoding="utf-8",
            )
        if screenshot_bytes:
            (bundle_dir / "screenshot.png").write_bytes(screenshot_bytes)

        self._prune_old_bundles()
        logger.info("Saved failure diagnostic snapshot to %s", bundle_dir)
        return bundle_dir

    def _prune_old_bundles(self) -> None:
        bundles = sorted(
            (p for p in self._dir.iterdir() if p.is_dir() and p.name.startswith("failure_")),
            key=lambda p: p.name,
        )
        excess = len(bundles) - self._max_snapshots
        for old_dir in bundles[: max(0, excess)]:
            for child in old_dir.rglob("*"):
                if child.is_file():
                    child.unlink(missing_ok=True)
            for child in sorted(old_dir.rglob("*"), reverse=True):
                if child.is_dir():
                    child.rmdir()
            old_dir.rmdir()
