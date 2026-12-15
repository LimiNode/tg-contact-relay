# Safe email diagnostics — v0.1.3 candidate

This candidate adds diagnostic logging; it is not an IMAP/network repair and does
not change reconnect intervals, readiness/liveness/watchdog thresholds, cursors,
claims, deduplication, retry or uncertain-delivery rules. It is not deployed merely
by building or reviewing it. The package candidate is `0.1.3rc1`, targeting v0.1.3;
no tag/release or production update is part of this PR.

## Fixed stages and categories

A warning is emitted at the failed operation, without exception text or traceback:

```text
Email operation failed stage=fetch category=timeout
Email poll degraded stage=fetch category=timeout consecutive_failures=2 degraded_seconds=60
```

Stages are internal constants, never interpolated from provider data:

| Stage | Operation |
| --- | --- |
| connect | DNS/TCP connection and IMAP greeting |
| tls | Verified TLS socket wrapping/handshake |
| login | Credential argument validation and LOGIN attempt |
| select | Folder validation, SELECT and UID metadata |
| search | Bounded UID search |
| fetch | Bounded message fetch |
| state | SQLite initialization, cursor, claim and delivery-state operations |
| decode | Safe message-decoding fallback |
| delivery | Telegram text or attachment delivery |
| mark_read | Optional IMAP STORE after confirmed delivery |
| close | IMAP connection shutdown |
| poll | Fallback for an unsuccessful poll without a recorded operation fault |

Categories use exception types only: `dns`, `tcp`, `timeout`, `tls`, `imap`,
`sqlite`, `telegram_transport`, `telegram_rejected`, `telegram_delivery`, `io`,
`mime_limit`, `mime`, `processing`, or the poll-summary fallback `unavailable`.
The category `io` is deliberately general when the OS exception does not identify
DNS/TCP/timeout/TLS. IMAP aborts remain `imap`; they do not prove a network cause.
No arbitrary exception class names or server-provided error strings are logged.

`stage=login category=imap` identifies the failed operation, **not an invalid
password**. A NO/BAD reply, generic IMAP exception, DNS failure or timeout does not
establish an authentication cause. No raw IMAP reply is parsed to guess one.

TCP socket creation and TLS wrapping follow the same IMAP4_SSL sequence with the
existing certificate-verifying context and SNI. A socket is closed if TLS wrapping
fails. Nested scopes emit the innermost fault once. A later cleanup/state fault is
logged separately; the poll summary retains the first recorded fault.

## Episode counts and recovery

Each completed unsuccessful poll increments an in-memory consecutive-failure
counter, including a failed Telegram delivery whose IMAP search succeeded. The
summary records elapsed monotonic seconds from completion of the first failed poll.
It is not the age of the last successful IMAP search or proof of a continuous
network outage. A successful poll logs an INFO recovery record with count/duration,
then resets the episode. Restart resets these diagnostic counters only; no new
SQLite schema or persistent health state is introduced.

Decode errors already handled by a safe replacement notice log a separate
`Email processing fallback stage=decode category=...` warning. If that notice is
delivered, the poll remains successful as before. Unknown fatal exceptions are
classified at the operation and still propagate to the existing worker supervisor.
Cancellation propagates without a failure record/count. Existing uncertain-delivery
and interruption warnings remain; diagnostics never trigger a retry themselves.

Readiness/liveness remain the existing progress checks. In particular, search can
complete successfully while Telegram delivery subsequently fails. Do not equate
these categories with a new health API or suppress warnings by raising thresholds.

## Privacy and validation

Diagnostic fields contain only fixed labels and numeric count/duration. Do not log
`str(exc)`, `repr(exc)`, traceback locals, raw IMAP replies, URI/hostnames, account
names, headers, bodies, attachment names/data, UID, Telegram identifiers, passwords
or tokens. Do not enable protocol debug output on a real mailbox.

Fault-injection tests use fake IMAP/Telegram and temporary SQLite only. They cover
DNS/TCP/timeout, distinct TLS scope and SNI/cleanup, login/select/search/fetch,
SQLite stages, decode fallback, definite/uncertain Telegram failures, partial
attachment delivery, optional mark-read, shutdown, recovery, monotonic counters,
cancellation and unknown exceptions. Secret markers in error payloads must not
appear in log records, and exception stringification is tested as forbidden.
The prior delivery, lifecycle, health and watchdog scenarios remain in the suite.

The reason for historical outages cannot be recovered from earlier generic logs.
Installing this candidate later would improve evidence for future episodes; it
would not by itself prove that the underlying provider/network cause is resolved.

## Controlled upgrade after review

Keep the current installation until a separately accepted package/update window.
Before an upgrade preserve root-only copies of configuration, secrets, SQLite
(including WAL coherently), runtime environment and the previous artifact. Verify
candidate/release checksums and qualify wheel/sdist with the appropriate Python
constraints; Linux constraints are not a Windows lock. Preserve all cursors/claims.
Then perform the accepted controlled restart, health checks and synthetic email
smoke with rollback available. None of those production actions is executed by
this diagnostics PR. Contact Relay v0.1.2 dependency bounds remain unchanged.
