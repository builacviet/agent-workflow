"""Layer: Infrastructure
Responsibility: Deliver best-effort Owner notifications via Telegram Bot API on the host.
Dependencies: Application notification contracts, httpx, and Python standard library.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping

import httpx

from agent_workflow.application.notifications import (
    IOwnerNotifier,
    NotificationResult,
    OwnerNotification,
    format_owner_notification_text,
)

logger = logging.getLogger(__name__)

_TELEGRAM_BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
_TELEGRAM_CHAT_ID_ENV = "TELEGRAM_CHAT_ID"
_TELEGRAM_API_BASE = "https://api.telegram.org"

_BOT_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{10,}$")
_CHAT_ID_RE = re.compile(r"^(?:-?\d+|@[A-Za-z][A-Za-z0-9_]{4,})$")

_DEFAULT_TIMEOUT_SECONDS = 10.0
_MAX_ATTEMPTS = 2


def _validate_bot_token(token: str) -> str:
    if not isinstance(token, str) or not _BOT_TOKEN_RE.fullmatch(token):
        raise ValueError("Invalid TELEGRAM_BOT_TOKEN format")
    return token


def _validate_chat_id(chat_id: str) -> str:
    if not isinstance(chat_id, str) or not _CHAT_ID_RE.fullmatch(chat_id):
        raise ValueError("Invalid TELEGRAM_CHAT_ID format")
    return chat_id


class NoOpOwnerNotifier:
    """No-op notifier used when Telegram environment variables are not configured."""

    def notify(self, notification: OwnerNotification) -> NotificationResult:
        return NotificationResult(sent=False, skipped=True)


class TelegramOwnerNotifier:
    """Best-effort host-side Telegram Bot API notifier with single transient retry."""

    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._bot_token = _validate_bot_token(bot_token)
        self._chat_id = _validate_chat_id(chat_id)
        if (
            not isinstance(timeout, int | float)
            or isinstance(timeout, bool)
            or timeout <= 0
        ):
            raise ValueError("Telegram timeout must be a positive number")
        self._timeout = float(timeout)
        self._transport = transport

    def __repr__(self) -> str:
        return f"TelegramOwnerNotifier(chat_id={self._chat_id!r}, timeout={self._timeout!r})"

    def notify(self, notification: OwnerNotification) -> NotificationResult:
        text = format_owner_notification_text(notification)
        url = f"{_TELEGRAM_API_BASE}/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        last_error = "telegram notification failed"

        try:
            with httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                for attempt in range(1, _MAX_ATTEMPTS + 1):
                    try:
                        response = client.post(url, json=payload)
                    except httpx.TransportError as exc:
                        last_error = f"telegram transport error ({type(exc).__name__})"
                        if attempt < _MAX_ATTEMPTS:
                            continue
                        break
                    except httpx.HTTPError as exc:
                        last_error = f"telegram http error ({type(exc).__name__})"
                        break

                    status = response.status_code
                    if status == 200:
                        if self._response_ok(response):
                            return NotificationResult(sent=True)
                        last_error = "telegram api returned ok=false"
                        break

                    last_error = f"telegram HTTP {status}"
                    if 500 <= status < 600 and attempt < _MAX_ATTEMPTS:
                        continue
                    break
        except Exception as exc:
            last_error = f"telegram unexpected error ({type(exc).__name__})"

        logger.warning(
            "Owner Telegram notification failed for task=%s event=%s: %s",
            notification.task_id,
            notification.event_type,
            last_error,
        )
        return NotificationResult(sent=False, error=last_error)

    @staticmethod
    def _response_ok(response: httpx.Response) -> bool:
        try:
            data = response.json()
        except ValueError:
            return False
        return isinstance(data, dict) and data.get("ok") is True


def load_optional_owner_notifier(
    environ: Mapping[str, str] | None = None,
) -> IOwnerNotifier:
    """Load TelegramOwnerNotifier from host env, or NoOpOwnerNotifier if both are unset.

    Fails closed with ValueError if only one variable is set or either format is invalid.
    """
    source = os.environ if environ is None else environ
    raw_token = source.get(_TELEGRAM_BOT_TOKEN_ENV)
    raw_chat_id = source.get(_TELEGRAM_CHAT_ID_ENV)

    token = raw_token.strip() if isinstance(raw_token, str) else ""
    chat_id = raw_chat_id.strip() if isinstance(raw_chat_id, str) else ""

    if not token and not chat_id:
        return NoOpOwnerNotifier()
    if not token or not chat_id:
        raise ValueError(
            "Both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set together"
        )

    return TelegramOwnerNotifier(bot_token=token, chat_id=chat_id)
