# Inbound email notifications

## Attachment forwarding

Forwarding remains disabled by default; old configurations allow only TXT.
An instance can opt into supported images, PDF, OOXML office documents and
text files. Images are documents by default to preserve bytes. With
`images_as_documents: false`, JPEG/PNG use photo previews; other types remain
documents. Supported attachments reply to the confirmed main email message.
If its reply ID is unavailable, the result is uncertain and no orphan files
are sent. There is no automatic replay after partial or uncertain delivery.

Example opt-in limits (all byte limits are binary byte counts):

```yaml
email:
  forward_attachments: true
  forward_inline_images: true
  images_as_documents: true
  max_message_bytes: 41943040
  max_attachment_bytes: 10485760
  max_total_attachment_bytes: 26214400
  max_attachment_count: 10
  max_mime_parts: 100
  allowed_extensions: [jpg, jpeg, png, webp, gif, pdf, docx, xlsx, pptx, txt, csv, json, log]
```

The raw-message limit includes MIME/base64 overhead. MIME part count is bounded
while parsing, before traversing the tree. Each file and the combined decoded
attachment size are bounded separately. Skipped files are listed with a safe
Unicode filename and reason; the original stays in the mailbox. Nested MIME
structures and attached Content-ID images are supported. Remote HTML resources
are never loaded. No files are executed, documents opened or archives unpacked.

Extension, declared MIME type and simple signatures/text checks must agree.
Executable signatures and dangerous double extensions are rejected. OOXML
checks recognize its ZIP container without extracting it; they do not prove
document safety or substitute for antivirus scanning. Original decoded bytes
are preserved, including text encodings and line endings. There is no disk
attachment archive; SQLite and logs do not contain messages or file contents.

The optional IMAP worker copies new incoming mail into a separate Telegram
forum topic. Open the original message in the mailbox to reply by email.
Replies in the Email topic stay inside that topic.

## Configuration

Behavior belongs in `config.yaml`:

```yaml
features:
  email_relay: true

email:
  imap:
    host: imap.example.com
    port: 993
    tls: true
  folder: INBOX
  poll_interval_seconds: 60
  forward_attachments: false
  mark_as_read: false
  import_existing_messages: false
  max_message_bytes: 5242880
  max_attachment_bytes: 2097152
```

Private account details belong in the instance `.env`:

```dotenv
EMAIL_USERNAME=
EMAIL_APP_PASSWORD=
TELEGRAM_EMAIL_TOPIC_ID=
```

Use the full mailbox login expected by your provider and a dedicated app
password. Keep credentials in the instance's `.env`. Use a separate mailbox
for inquiries since notifications can include any mail in the configured
folder, including sign-in codes and recovery messages. Email, Website and
System topic IDs must be different. Create the Email topic in the configured
private administrative forum. Its positive topic ID is visible in a message
link from that topic. The bot must be able to post there.

The connection uses implicit TLS with certificate verification. There is no
cleartext mode, STARTTLS downgrade, OAuth flow or option to skip certificate
checks. Folder names and credentials must be printable ASCII; a provider's
modified UTF-7 folder name can be supplied for a non-ASCII folder. `INBOX` is
the portable default.

## Provider examples

[Standalone examples](../examples/email-providers/) use separate databases and
contain no credentials.

