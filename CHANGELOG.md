# Changelog

## 0.1.3 — prepared 2026-12-15; publication pending operational acceptance

- Add fixed email operation stages and exception categories without logging provider responses, exception text or private mail data.
- Distinguish TCP/TLS/IMAP, local SQLite/decoding and Telegram delivery failures; log consecutive failed polls, monotonic episode duration and recovery.
- Preserve verified TLS, readiness/liveness/watchdog, cursors, claims, retry and uncertain-delivery behavior.

No release or production update is implied. See [safe email diagnostics](docs/email-diagnostics.md) and [v0.1.3 qualification](docs/releases/v0.1.3.md).

## 0.1.2 — 2026-12-05

- Bound OpenTelemetry API below 1.46 while FastAPI's native telemetry uses its older logs API.
- Add exact Linux runtime constraints for Python 3.12/3.13, qualified and latest-compatible CI lanes, and an installed-package HTTP smoke check.
- Publish both runtime constraints and checksums with the package; verify downloaded release wheels in clean Linux environments.

Application logic, configuration contracts, SQLite, message delivery and contact validation are unchanged. Existing qualified deployments are not automatically updated. See [v0.1.2 notes](docs/releases/v0.1.2.md).

## 0.1.1 — 2026-12-04

- Optional strict web reply-contact validation: email or HTTPS profile links on configured services. The default remains `legacy` for existing configurations and clients.
- Parsed URL authorities and profile-path allowlists reject fake hosts, userinfo, explicit ports, unsafe characters and inappropriate service routes. No account or network probes are performed.
- Configurable email acceptance, five default social services and four optional services; 119 shared JS/Python fixtures and direct HTTP rejection checks before CAPTCHA/delivery.
- Explicit IDNA runtime dependency and packaged fixture data for source-distribution tests.

SQLite schema, Telegram/Gmail delivery, deduplication, CAPTCHA, consent and recovery behavior remain unchanged. See [upgrade and rollback notes](docs/releases/v0.1.1.md).

## 0.1.0 — 2026-12-04

First ordinary release after the published `v0.1.0-beta.1` prerelease. This is a 0.x interface; configuration/API changes may still occur in future releases.

- Incoming verified-TLS IMAP, UID-based deduplication, bounded attachments and a separate Email topic; no SMTP replies.
- Universal website reply-contact field, configurable consent/version validation and legacy email-client compatibility.
- Shared user/operator acknowledgements, countdown/deletion and persistent notices for rejected, uncertain or partial outcomes.
- Ten complete YAML locales, normalized language selection and explicit differential profile/menu synchronization with read-back verification.
- Contextual help, public ping, operator health, bounded command limits and authorization-aware menus.
- Progress supervision, readiness/liveness, system notices and optional systemd watchdog.
- F-01: user delivery errors now use the same outcome classifier as operator replies; uncertain or partial delivery does not invite blind retries.
- F-02: background acknowledgement cleanup cannot refresh polling progress/readiness; readiness requires a fresh completed poll.
- Unified package/API/diagnostic version, full RU/EN README and clean wheel/sdist installation qualification.

No new SQLite schema is introduced in this release preparation. Earlier route migration to schema 1 remains applicable when upgrading the historical beta; back up before opening an older database. Existing configuration and custom locales retain their defaults and optional-key fallbacks. See [upgrade notes](docs/releases/v0.1.0.md).

## 0.1.0-beta.1 — 2026-11-29

Historical published prerelease at `e84b2bcd4e46d724fc280b976ea787e5ba13cf37`: Telegram forum routing, website API, multi-instance settings and initial persistence/recovery mechanisms. The existing annotated tag is retained without modification.
