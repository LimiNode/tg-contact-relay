"""Telegram Bot API adapter."""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any, Mapping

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


DEFAULT_CONTACT_LABELS = {
    "contact_title": "New contact message",
    "contact_subject": "Subject",
    "contact_name": "Name",
    "contact_email": "Email",
    "contact_message": "Message",
    "contact_locale": "Locale",
}


def format_message(*, subject: str, name: str, email: str, message: str, locale: str = "", labels: Mapping[str, str] | None = None, subject_label: str | None = None) -> str:
    def esc(value: str) -> str:
        return html.escape(value, quote=True)

    text = {**DEFAULT_CONTACT_LABELS, **(labels or {})}
    lines = [
        f"<b>{esc(text['contact_title'])}</b>",
        f"<b>{esc(text['contact_subject'])}:</b> {esc(subject_label or subject)}",
    ]
    if name:
        lines.append(f"<b>{esc(text['contact_name'])}:</b> {esc(name)}")
    lines.extend(
        [
            f"<b>{esc(text['contact_email'])}:</b> {esc(email)}",
            f"<b>{esc(text['contact_message'])}:</b>\n{esc(message)}",
        ]
    )
    if locale:
        lines.append(f"<b>{esc(text['contact_locale'])}:</b> {esc(locale)}")
    return "\n".join(lines)


@dataclass(slots=True)
class TelegramClient:
    bot_token: str
    chat_id: str
    timeout: float = 10.0
    website_topic_id: int | None = None

    async def send_contact(self, *, subject: str, name: str, email: str, message: str, locale: str = "", labels: Mapping[str, str] | None = None, subject_label: str | None = None) -> None:
        if not self.bot_token or not self.chat_id:
            raise TelegramError("telegram is not configured")
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": format_message(subject=subject, name=name, email=email, message=message, locale=locale, labels=labels, subject_label=subject_label),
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
