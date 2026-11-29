from __future__ import annotations

import ipaddress
import asyncio
import logging
import re
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .captcha import CaptchaError, CaptchaVerifier
from .config import Settings
from .rate_limit import RateLimitExceeded, RateLimiter
from .relay import TelegramRelay
from .process_lock import ProcessLock
from .locales import Locales
from .telegram import TelegramClient, TelegramError, TelegramRejectedError, TelegramTransportError

logger = logging.getLogger("contact-relay")
ALLOWED_SUBJECTS = {"collaboration", "project", "research", "media", "support", "question", "other"}


class ContactPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str = Field(min_length=1, max_length=80)
    name: str = Field(default="", max_length=100)
    email: str = Field(min_length=3, max_length=254)
    message: str = Field(min_length=1, max_length=3000)
    captcha_token: str = Field(default="", max_length=4096)
    website: str = Field(default="", max_length=200)

    @field_validator("subject")
    @classmethod
    def subject_allowed(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in ALLOWED_SUBJECTS:
            raise ValueError("invalid subject")
        return value

    @field_validator("name", "email")
    @classmethod
    def trim_optional_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("message")
    @classmethod
    def trim_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message is required")
        return value

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value) or len(value) > 254:
            raise ValueError("invalid email")
        return value


def _client_ip(request: Request, trusted_proxy_ips: tuple[str, ...]) -> str:
    peer = request.client.host if request.client else "0.0.0.0"
    try:
        peer_addr = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    def is_trusted(value: ipaddress._BaseAddress | str) -> bool:
        for configured in trusted_proxy_ips:
            try:
                if value in ipaddress.ip_network(configured, strict=False):
                    return True
            except ValueError:
                if str(value) == configured:
                    return True
        return False

    if not is_trusted(peer_addr):
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    # Walk from the proxy inward.  Skip addresses belonging to configured
    # proxy hops and use the first untrusted client address we encounter.
    for value in reversed([part.strip() for part in forwarded.split(",") if part.strip()]):
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if not is_trusted(address):
            return str(address)
    return peer


def _request_language(value: str, languages: tuple[str, ...], default: str) -> str:
    for item in value.split(","):
        code = item.split(";", 1)[0].strip().lower()
        for language in languages:
            if code == language.lower() or code.split("-", 1)[0] == language.lower().split("-", 1)[0]:
                return language
    return default


