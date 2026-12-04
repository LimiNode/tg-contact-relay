from dataclasses import replace
from pathlib import Path
from string import Formatter
from types import SimpleNamespace

import pytest
import yaml
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import SetMyName

from tg_contact_relay.config import ConfigError, Settings
from tg_contact_relay.locales import BUNDLED, Locales, normalize_language
from tg_contact_relay.profile import sync_profile
from tg_contact_relay.relay import TelegramRelay
from tests.test_relay import FakeBot, FakeMessage, settings

LANGUAGES = ('en', 'ru', 'uk', 'be', 'zh', 'de', 'es', 'pt', 'ja', 'fr')


@pytest.mark.parametrize('language', LANGUAGES)
def test_complete_bundled_templates_have_matching_fields_and_no_instance_brand(language):
    english = yaml.safe_load((BUNDLED/'en.yaml').read_text(encoding='utf-8'))
    data = yaml.safe_load((BUNDLED/f'{language}.yaml').read_text(encoding='utf-8'))
    assert data.keys() == english.keys()
    assert 'LimiNode' not in str(data) and 'lab.' not in str(data)
    formatter = Formatter()
    def fields(text):
        return {(name, spec) for _, name, spec, _ in formatter.parse(text) if name is not None}
    for key in english:
        assert fields(data[key]) == fields(english[key]), (language, key)
    locales = Locales(BUNDLED, LANGUAGES, 'en')
    assert locales.get('ping', language) == data['ping']


@pytest.mark.parametrize('provided,expected', [
    ('en-US','en'), ('EN-us','en'), ('pt-BR','pt'), ('PT_br','pt'), ('zh-CN','zh'),
    ('uk-UA','uk'), ('BE','be'), ('de-DE','de'), ('es','es'), ('ja','ja'), ('fr-CA','fr'),
    ('it','en'), ('', 'en'), (None,'en'), (False,'en'), ('zz-ZZ','en'),
])
def test_language_normalization(provided, expected):
    assert normalize_language(provided, LANGUAGES, 'en') == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('language', LANGUAGES)
async def test_localized_user_commands_ack_and_wait_units(tmp_path, language):
    config = replace(settings(tmp_path/'relay.sqlite3'), languages=LANGUAGES,
                     delivery_ack_countdown=True, delivery_ack_delete_after_seconds=10)
    relay = TelegramRelay(config, bot=FakeBot())
    message = FakeMessage(chat_id=9,user_id=9,message_id=1,text='/start')
    message.from_user.language_code = language.upper() + '-XX'
    for command in ('start', 'help', 'ping'):
        message.text = '/' + command
        await relay._handle_message(message)
        if command == 'start':
            relay.bot.calls.clear()
    assert message.answers[0] == relay.locales.get('hello',language,bot_name=config.bot_name)
    assert '/start' in message.answers[1] and '/health' not in message.answers[1]
    assert message.answers[2] == relay.locales.get('ping',language)
    assert relay._ack_text(message,8) == relay.locales.get('delivered',language)+'\n'+relay.locales.get('delivered_countdown',language,seconds=8)
    for seconds,key,values in [(2,'retry_seconds',{'seconds':2}),(80,'retry_minutes',{'minutes':2}),(4000,'retry_hours',{'hours':2})]:
        assert relay._retry_text(message,seconds) == relay.locales.get(key,language,**values)
    assert not relay.bot.calls
    await relay.stop()


@pytest.mark.asyncio
async def test_text_only_greeting_and_existing_custom_locales(tmp_path):
    data = yaml.safe_load((BUNDLED/'en.yaml').read_text(encoding='utf-8'))
    from tg_contact_relay.locales import MESSAGE_KEYS
    legacy = {key:data[key] for key in MESSAGE_KEYS}
    legacy['delivered'] = 'Custom acknowledgement'
    (tmp_path/'en.yaml').write_text(yaml.safe_dump(legacy),encoding='utf-8')
    config = replace(settings(tmp_path/'relay.sqlite3'), languages=('en',), locales_dir=str(tmp_path), attachments=False)
    relay = TelegramRelay(config,bot=FakeBot())
    message = FakeMessage(chat_id=9,user_id=9,message_id=1,text='/start')
    await relay._handle_message(message)
    assert 'attachment' not in message.answers[-1].lower()
    assert relay.locales.get('delivered') == 'Custom acknowledgement'
    assert relay.locales.get('command_help')
    await relay.stop()


