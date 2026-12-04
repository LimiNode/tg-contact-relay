"""Bounded attachment selection; no document execution, archive extraction or network access."""
from __future__ import annotations

import re
import unicodedata
from email.message import EmailMessage

SUPPORTED_EXTENSIONS = frozenset({'jpg', 'jpeg', 'png', 'webp', 'gif', 'pdf', 'docx', 'xlsx', 'pptx', 'txt', 'csv', 'json', 'log'})
_OFFICE = {
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
}
_IMAGE = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png', 'gif': 'image/gif', 'webp': 'image/webp'}
_DANGEROUS = {'exe', 'dll', 'com', 'bat', 'cmd', 'ps1', 'sh', 'js', 'vbs', 'msi', 'scr', 'jar', 'hta', 'lnk'}
SKIP_REASONS = {
    'inline forwarding disabled': 'email_skip_inline', 'unsupported format': 'email_skip_format',
    'unsupported nested attachment': 'email_skip_nested', 'attachment count limit': 'email_skip_count',
    'empty or invalid attachment': 'email_skip_empty', 'file size limit': 'email_skip_file_size',
    'total size limit': 'email_skip_total_size', 'format mismatch or invalid encoding': 'email_skip_mismatch',
}


def safe_filename(value: str) -> str:
    value = unicodedata.normalize('NFC', value).replace('\\', '/').rsplit('/', 1)[-1]
    value = ''.join(c for c in value if unicodedata.category(c) not in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'})
    value = re.sub(r'[<>:"|?*]', '_', value).strip(' .')
    stem, dot, extension = value.rpartition('.')
    return (stem[:100] + dot + extension[:12]) if dot else (value[:100] or 'attachment')


def _format_matches(part: EmailMessage, extension: str, data: bytes) -> bool:
    mime = part.get_content_type()
    if data.startswith((b'MZ', b'\x7fELF', b'#!', b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf')):
        return False
    if extension in _IMAGE:
        if mime not in {_IMAGE[extension], 'application/octet-stream'}:
            return False
        return {
            'jpg': data.startswith(b'\xff\xd8\xff'), 'jpeg': data.startswith(b'\xff\xd8\xff'),
            'png': data.startswith(b'\x89PNG\r\n\x1a\n'), 'gif': data.startswith((b'GIF87a', b'GIF89a')),
            'webp': data[:4] == b'RIFF' and data[8:12] == b'WEBP',
        }[extension]
    if extension == 'pdf':
        return mime in {'application/pdf', 'application/octet-stream'} and data.lstrip().startswith(b'%PDF-')
    if extension in _OFFICE:
        return mime in {_OFFICE[extension], 'application/octet-stream'} and data.startswith(b'PK\x03\x04')
    if mime not in {'text/plain', 'text/csv', 'text/json', 'text/x-log', 'application/json', 'application/octet-stream', 'application/vnd.ms-excel'}:
        return False
    try:
        encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else part.get_content_charset() or 'utf-8-sig'
        text = data.decode(encoding)
    except (UnicodeError, LookupError):
        return False
    return not any(unicodedata.category(c) in {'Cc', 'Cs'} and c not in '\r\n\t' for c in text)


def collect_attachments(message: EmailMessage, *, limit: int, total_limit: int, count_limit: int, inline: bool, allowed: tuple[str, ...], labels=None):
    files: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    total = 0
    stack = [message]
    while stack:
        part = stack.pop()
        filename = part.get_filename()
        candidate = bool(filename or part.get_content_disposition() == 'attachment' or
                         (part.get_content_maintype() == 'image' and part.get('Content-ID')))
        if not candidate and part.is_multipart():
            stack.extend(reversed(part.get_payload()))
            continue
        if not candidate:
            continue
        inline_image = part.get_content_maintype() == 'image' and part.get_content_disposition() != 'attachment'
        name = safe_filename(filename or ('inline-' + str(len(files) + len(skipped) + 1) + '.' + part.get_content_subtype()))
        extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        reason = None
        if inline_image and not inline:
            reason = 'inline forwarding disabled'
        elif extension not in allowed or any(segment.lower() in _DANGEROUS for segment in name.split('.')[:-1]):
            reason = 'unsupported format'
        elif part.is_multipart():
            reason = 'unsupported nested attachment'
        elif len(files) >= count_limit:
            reason = 'attachment count limit'
        if reason is None:
            data = part.get_payload(decode=True) or b''
            if not data:
                reason = 'empty or invalid attachment'
            elif len(data) > limit:
                reason = 'file size limit'
            elif total + len(data) > total_limit:
                reason = 'total size limit'
            elif part.defects or not _format_matches(part, extension, data):
                reason = 'format mismatch or invalid encoding'
            else:
                files.append((name, data))
                total += len(data)
        if reason:
            skipped.append(f'{name}: {labels.get(reason, reason) if labels else reason}')
    return files, skipped
