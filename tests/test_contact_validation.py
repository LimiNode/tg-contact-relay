import json
from pathlib import Path

import pytest

from tg_contact_relay.contact_validation import valid_reply_contact

CASES = json.loads((Path(__file__).parent / 'fixtures/reply-contact-cases.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('case', CASES, ids=lambda case: repr(case['value']))
def test_shared_contact_policy(case):
    options = case.get('options', {})
    kwargs = {}
    if 'allowEmail' in options:
        kwargs['allow_email'] = options['allowEmail']
    if 'socialProfiles' in options:
        kwargs['social_profiles'] = tuple(options['socialProfiles'])
    assert valid_reply_contact(case['value'], **kwargs) is case['valid']