def create_app(settings: Settings | None = None, *, captcha: CaptchaVerifier | None = None, telegram: TelegramClient | None = None, limiter: RateLimiter | None = None, on_polling_failure: Callable[[], None] | None = None) -> FastAPI:
    """Build the ASGI app; a server owner may request shutdown on polling failure.

    The CLI supplies a callback that gracefully stops Uvicorn, then exits
    nonzero. Other ASGI hosts must provide equivalent supervision; without a
    callback, a failed background poller remains observable through healthz.
    """
    config = settings or Settings.from_env()
    locales = Locales(config.locales_dir, config.languages, config.default_language)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        relay = None
        polling_task = None
        stopping = False
        _app.state.polling_status = "starting" if config.telegram_polling_enabled else "disabled"
        _app.state.polling_error = None

        async def run_polling() -> None:
            try:
                await relay.run(validated=True, locked=True)
            except asyncio.CancelledError:
                if not stopping:
                    _app.state.polling_status = "failed"
                    _app.state.polling_error = "polling cancelled unexpectedly"
                raise
            except Exception as exc:
                _app.state.polling_status = "failed"
                _app.state.polling_error = type(exc).__name__
                logger.exception("Telegram polling failed")
            else:
                if not stopping:
                    _app.state.polling_status = "stopped"
                    _app.state.polling_error = "polling stopped unexpectedly"
                    logger.error("Telegram polling stopped unexpectedly")
            finally:
                if not stopping and on_polling_failure is not None:
                    on_polling_failure()

        lock = ProcessLock(config.database_path)
        try:
            if config.telegram_polling_enabled:
                if config.missing_secrets():
                    raise RuntimeError("Required instance configuration is missing")
                lock.__enter__()
                relay = TelegramRelay(config)
                await relay.validate_telegram()
                polling_task = asyncio.create_task(run_polling(), name="telegram-polling")
                _app.state.relay = relay
                _app.state.polling_status = "running"
            yield
        finally:
            stopping = True
            if polling_task:
                polling_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await polling_task
            try:
                if relay:
                    await relay.stop()
            finally:
                if lock.acquired:
                    lock.__exit__(None, None, None)

    app = FastAPI(title="Contact Relay", version="0.1.0-beta.1", docs_url=None, redoc_url=None, lifespan=lifespan)
    if config.allowed_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(config.allowed_origins), allow_methods=["POST", "OPTIONS"], allow_headers=["Content-Type"], max_age=600)
    app.state.settings = config
    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        if request.url.path == "/api/v1/contact":
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > config.request_body_max_bytes:
                    return JSONResponse(status_code=413, content={"detail": "request body too large"})
            request._body = bytes(body)
        return await call_next(request)
    app.state.captcha = captcha or CaptchaVerifier(config.turnstile_secret_key, config.turnstile_expected_hostname, config.turnstile_expected_action, config.request_timeout_seconds)
    app.state.telegram = telegram or TelegramClient(config.telegram_bot_token, config.telegram_chat_id or config.telegram_admin_chat_id, config.request_timeout_seconds, config.telegram_website_topic_id)
    # Keep an unconfigured import usable for health checks and local docs without
    # creating a database with a fallback secret.  The POST handler refuses such
    # a configuration before touching the optional limiter.
    app.state.limiter = limiter
    if app.state.limiter is None and config.rate_limit_secret:
        app.state.limiter = RateLimiter(config.database_path, config.rate_limit_secret, max_requests=config.rate_limit_max_requests, window_seconds=config.rate_limit_window_seconds, global_per_day=config.global_rate_limit_per_day, incoming_limit=config.incoming_rate_limit, incoming_window_seconds=config.incoming_rate_window_seconds)

    @app.get("/healthz")
    async def healthz():
        status = getattr(app.state, "polling_status", "disabled")
        if config.telegram_polling_enabled and status != "running":
            return JSONResponse(status_code=503, content={"status": "degraded", "polling": status, "error": getattr(app.state, "polling_error", None)})
        if not config.telegram_polling_enabled:
            return {"status": "ok"}
        return {"status": "ok", "polling": "running"}

    async def contact(payload: ContactPayload, request: Request) -> dict[str, str]:
        if config.missing_secrets():
            raise HTTPException(status_code=503, detail="contact relay is not configured")
        if app.state.limiter is None:
            raise HTTPException(status_code=503, detail="contact relay is not configured")
        ip = _client_ip(request, config.trusted_proxy_ips)
        ip_hash = app.state.limiter.hash_ip(ip)
        try:
            app.state.limiter.check_incoming(ip_hash)
        except RateLimitExceeded as exc:
            raise HTTPException(status_code=429, detail="too many requests", headers={"Retry-After": str(exc.retry_after)}) from exc
        if payload.website:
            raise HTTPException(status_code=400, detail="invalid request")
        if config.captcha_enabled:
            if not payload.captcha_token.strip():
                raise HTTPException(status_code=400, detail="CAPTCHA verification failed")
            try:
                valid = await app.state.captcha.verify(payload.captcha_token, remote_ip=ip)
            except CaptchaError:
                raise HTTPException(status_code=400, detail="CAPTCHA verification failed") from None
            if not valid:
                raise HTTPException(status_code=400, detail="CAPTCHA verification failed")
        try:
            reservation = app.state.limiter.reserve(ip)
        except RateLimitExceeded as exc:
            raise HTTPException(status_code=429, detail="rate limit exceeded", headers={"Retry-After": str(exc.retry_after)}) from exc
        try:
            language = _request_language(request.headers.get("accept-language", ""), config.languages, config.default_language)
            labels = {key: locales.get(key, language, bot_name=config.bot_name) for key in (
                "contact_title", "contact_subject", "contact_name", "contact_email", "contact_message", "contact_locale",
            )}
            subject_label = locales.get(f"contact_subject_{payload.subject}", language, bot_name=config.bot_name)
            await app.state.telegram.send_contact(subject=payload.subject, name=payload.name, email=payload.email, message=payload.message, locale=language, labels=labels, subject_label=subject_label)
            app.state.limiter.commit(reservation)
        except TelegramRejectedError as exc:
            app.state.limiter.release(reservation)
            logger.warning("Telegram rejected contact message")
            raise HTTPException(status_code=502, detail="Telegram rejected the message") from exc
        except TelegramTransportError as exc:
            # A transport failure can happen after Telegram accepted the
            # message. Keep the reservation and do not suggest an automatic
            # retry that could create a duplicate.
            app.state.limiter.commit(reservation)
            logger.warning("Telegram contact delivery outcome is uncertain")
            raise HTTPException(status_code=503, detail="delivery status is uncertain; do not retry automatically") from exc
        except TelegramError as exc:
            app.state.limiter.commit(reservation)
            logger.warning("Telegram contact delivery failed with unknown outcome")
            raise HTTPException(status_code=503, detail="delivery status is uncertain; do not retry automatically") from exc
        return {"status": "accepted"}

    if config.web_contact_api:
        app.add_api_route("/api/v1/contact", contact, methods=["POST"], status_code=202)

    return app


app = create_app()