def test_legacy_regional_locale_keeps_matching_bundled_optional_fallback(tmp_path):
    from tg_contact_relay.locales import MESSAGE_KEYS
    russian=yaml.safe_load((BUNDLED/'ru.yaml').read_text(encoding='utf-8'))
    (tmp_path/'ru-RU.yaml').write_text(yaml.safe_dump({key:russian[key] for key in MESSAGE_KEYS}),encoding='utf-8')
    locales=Locales(tmp_path,('ru-RU',),'ru-RU')
    assert locales.get('ping','RU-ru')==russian['ping']


class ProfileBot:
    def __init__(self):
        self.values = {('name', 'it', ''): 'Untouched extra localization'}
        self.writes = []
        self.failure = None
        self.silent_failure = False
        self.throttle = False

    def __getattr__(self, method):
        field = method.removeprefix('get_my_').removeprefix('set_my_')
        if field not in {'name','description','short_description','commands'}:
            raise AssertionError('Unexpected profile operation: '+method)
        async def call(**kwargs):
            scope = kwargs.get('scope')
            key = (field, kwargs['language_code'], scope.model_dump_json() if scope else '')
            if self.throttle:
                self.throttle = False
                raise TelegramRetryAfter(method=SetMyName(name='public'), message='secret diagnostic',retry_after=0)
            if method == self.failure:
                raise TelegramBadRequest(method=SetMyName(name='public'),message='private-token-must-not-leak')
            if method.startswith('set_'):
                self.writes.append((method,kwargs))
                if not self.silent_failure:
                    self.values[key] = kwargs[field]
                return True
            value = self.values.get(key, [] if field == 'commands' else '')
            # Real API models have a private bot binding, absent from configured commands.
            return [command.model_copy().as_(self) for command in value] if field == 'commands' else SimpleNamespace(**{field:value})
        return call


def profile_settings(tmp_path):
    return replace(settings(tmp_path/'relay.sqlite3'), profile={
        language: {'name':language+' Public name','short_description':language+' Public info','description':language+' Public welcome'}
        for language in ('en','ru')})


@pytest.mark.asyncio
async def test_profile_dry_run_apply_readback_and_idempotence(tmp_path):
    config = profile_settings(tmp_path)
    bot = ProfileBot()
    output = []
    assert await sync_profile(bot,config,dry_run=True,output=output.append)
    assert not bot.writes and any('would update' in line for line in output)
    assert await sync_profile(bot,config,output=output.append)
    assert len(bot.writes) == 18  # default + two languages: 9 profile fields and 9 scoped menus
    assert bot.values['name','',''] == bot.values['name','en','']
    assert bot.values['name','it',''] == 'Untouched extra localization'
    assert await sync_profile(bot,config,output=output.append)
    assert len(bot.writes) == 18
    assert {kwargs['language_code'] for _,kwargs in bot.writes} == {'','en','ru'}
    for method,kwargs in bot.writes:
        if method=='set_my_commands':
            names=[command.command for command in kwargs['commands']]
            assert ('health' in names) == (kwargs['scope'].type=='chat_member')


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['get_my_name','set_my_name','readback'])
async def test_partial_profile_errors_are_safe_and_resumable(tmp_path,failure):
    config = profile_settings(tmp_path)
    bot = ProfileBot()
    output = []
    bot.failure = failure if failure!='readback' else None
    bot.silent_failure = failure=='readback'
    assert not await sync_profile(bot,config,output=output.append)
    assert 'private-token-must-not-leak' not in '\n'.join(output)
    if failure=='get_my_name':
        assert not any(name=='set_my_name' for name,_ in bot.writes)
    bot.failure=None
    bot.silent_failure=False
    bot.throttle=True
    assert await sync_profile(bot,config,output=output.append)