| Provider | IMAP host | Port | Account setup |
| --- | --- | --- | --- |
| Gmail | `imap.gmail.com` | `993` | Enable two-step verification and create an app password if account policy permits it. Some managed accounts require OAuth. [IMAP](https://developers.google.com/workspace/gmail/imap/imap-smtp) · [App passwords](https://support.google.com/accounts/answer/185833?hl=en) |
| Yandex Mail | `imap.yandex.com` | `993` | Allow mail clients in mailbox settings and create an application password for mail. |
| Mail.ru | `imap.mail.ru` | `993` | Create an app-specific password for an external mail client in account security settings. [Mail client setup](https://help.mail.ru/mail/mailer/popsmtp/) |
| Rambler Mail | `imap.rambler.ru` | `993` | Enable access for mail clients and create an app password. [Mail client setup](https://help.rambler.ru/mail/mail-pochtovye-klienty/) |

Provider and organization policies can restrict password authentication.
Check your provider's current mail-client instructions before enabling the
worker. The relay has no provider-specific account provisioning or billing
integration. For other providers, supply their verified implicit-TLS IMAP
host, port and mailbox login.

For deployment, start from `examples/config.example.yaml`, fill the correct
host, and keep `localization.directory: locales` beside the instance's locale
files. If copying a nested provider example elsewhere, adjust its
`localization.directory` path; relative paths resolve beside the YAML file.

## Safe defaults and delivery behavior

- `features.email_relay: false` is the default. Old installations make no IMAP calls.
- `import_existing_messages: false` starts after the current mailbox UID
  watermark on the first successful check. Existing inbox history is not
  imported. Set it before the first run only if a history import is intended.
- `mark_as_read: false` preserves unread status. If enabled, mail is marked
  read only after confirmed delivery.
- SQLite state is scoped to mailbox, folder, UIDVALIDITY and UID. Keep this
  database with its instance. A UIDVALIDITY change always establishes a fresh
  baseline at the mailbox's current UIDNEXT and skips already-present mail,
  even if first-run history import was enabled. This avoids replaying the old
  inbox under a new UID generation.
- Body fetching is bounded by the message-size limit. Text and HTML bodies
  are normalized to a bounded Telegram notification; scripts and remote media
  are not executed or fetched.
- Attachments are disabled by default. Legacy opt-in defaults allow up to
  three TXT files. Supported images/PDF/office/text formats require an explicit
  allowlist as shown above. Filename paths and unsafe controls are removed;
  unsupported files remain in the original mailbox with a reason in the notice.
- A definite Telegram rejection can be retried on a later check. A network
  failure after a possible delivery is recorded as uncertain and is not
  automatically repeated. Check the original mailbox and Email topic before
  manual action. This beta's recovery CLI covers Telegram conversations, not
  email records.
- Each check handles a bounded batch of new mail and previously rejected
  notifications. The interval applies between checks.

Email bodies and attachment payloads are not persisted by the relay. The
mailbox and Telegram topic remain the message history; SQLite contains
delivery identifiers and states. Treat its backup as private operational
data and protect `.env` with mode `0600`.

## Launch and verify

Validate structure and locale files without a network call:

```sh
tg-contact-relay --config /etc/tg-contact-relay/example/config.yaml --check-config --allow-missing-secrets
```

After the owner fills the account details, run `--check-config` without
`--allow-missing-secrets`, then use the normal systemd unit or CLI. These
checks validate local configuration; they do not prove mailbox login or
Telegram delivery. Send a new test email after startup and inspect the Email
topic. Confirm unread behavior; test a small `.txt` attachment only when
forwarding is enabled.

When HTTP is enabled, `/healthz` reports email as `starting`, `ok` or
`degraded`. Fixed `failed`/`stopped` states mean an unexpected worker exit.
During an IMAP outage the worker logs fixed operation stages and exception
categories, then reconnects. Local processing/SQLite and Telegram delivery faults
are identified separately from IMAP faults. See [safe diagnostics](email-diagnostics.md).
A login-stage IMAP failure alone does not establish an invalid password. On shutdown,
the current IMAP operation finishes before the instance lock is released.

For email-only operation, set `features.telegram_relay` and
`features.web_contact_api` to `false` and set `features.email_relay` to `true`.
Supply a bot token and the administrative group and Email topic IDs. With all
channels enabled, one process owns HTTP, Telegram polling and the email worker
lifecycle.

## SMTP follow-up requirements

Sending email replies is outside this version. Any future SMTP integration
must preserve these boundaries:

- Only an explicitly authorized operator in the configured administrative
  group and Email topic may request a reply. Incoming mail and ordinary topic
  messages must never trigger automatic SMTP delivery.
- Bind an outgoing reply to a persisted, unambiguous original message.
  Construct `In-Reply-To` from its original `Message-ID` and preserve the
  thread's `References`; do not guess them from a subject or pasted text.
- Treat `Reply-To` as untrusted input. Parse and validate the actual recipient,
  reject header injection and ambiguous address lists, and show the recipient
  to the operator before sending. A forged header must not redirect an
  automatic response.
- Prevent loops by identifying the instance's own mailbox, generated replies
  and automated/bounce messages. Deduplicate outgoing requests and enforce
  sending limits; an incoming automatic notification must not cause another
  automatic reply.
- Use a separate reviewed SMTP delivery journal. A timeout after a possible
  send is an uncertain outcome, not permission for an unchecked retry.
