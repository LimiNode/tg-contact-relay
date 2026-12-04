import json
from dataclasses import replace
from email.message import EmailMessage
from email.policy import SMTP

import pytest

from tg_contact_relay.config import Settings
from tg_contact_relay.email_files import SUPPORTED_EXTENSIONS
from tg_contact_relay.email_relay import _email_message, MimeLimitError, EmailRelay
from tg_contact_relay.telegram import TelegramClient, TelegramRejectedError, TelegramTransportError
from tests.test_email_relay import Mailbox, Telegram, delivery_states, relay_settings

PNG = b'\x89PNG\r\n\x1a\n' + b'synthetic image'
PDF = b'%PDF-1.4\nsynthetic PDF'


def config(**values):
    options = dict(email_forward_attachments=True, email_forward_inline_images=True,
                   email_allowed_extensions=tuple(SUPPORTED_EXTENSIONS))
    options.update(values)
    return replace(Settings(), **options)


def parse(message, settings=None):
    settings = settings or config()
    return _email_message(message.as_bytes(policy=SMTP), attachment_limit=settings.email_max_attachment_bytes, config=settings)


def letter():
    m = EmailMessage()
    m['Subject'] = 'Synthetic MIME check'
    m.set_content('Plain body')
    return m


def test_images_pdf_and_unicode_office_preserve_bytes():
    m = letter()
    for data, mime, name in [(PNG, 'image/png', 'photo.png'), (PNG, 'image/png', 'другая.png'),
                             (PDF, 'application/pdf', 'paper.pdf'),
                             (b'PK\x03\x04original office bytes', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', '../проект\u202e.docx')]:
        main, sub = mime.split('/')
        m.add_attachment(data, maintype=main, subtype=sub, filename=name)
    text, files = parse(m, config(email_max_attachment_count=10))
    assert [name for name, _ in files] == ['photo.png', 'другая.png', 'paper.pdf', 'проект.docx']
    assert [data for _, data in files] == [PNG, PNG, PDF, b'PK\x03\x04original office bytes']
    assert 'Skipped' not in text


def test_nested_related_and_remote_images():
    m = letter()
    m.add_alternative('<p>HTML</p><img src="cid:local"><img src="https://invalid.test/tracker">', subtype='html')
    m.get_payload()[1].add_related(PNG, maintype='image', subtype='png', cid='<local>')
    text, files = parse(m)
    assert 'Plain body' in text and 'https://' not in text
    assert len(files) == 1 and files[0][1] == PNG
    text, files = parse(m, config(email_forward_inline_images=False))
    assert files == [] and 'inline forwarding disabled' in text


@pytest.mark.parametrize('settings,reason', [
    (config(email_max_attachment_bytes=8), 'file size limit'),
    (config(email_max_total_attachment_bytes=len(PNG)), 'total size limit'),
    (config(email_max_attachment_count=1), 'attachment count limit'),
])
def test_limits_report_safe_name_and_reason(settings, reason):
    m = letter()
    m.add_attachment(PNG, maintype='image', subtype='png', filename='first.png')
    m.add_attachment(PNG, maintype='image', subtype='png', filename='..\\second\u202e.png')
    text, files = parse(m, settings)
    assert reason in text and 'second.png' in text and '\u202e' not in text and '..\\' not in text
    assert len(files) <= 1


def test_dangerous_unsupported_and_mismatched_formats():
    m = letter()
    for data, name in [(b'MZexecutable', 'program.exe'), (b'MZdisguised', 'image.png'), (PDF, 'program.exe.pdf'),
                       (b'PK\x03\x04archive', 'archive.zip'), (b'<html>not an image</html>', 'fake.png')]:
        m.add_attachment(data, maintype='application', subtype='octet-stream', filename=name)
    text, files = parse(m)
    assert files == []
    assert 'unsupported format' in text and 'format mismatch' in text


def test_mime_part_count_is_bounded_during_parsing():
    m = letter()
    for i in range(10):
        m.add_attachment(b'plain', maintype='text', subtype='plain', filename=f'{i}.txt')
    with pytest.raises(MimeLimitError):
        parse(m, config(email_max_mime_parts=3))


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [TelegramRejectedError, TelegramTransportError])
async def test_partial_attachment_delivery_is_not_replayed(monkeypatch, relay_settings, error):
    mail = Mailbox()
    mail.install(monkeypatch)
    class Transport(Telegram):
        async def send_document(self, filename, content, *, topic_id, reply_to_message_id):
            assert reply_to_message_id == 501
            self.documents.append((filename, content, topic_id))
            if len(self.documents) == 2:
                raise error('synthetic attachment failure')
    tg = Transport()
    settings = replace(relay_settings, email_forward_attachments=True, email_allowed_extensions=('png', 'pdf'))
    relay = EmailRelay(settings, tg)
    await relay.poll_once()
    m = letter()
    m.add_attachment(PNG, maintype='image', subtype='png', filename='one.png')
    m.add_attachment(PDF, maintype='application', subtype='pdf', filename='two.pdf')
    uid = mail.add(m.as_bytes(policy=SMTP))
    await relay.poll_once()
    await EmailRelay(settings, tg).poll_once()
    assert len(tg.texts) == 1 and len(tg.documents) == 2
    assert delivery_states(settings) == [(mail.validity, uid, 'uncertain')]
    assert PNG not in settings.database_file.read_bytes() and PDF not in settings.database_file.read_bytes()


@pytest.mark.asyncio
async def test_telegram_files_reply_to_confirmed_parent_and_optional_photo(monkeypatch):
    calls = []
    async def post(self, method, **kwargs):
        calls.append((method, kwargs))
        return {'message_id': 800}
    monkeypatch.setattr(TelegramClient, '_post', post)
    client = TelegramClient('fake', '-1001')
    parent = await client.send_text('test', topic_id=9)
    await client.send_document('документ.pdf', PDF, topic_id=9, reply_to_message_id=parent)
    await client.send_photo('image.png', PNG, topic_id=9, reply_to_message_id=parent)
    for method, kwargs in calls[1:]:
        assert json.loads(kwargs['data']['reply_parameters']) == {'message_id': 800, 'allow_sending_without_reply': False}
    assert calls[1][1]['files']['document'][1] == PDF
    assert calls[2][0] == 'sendPhoto'