@pytest.mark.parametrize('field,limit',[('name',64),('short_description',120),('description',512)])
def test_profile_limits_are_validated_without_revealing_values(tmp_path,field,limit):
    path=tmp_path/'config.yaml'
    texts={'name':'x','short_description':'y','description':'z'}
    texts[field]='s'*limit
    config = {'bot':{'profile':{'en':texts}},'localization':{'directory':str(BUNDLED)}}
    path.write_text(yaml.safe_dump(config),encoding='utf-8')
    assert Settings.from_files(path,environ={}).profile['en'][field] == 's'*limit
    texts[field]+='s'
    path.write_text(yaml.safe_dump(config),encoding='utf-8')
    with pytest.raises(ConfigError) as error:
        Settings.from_files(path,environ={})
    assert texts[field] not in str(error.value)


@pytest.mark.asyncio
async def test_startup_never_synchronizes_profile_or_menus(tmp_path):
    relay=TelegramRelay(settings(tmp_path/'relay.sqlite3'),bot=FakeBot())
    async def validate():
        pass
    async def get_updates(**kwargs):
        relay._stopped.set()
        return []
    async def forbidden(**kwargs):
        pytest.fail('Startup must not write profile or menus')
    relay.validate_telegram=validate
    relay.bot.get_updates=get_updates
    relay.bot.set_my_commands=forbidden
    relay.bot.set_my_name=forbidden
    await relay.run()
    await relay.stop()


@pytest.mark.parametrize('arguments', [['--dry-run'], ['--sync-profile','--check-config'], ['--sync-profile','--allow-missing-secrets']])
def test_cli_rejects_ambiguous_sync_modes(arguments):
    from tg_contact_relay.cli import main
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 2


def test_cli_sync_uses_only_bot_credentials_and_closes_session(tmp_path,monkeypatch,capsys):
    import aiogram
    from tg_contact_relay.cli import main
    bot=ProfileBot()
    closed=[]
    async def close():
        closed.append(True)
    bot.session=SimpleNamespace(close=close)
    config=replace(profile_settings(tmp_path),telegram_admin_chat_id='',telegram_admin_user_ids=(),rate_limit_secret='',turnstile_secret_key='')
    monkeypatch.setattr(Settings,'from_files',classmethod(lambda cls,*args,**kwargs:config))
    monkeypatch.setattr(aiogram,'Bot',lambda token:bot)
    main(['--sync-profile','--dry-run'])
    assert not bot.writes and closed==[True]
    assert 'Dry run' in capsys.readouterr().out


@pytest.mark.parametrize('language',LANGUAGES)
def test_email_interface_is_localized_without_translating_inquiry_contents(language):
    from email.message import EmailMessage
    from tg_contact_relay.email_relay import _email_message
    config=replace(Settings(), languages=LANGUAGES, default_language=language)
    message=EmailMessage()
    message['Subject']='Original subject — 123'
    message.set_content('Исходное обращение. Original inquiry. 原文。')
    message.add_attachment(b'unsupported', maintype='application',subtype='octet-stream',filename='test.exe')
    text,files=_email_message(message.as_bytes(),attachment_limit=100,config=config)
    locale=Locales(BUNDLED,LANGUAGES,language)
    assert text.startswith(locale.get('email_title'))
    assert 'Original subject — 123' in text and 'Исходное обращение. Original inquiry. 原文。' in text
    assert locale.get('email_skip_format') in text and not files


@pytest.mark.parametrize('profile', [[], {'en':{'name':'incomplete'}}, {'fr':{'name':'x','short_description':'y','description':'z'}}])
def test_invalid_profile_mapping_is_rejected(tmp_path, profile):
    path=tmp_path/'config.yaml'
    path.write_text(yaml.safe_dump({'bot':{'profile':profile}}),encoding='utf-8')
    with pytest.raises(ConfigError, match='profile'):
        Settings.from_files(path,environ={})
