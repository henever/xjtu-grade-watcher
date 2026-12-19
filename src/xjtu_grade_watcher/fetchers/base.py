"""Fetcher interfaces, result envelopes, and typed exception hierarchy."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..models import GradeRecord


class FetcherError(RuntimeError):
    """Base error for grade fetching failures, carrying optional diagnostic payloads."""

    def __init__(
        self,
        message: str,
        *,
        url: str = "",
        html: str | None = None,
        response_text: str | None = None,
        screenshot_bytes: bytes | None = None,
    ) -> None:
        super().__init__(message)
        self.url = url
        self.html = html
        self.response_text = response_text
        self.screenshot_bytes = screenshot_bytes


class SessionExpiredError(FetcherError):
    """Saved cookies are missing or expired and require re-authentication."""


class AuthenticationError(FetcherError):
    """Automated login failed (invalid credentials or unsupported login flow)."""


class ManualInterventionRequiredError(AuthenticationError):
    """Captcha, slider, or MFA detected — stop automatic retries immediately."""


class ParseError(FetcherError):
    """Grade endpoint responded with unexpected payload structure."""


@dataclass(frozen=True)
class FetchResult:
    """Normalized output of a single fetch cycle."""

    grades: tuple[GradeRecord, ...]
    engine_used: str
    raw_count: int
    active_semester: str = ""


class GradeFetcher(ABC):
    """Abstract grade fetcher implemented by HTTP / Playwright / Hybrid engines."""

    @abstractmethod
    def fetch_grades(self, *, force_relogin: bool = False) -> FetchResult:
        """Fetch and normalize grades for the configured account."""
