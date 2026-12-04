from __future__ import annotations

import ipaddress
import asyncio
import logging
import re
import unicodedata
import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from .captcha import CaptchaError, CaptchaVerifier
from .config import Settings
from .contact_validation import valid_reply_contact
from .email_relay import EmailRelay
from .rate_limit import RateLimitExceeded, RateLimiter
from .relay import TelegramRelay
from .process_lock import ProcessLock
from .locales import Locales
from .telegram import TelegramClient, TelegramError, TelegramRejectedError, TelegramTransportError
from .health import RuntimeHealth, sd_notify
from aiogram.exceptions import TelegramNetworkError, TelegramServerError, TelegramRetryAfter
from . import __version__

logger = logging.getLogger("contact-relay")
ALLOWED_SUBJECTS = {"collaboration", "project", "research", "media", "support", "question", "other"}


class ContactPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str = Field(min_length=1, max_length=80)
    name: str = Field(default="", max_length=100)
    email: str | None = Field(default=None, min_length=3, max_length=254)
    reply_contact: str | None = Field(default=None, min_length=1, max_length=512)
    message: str = Field(min_length=1, max_length=3000)
    captcha_token: str = Field(default="", max_length=4096)
    website: str = Field(default="", max_length=200)
    consent: StrictBool = False
    consent_version: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9._-]*$")

    @field_validator("name", "email", "reply_contact", "message")
    @classmethod
    def valid_unicode(cls, value: str | None) -> str | None:
        if value is not None and any(unicodedata.category(char) == "Cs" for char in value):
            raise ValueError("unpaired Unicode surrogates are not supported")
        return value

    @field_validator("subject")
    @classmethod
    def subject_allowed(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in ALLOWED_SUBJECTS:
            raise ValueError("invalid subject")
        return value

    @field_validator("name", "email")
    @classmethod
    def trim_optional_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("message")
    @classmethod
    def trim_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message is required")
        return value

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("invalid email")
        return value

    @field_validator("reply_contact")
    @classmethod
    def valid_reply_contact(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip() or any(unicodedata.category(char) in {"Cc", "Zl", "Zp"} for char in value):
            raise ValueError("reply_contact must be a non-empty single line without control characters")
        return value.strip()

    @model_validator(mode="after")
    def require_contact(self) -> "ContactPayload":
        if self.reply_contact is None and self.email is None:
            raise ValueError("reply_contact or email is required")
        return self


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


def create_app(settings: Settings | None = None, *, captcha: CaptchaVerifier | None = None, telegram: TelegramClient | None = None, limiter: RateLimiter | None = None, on_polling_failure: Callable[[], None] | None = None, on_email_failure: Callable[[], None] | None = None) -> FastAPI:
    """Build the ASGI app; a server owner may request shutdown on polling failure.

    The CLI supplies a callback that gracefully stops Uvicorn, then exits
    nonzero. Other ASGI hosts must provide equivalent supervision; without a
    callback, a failed background poller remains observable through healthz.
    """
    config = settings or Settings.from_env()
    locales = Locales(config.locales_dir, config.languages, config.default_language)
    diagnostics = RuntimeHealth(config)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        relay = None
        polling_task = None
        email_worker = None
        email_task = None
        cleanup_task = None
        monitor_task = None
        validated = True
        stopping = False
        _app.state.polling_status = "starting" if config.telegram_polling_enabled else "disabled"
        _app.state.polling_error = None
        _app.state.email_worker = None
        _app.state.email_status = "starting" if config.email_enabled else "disabled"

        async def cleanup_limits() -> None:
            while True:
                try:
                    await asyncio.to_thread(_app.state.limiter.cleanup)
                except sqlite3.Error:
                    logger.error("Rate-limit cleanup failed")
                await asyncio.sleep(30)

        async def run_email() -> None:
            try:
                await email_worker.run()
            except asyncio.CancelledError:
                if not stopping:
                    _app.state.email_status = "failed"
                raise
            except Exception as exc:
                _app.state.email_status = "failed"
                # IMAP exceptions can include mailbox details; expose only a
                # fixed status and the exception class to local logs.
                logger.error("Email worker failed (%s)", type(exc).__name__)
            else:
                if not stopping:
                    _app.state.email_status = "stopped"
                    logger.error("Email worker stopped unexpectedly")
            finally:
                if not stopping and on_email_failure is not None:
                    on_email_failure()

        async def run_monitor() -> None:
            try:
                await diagnostics.monitor(system_notice)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error('Runtime monitor failed (%s)', type(exc).__name__)
            finally:
                if not stopping:
                    diagnostics.database_ok = False
                    callback = on_polling_failure or on_email_failure
                    if callback:
                        callback()

        async def run_polling() -> None:
            try:
                await relay.run(validated=validated, locked=True)
            except asyncio.CancelledError:
                if not stopping:
                    _app.state.polling_status = "failed"
                    _app.state.polling_error = "polling cancelled unexpectedly"
                raise
            except Exception as exc:
                _app.state.polling_status = "failed"
                _app.state.polling_error = type(exc).__name__
                logger.error("Telegram polling failed (%s)", type(exc).__name__)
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
            if config.telegram_polling_enabled or config.email_enabled:
                if config.missing_secrets():
                    raise RuntimeError("Required instance configuration is missing")
                lock.__enter__()
            if config.telegram_polling_enabled:
                relay = TelegramRelay(config)
                relay.diagnostics = diagnostics
                try:
                    await relay.validate_telegram()
                    diagnostics.progress('telegram', success=True)
                except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter, OSError, asyncio.TimeoutError):
                    validated = False
                    diagnostics.progress('telegram', success=False)
                polling_task = asyncio.create_task(run_polling(), name="telegram-polling")
                _app.state.relay = relay
                _app.state.polling_status = "running"
            if config.email_enabled:
                email_worker = EmailRelay(config, _app.state.telegram)
                email_worker.diagnostics = diagnostics
                _app.state.email_worker = email_worker
                _app.state.email_status = "running"
                email_task = asyncio.create_task(run_email(), name="email-relay")
            if config.web_contact_api and _app.state.limiter is not None:
                cleanup_task = asyncio.create_task(cleanup_limits(), name="rate-limit-cleanup")
            async def system_notice(key):
                body = locales.get(key, config.default_language, bot_name=config.bot_name) + '\n' + diagnostics.text(locales, config.default_language)
                if relay:
                    await relay.send_system_notice(body)
                elif config.telegram_system_topic_id:
                    await _app.state.telegram.send_text(body, topic_id=config.telegram_system_topic_id)
            monitor_task = asyncio.create_task(run_monitor(), name='runtime-health')
            yield
        finally:
            stopping = True
            diagnostics.stopping = True
            sd_notify('STOPPING=1')
            if monitor_task:
                monitor_task.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor_task
            if cleanup_task:
                cleanup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cleanup_task
            if email_worker:
                with suppress(Exception):
                    email_worker.stop()
            if email_task:
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(asyncio.shield(email_task), timeout=config.request_timeout_seconds + 2)
                if not email_task.done():
                    email_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await email_task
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

    app = FastAPI(title="Contact Relay", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(_request: Request, error: RequestValidationError):
        # Keep field diagnostics without reflecting submitted contact details.
        details = [{key: value for key, value in item.items() if key in {"loc", "msg", "type"}} for item in error.errors()]
        return JSONResponse(status_code=422, content={"detail": details})
    if config.allowed_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(config.allowed_origins), allow_methods=["POST", "OPTIONS"], allow_headers=["Content-Type"], max_age=600)
    app.state.settings = config
    app.state.runtime_health = diagnostics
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
        email_status = getattr(app.state, "email_status", "starting" if config.email_enabled else "disabled")
        if email_status == "running":
            worker = getattr(app.state, "email_worker", None)
            email_status = worker.health if worker is not None else "starting"
        if config.email_enabled and email_status != "ok":
            content = {"status": "degraded", "email": email_status}
            if config.telegram_polling_enabled:
                content["polling"] = status
            return JSONResponse(status_code=503, content=content)
        if config.telegram_polling_enabled and status != "running":
            content = {"status": "degraded", "polling": status, "error": getattr(app.state, "polling_error", None)}
            if config.email_enabled:
                content["email"] = email_status
            return JSONResponse(status_code=503, content=content)
        if not diagnostics.ready:
            content = {'status': 'degraded'}
            if config.telegram_polling_enabled:
                content['polling'] = diagnostics.state('telegram')
            if config.email_enabled:
                content['email'] = diagnostics.state('email')
            return JSONResponse(status_code=503, content=content)
        if not config.telegram_polling_enabled:
            if config.email_enabled:
                return {"status": "ok", "email": "ok"}
            return {"status": "ok"}
        if config.email_enabled:
            return {"status": "ok", "polling": "running", "email": "ok"}
        return {"status": "ok", "polling": "running"}

    @app.get('/livez')
    async def livez():
        return JSONResponse(status_code=200 if diagnostics.live else 503, content={'status': 'ok' if diagnostics.live else 'stalled'})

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
        if config.require_consent and (not payload.consent or payload.consent_version != config.consent_version):
            raise HTTPException(status_code=422, detail="consent and the current document version are required")
        if payload.consent and not payload.consent_version:
            raise HTTPException(status_code=422, detail="consent document version is required")
        if config.contact_validation_mode == "strict":
            # Inspect the original field too: model trimming must not conceal controls.
            raw = await request.json()
            contact = raw.get("reply_contact") if raw.get("reply_contact") is not None else raw.get("email")
            if not valid_reply_contact(contact, allow_email=config.contact_allow_email, social_profiles=config.contact_social_profiles):
                raise HTTPException(status_code=422, detail="contact does not satisfy the configured reply-contact policy")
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
                "contact_title", "contact_subject", "contact_name", "contact_email", "contact_reply_contact",
                "contact_message", "contact_locale",
            )}
            subject_label = locales.get(f"contact_subject_{payload.subject}", language, bot_name=config.bot_name)
            contact_fields = {"reply_contact": payload.reply_contact} if payload.reply_contact is not None else {"email": payload.email}
            if payload.consent:
                contact_fields["consent_note"] = locales.get("contact_consent", language, consent_version=payload.consent_version)
            await app.state.telegram.send_contact(subject=payload.subject, name=payload.name, message=payload.message, locale=language, labels=labels, subject_label=subject_label, **contact_fields)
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
