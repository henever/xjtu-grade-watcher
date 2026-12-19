"""Configuration bridge for the optional NoneBot2 companion plugin."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel


class PluginConfig(BaseModel):
    """Settings read by NoneBot2 from its own `.env` (prefixed with `xjtu_grade_`)."""

    xjtu_grade_env_file: str = ".env"
    xjtu_grade_allowed_users: list[str] = []

    def env_path(self) -> Path:
        return Path(self.xjtu_grade_env_file)
