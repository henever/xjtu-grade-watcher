"""Secure cookie persistence for reusing authenticated ehall sessions."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any, Sequence


class CookieStore:
    """Stores per-account cookies, stable device fingerprint, and temporary MFA state."""

    def __init__(self, cookies_dir: Path, account_id: str) -> None:
        self._dir = cookies_dir
        self._account_id = account_id
        self._path = cookies_dir / f"{account_id}.json"
        self._device_path = cookies_dir / f"{account_id}.device.json"
        self._mfa_pending_path = cookies_dir / f"{account_id}.mfa_pending.json"

    @property
    def path(self) -> Path:
        return self._path

    def exists(self) -> bool:
        return self._path.exists() and self._path.stat().st_size > 0

    def load(self) -> list[dict[str, Any]]:
        if not self.exists():
            return []
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, dict) and item.get("name")]

    def save(self, cookies: Sequence[dict[str, Any]]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        normalized = [
            {
                "name": str(c.get("name", "")),
                "value": str(c.get("value", "")),
                "domain": str(c.get("domain", "")),
                "path": str(c.get("path", "/") or "/"),
                "secure": bool(c.get("secure", False)),
                "httpOnly": bool(c.get("httpOnly", False)),
                "expires": c.get("expires"),
            }
            for c in cookies
            if c.get("name")
        ]
        tmp_path = self._path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(normalized, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, self._path)
        try:
            os.chmod(self._path, 0o600)
        except OSError:
            pass

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)

    def get_or_create_fp_visitor_id(self) -> str:
        """Return a stable per-account device fingerprint ID for CAS trust-device persistence."""
        if self._device_path.exists():
            try:
                data = json.loads(self._device_path.read_text(encoding="utf-8"))
                fp_id = str(data.get("fpVisitorId") or "").strip()
                if fp_id:
                    return fp_id
            except (OSError, json.JSONDecodeError):
                pass
        fp_id = secrets.token_hex(16)
        self._write_secure_json(self._device_path, {"fpVisitorId": fp_id})
        return fp_id

    def save_pending_mfa(self, payload: dict[str, Any]) -> None:
        self._write_secure_json(self._mfa_pending_path, payload)

    def load_pending_mfa(self) -> dict[str, Any] | None:
        if not self._mfa_pending_path.exists():
            return None
        try:
            data = json.loads(self._mfa_pending_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def clear_pending_mfa(self) -> None:
        self._mfa_pending_path.unlink(missing_ok=True)

    def _write_secure_json(self, path: Path, payload: Any) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def import_cookie_header(self, cookie_header: str, *, domain: str = "ehall.xjtu.edu.cn") -> int:
        """Import cookies from a raw browser `Cookie:` header string."""
        cookies: list[dict[str, Any]] = []
        for part in cookie_header.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if name:
                cookies.append(
                    {
                        "name": name,
                        "value": value,
                        "domain": domain,
                        "path": "/",
                        "secure": False,
                        "httpOnly": False,
                    }
                )
        if not cookies:
            raise ValueError("No valid key=value cookie pairs found in input.")
        self.save(cookies)
        return len(cookies)
