"""Telegram Bot API adapter."""
from __future__ import annotations

import html
import re
import json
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
    "contact_reply_contact": "Contact information",
    "contact_message": "Message",
    "contact_locale": "Locale",
}


def format_message(*, subject: str, name: str, message: str, email: str | None = None, reply_contact: str | None = None, locale: str = "", labels: Mapping[str, str] | None = None, subject_label: str | None = None, consent_note: str = "") -> str:
    def esc(value: str) -> str:
        return html.escape(value, quote=True)

    text = {**DEFAULT_CONTACT_LABELS, **(labels or {})}
    lines = [
        f"<b>{esc(text['contact_title'])}</b>",
        f"<b>{esc(text['contact_subject'])}:</b> {esc(subject_label or subject)}",
    ]
    if name:
        lines.append(f"<b>{esc(text['contact_name'])}:</b> {esc(name)}")
    contact_label = 'contact_reply_contact' if reply_contact is not None else 'contact_email'
    contact = reply_contact if reply_contact is not None else email or ''
    lines.extend(
        [
            f"<b>{esc(text[contact_label])}:</b> {esc(contact)}",
            f"<b>{esc(text['contact_message'])}:</b>\n{esc(message)}",
        ]
    )
    if locale:
        lines.append(f"<b>{esc(text['contact_locale'])}:</b> {esc(locale)}")
    if consent_note:
        lines.append(esc(consent_note))
    return "\n".join(lines)


def _split_text(value: str) -> list[str]:
    chunks = []
    current = []
    units = 0
    for char in value:
        size = 2 if ord(char) > 0xFFFF else 1
        if units + size > 4000:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(char)
        units += size
    if current:
        chunks.append("".join(current))
    return chunks


@dataclass(slots=True)
class TelegramClient:
    bot_token: str
    chat_id: str
    timeout: float = 10.0
    website_topic_id: int | None = None

    async def send_contact(self, *, subject: str, name: str, message: str, email: str | None = None, reply_contact: str | None = None, locale: str = "", labels: Mapping[str, str] | None = None, subject_label: str | None = None, consent_note: str = "") -> None:
        body = format_message(subject=subject, name=name, email=email, reply_contact=reply_contact, message=message, locale=locale, labels=labels, subject_label=subject_label, consent_note=consent_note)
        plain = html.unescape(re.sub(r"</?b>", "", body))
        if len(plain.encode("utf-16-le")) <= 8000:
            chunks = [body]
        else:
            chunks = [html.escape(chunk, quote=True) for chunk in _split_text(plain)]
        confirmed = False
        for chunk in chunks:
            try:
                await self.send_text(chunk, topic_id=self.website_topic_id, parse_mode="HTML")
            except TelegramError as exc:
                if confirmed and exc.definite:
                    raise TelegramTransportError("contact delivery was only partially confirmed") from None
                raise
            confirmed = True

    async def send_text(self, text: str, *, topic_id: int | None, parse_mode: str | None = None) -> int | None:
        payload: dict[str, Any] = {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if topic_id is not None:
            payload["message_thread_id"] = topic_id
        result = await self._post("sendMessage", json=payload)
        message_id = result.get('message_id') if isinstance(result, dict) else None
        return message_id if type(message_id) is int and message_id > 0 else None

    async def send_document(self, filename: str, content: bytes, *, topic_id: int, reply_to_message_id: int | None = None) -> None:
        await self._send_file('sendDocument', 'document', filename, content, topic_id, reply_to_message_id)

    async def send_photo(self, filename: str, content: bytes, *, topic_id: int, reply_to_message_id: int) -> None:
        await self._send_file('sendPhoto', 'photo', filename, content, topic_id, reply_to_message_id)

    async def _send_file(self, method, field, filename, content, topic_id, reply_to_message_id):
        data = {"chat_id": self.chat_id, "message_thread_id": str(topic_id)}
        if reply_to_message_id is not None:
            data['reply_parameters'] = json.dumps({'message_id': reply_to_message_id, 'allow_sending_without_reply': False})
        await self._post(
            method, data=data, files={field: (filename, content, "application/octet-stream")},
        )

    async def _post(self, method: str, **kwargs: Any) -> Any:
        if not self.bot_token or not self.chat_id:
            raise TelegramError("telegram is not configured")
        url = f"https://api.telegram.org/bot{self.bot_token}/{method}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, **kwargs)
        except httpx.HTTPError:
            raise TelegramTransportError("telegram transport failed") from None
        if response.status_code >= 500:
            raise TelegramTransportError("telegram server response was inconclusive")
        try:
            result = response.json()
        except ValueError:
            raise TelegramTransportError("telegram returned an invalid response") from None
        if isinstance(result, dict) and result.get("ok") is False:
            raise TelegramRejectedError("telegram rejected the message")
        if response.status_code >= 300 or not isinstance(result, dict) or result.get("ok") is not True:
            raise TelegramTransportError("telegram returned an inconclusive response")
        return result.get('result')
