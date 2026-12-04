# Changelog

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
