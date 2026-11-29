"""Cloudflare Turnstile verification."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


class CaptchaError(RuntimeError):
    """Raised when a Turnstile token cannot be accepted."""


@dataclass(slots=True)
class CaptchaVerifier:
    secret_key: str
    expected_hostname: str = ""
    expected_action: str = "contact"
    timeout: float = 10.0
    _used_tokens: set[str] = field(default_factory=set, init=False, repr=False)
    _pending_tokens: set[str] = field(default_factory=set, init=False, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    async def verify(self, token: str, *, remote_ip: str | None = None) -> bool:
        token = (token or "").strip()
        if not token or len(token) > 4096:
            return False
        async with self._lock:
            if token in self._used_tokens or token in self._pending_tokens:
                return False
            self._pending_tokens.add(token)
        try:
            if not self.secret_key:
                raise CaptchaError("captcha verifier is not configured")
            payload: dict[str, Any] = {"secret": self.secret_key, "response": token}
            if remote_ip:
                payload["remoteip"] = remote_ip
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(TURNSTILE_VERIFY_URL, data=payload)
                    response.raise_for_status()
                    result = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise CaptchaError("captcha verification failed") from exc
            if not isinstance(result, dict) or not result.get("success"):
                return False
            if self.expected_hostname and result.get("hostname") != self.expected_hostname:
                return False
            if self.expected_action and result.get("action") != self.expected_action:
                return False
            async with self._lock:
                self._used_tokens.add(token)
                if len(self._used_tokens) > 10000:
                    self._used_tokens = set(list(self._used_tokens)[-5000:])
            return True
        finally:
            async with self._lock:
                self._pending_tokens.discard(token)
