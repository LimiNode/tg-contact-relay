"""Telegram Bot API adapter."""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any

import httpx


class TelegramError(RuntimeError):
    """A Telegram delivery did not produce a confirmed success."""

    definite = False


class TelegramRejectedError(TelegramError):
    """Telegram returned a definite rejection."""

    definite = True


class TelegramTransportError(TelegramError):
    """The request outcome is unknown because the transport failed."""

    definite = False


def format_message(*, subject: str, name: str, email: str, message: str, locale: str = "") -> str:
    def esc(value: str) -> str:
        return html.escape(value, quote=True)

    lines = [
        "<b>New contact message</b>",
        f"<b>Subject:</b> {esc(subject)}",
    ]
    if name:
        lines.append(f"<b>Name:</b> {esc(name)}")
    lines.extend(
        [
            f"<b>Email:</b> {esc(email)}",
            f"<b>Message:</b>\n{esc(message)}",
        ]
    )
    if locale:
        lines.append(f"<b>Locale:</b> {esc(locale)}")
    return "\n".join(lines)


@dataclass(slots=True)
class TelegramClient:
    bot_token: str
    chat_id: str
    timeout: float = 10.0
    website_topic_id: int | None = None

    async def send_contact(self, *, subject: str, name: str, email: str, message: str, locale: str = "") -> None:
        if not self.bot_token or not self.chat_id:
            raise TelegramError("telegram is not configured")
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": format_message(subject=subject, name=name, email=email, message=message, locale=locale),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if self.website_topic_id is not None:
            payload["message_thread_id"] = self.website_topic_id
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise TelegramTransportError("telegram transport failed") from exc
        if response.status_code >= 500:
            raise TelegramTransportError("telegram server response was inconclusive")
        if response.status_code >= 400:
            raise TelegramRejectedError("telegram rejected the message")
        try:
            result = response.json()
        except ValueError as exc:
            raise TelegramTransportError("telegram returned an invalid response") from exc
        if not isinstance(result, dict) or result.get("ok") is not True:
            description = result.get("description", "unknown Telegram error") if isinstance(result, dict) else "invalid Telegram response"
            raise TelegramRejectedError(str(description))
