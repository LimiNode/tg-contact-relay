import asyncio
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
import yaml
from aiogram.enums import ChatType
from aiogram.exceptions import (TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramNotFound,
                                TelegramUnauthorizedError, TelegramConflictError, TelegramRetryAfter, TelegramServerError, TelegramNetworkError)
from aiogram.methods import CopyMessage

from tg_contact_relay.config import ConfigError, Settings
from tg_contact_relay.relay import TelegramRelay
from tests.test_delivery_ack import Bot, Message, clock
from tests.test_relay import FakeMessage

LANGUAGES=('en','ru','uk','be','zh','de','es','pt','ja','fr')


class Operator(FakeMessage):
    def __init__(self, number=10, language='en'):
        super().__init__(chat_id=-1001,user_id=42,message_id=number,text='Synthetic operator reply',
                         thread_id=701,chat_type=ChatType.SUPERGROUP)
        self.from_user.language_code=language


class OperatorBot(Bot):
    before_ack=None

    async def send_message(self,**kwargs):
        self.fail('send')
        if self.before_ack:
            self.before_ack()
        self.calls.append(('send_message',kwargs))
        return SimpleNamespace(message_id=9900)


def build(tmp_path,**options):
    values=dict(telegram_admin_chat_id='-1001',telegram_admin_user_ids=(42,),
                database_path=str(tmp_path/'relay.sqlite3'),languages=LANGUAGES,
                delivery_ack_admin_enabled=True,delivery_ack_delete_after_seconds=10,
                delivery_ack_countdown=True)
    values.update(options)
    bot=OperatorBot()
    relay=TelegramRelay(replace(Settings(),**values),bot=bot)
    relay.store.create_dialog(9,701)
    return relay,bot


def successes(bot):
    return [kw for name,kw in bot.calls if name=='send_message']


@pytest.mark.asyncio
@pytest.mark.parametrize('language',LANGUAGES)
async def test_success_is_localized_and_deleted_only_in_operator_topic(tmp_path,clock,language):
    relay,bot=build(tmp_path)
    message=Operator(language=language.upper()+'-XX')
    def state_committed_before_ack():
        assert relay.store.delivery_records(state='delivered')==[(-1001,10,9,'delivered')]
        assert relay.store.route_for_admin_message(10) is not None
    bot.before_ack=state_committed_before_ack
    await relay._handle_message(message)
    assert clock[0]==0
    notices=successes(bot)
    assert notices==[dict(chat_id=-1001,message_thread_id=701,text=relay.locales.get('delivered',language)+'\n'+relay.locales.get('delivered_countdown',language,seconds=10))]
    await asyncio.gather(*relay._ack_tasks)
    assert [(name,kw) for name,kw in bot.calls if name=='delete']==[('delete',{'chat_id':-1001,'message_id':9900})]
    assert all(kw['chat_id']==-1001 and kw['message_id']==9900 for name,kw in bot.calls if name=='edit')
    # Neither a replay nor the bot's own service message can create another delivery/ack.
    await relay._handle_message(message)
    own=Operator(9900,language);own.from_user.is_bot=True
    await relay._handle_message(own)
    assert len(successes(bot))==1 and len([n for n,_ in bot.calls if n=='copy_message'])==1
    assert not relay._ack_tasks
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('user,admin,master',[(True,False,True),(False,True,True),(True,True,False),(True,True,True)])
async def test_direction_switches_are_independent_with_legacy_master(tmp_path,user,admin,master):
    relay,bot=build(tmp_path,delivery_ack_user_enabled=user,delivery_ack_admin_enabled=admin,
                    delivery_ack_enabled=master,delivery_ack_delete_after_seconds=0)
    user_message=Message()
    await relay._deliver(user_message,relay.store.get_dialog(9),admin=False)
    await relay._handle_message(Operator())
    assert bool(user_message.answers)==(user and master)
    assert bool(successes(bot))==(admin and master)
    assert len(relay.store.delivery_records(state='delivered'))==2
    await relay.stop()


def failure(kind):
    method=CopyMessage(chat_id=9,from_chat_id=-1001,message_id=10)
    if kind=='os':return OSError('private diagnostic')
    if kind=='timeout':return asyncio.TimeoutError('private diagnostic')
    classes={'bad':TelegramBadRequest,'forbidden':TelegramForbiddenError,'missing':TelegramNotFound,
             'unauthorized':TelegramUnauthorizedError,'conflict':TelegramConflictError,'server':TelegramServerError,
             'network':TelegramNetworkError,'unknown':TelegramAPIError}
    if kind=='retry':return TelegramRetryAfter(method=method,message='private diagnostic',retry_after=31)
    return classes[kind](method=method,message='private diagnostic')


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,key',[
    *[(kind,'admin_delivery_failed') for kind in ('bad','forbidden','missing','unauthorized','conflict','retry')],
    *[(kind,'admin_delivery_uncertain') for kind in ('server','network','unknown','os','timeout')],
])
async def test_rejection_and_uncertain_outcomes_are_persistent_and_not_retried(tmp_path,kind,key,caplog):
    relay,bot=build(tmp_path)
    async def broken(**kwargs):
        bot.calls.append(('copy_message',kwargs))
        raise failure(kind)
    bot.copy_message=broken
    message=Operator(language='ru')
    await relay._handle_message(message)
    assert message.answers==[relay.locales.get(key,'ru')]
    assert not successes(bot) and not relay._ack_tasks
    assert relay.store.delivery_records(state='uncertain')==[(-1001,10,9,'uncertain')]
    await relay._handle_message(message)
    assert len([n for n,_ in bot.calls if n=='copy_message'])==1 and len(message.answers)==1
    assert 'private diagnostic' not in caplog.text
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('count,key',[(0,'admin_delivery_failed'),(1,'admin_delivery_partial'),(2,'admin_delivery_partial'),(3,None)])
async def test_album_has_one_ack_only_after_all_items_are_committed(tmp_path,clock,count,key):
    relay,bot=build(tmp_path)
    bot.album_result=count
    messages=[Operator(number) for number in (10,11,12)]
    def all_committed():
        assert len(relay.store.delivery_records(state='delivered'))==3
        assert all(relay.store.route_for_admin_message(number) for number in (10,11,12))
    bot.before_ack=all_committed
    await relay._handle_message(messages[0],messages)
    if key:
        assert messages[0].answers==[relay.locales.get(key,'en')]
        assert not successes(bot) and not relay._ack_tasks
        assert len(relay.store.delivery_records(state='uncertain'))==3
        assert all(relay.store.route_for_admin_message(number) is None for number in (10,11,12))
    else:
        assert len(successes(bot))==1 and len(relay._ack_tasks)==1
        await asyncio.gather(*relay._ack_tasks)
        assert len([n for n,_ in bot.calls if n=='delete'])==1
    await relay._handle_message(messages[0],messages)
    assert len([n for n,_ in bot.calls if n=='copy_messages'])==1
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('case,key',[('blocked','admin_dialog_blocked'),('unsupported','admin_unsupported_type'),('unsupported_album','admin_unsupported_type')])
async def test_preflight_refusals_do_not_claim_or_silently_drop_reply(tmp_path,case,key):
    relay,bot=build(tmp_path)
    message=Operator()
    album=None
    if case=='blocked':relay.store.set_status(9,'blocked')
    if case=='unsupported':message.content_type='contact'
    if case=='unsupported_album':
        bad=Operator(11);bad.content_type='contact';album=[message,bad]
    await relay._handle_message(message,album)
    assert message.answers==[relay.locales.get(key)]
    assert not bot.calls and not relay._ack_tasks
    assert not relay.store.delivery_records()
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',['send','edit','delete'])
async def test_service_notice_failure_does_not_change_success_or_repeat_reply(tmp_path,clock,operation,caplog):
    relay,bot=build(tmp_path)
    bot.failure=operation
    message=Operator()
    await relay._handle_message(message)
    await asyncio.gather(*relay._ack_tasks)
    assert relay.store.delivery_records(state='delivered')==[(-1001,10,9,'delivered')]
    assert not message.answers
    await relay._handle_message(message)
    assert len([n for n,_ in bot.calls if n=='copy_message'])==1
    assert 'private diagnostic' not in caplog.text
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['route','state'])
async def test_no_success_ack_when_required_sqlite_write_fails(tmp_path,monkeypatch,stage):
    relay,bot=build(tmp_path)
    if stage=='route':
        def fail(**kwargs):raise sqlite3.OperationalError('private database diagnostic')
        monkeypatch.setattr(relay.store,'add_route',fail)
    else:
        original=relay.store.delivery_state
        def fail(source,message,target,state):
            if state=='delivered':raise sqlite3.OperationalError('private database diagnostic')
            return original(source,message,target,state)
        monkeypatch.setattr(relay.store,'delivery_state',fail)
    message=Operator()
    await relay._handle_message(message)
    assert not successes(bot) and not relay._ack_tasks
    assert message.answers==[relay.locales.get('admin_delivery_uncertain')]
    assert relay.store.delivery_records(state='uncertain')==[(-1001,10,9,'uncertain')]
    await relay._handle_message(message)
    assert len([n for n,_ in bot.calls if n=='copy_message'])==1
    await relay.stop()


@pytest.mark.asyncio
async def test_partial_album_bookkeeping_preserves_already_delivered_claim(tmp_path,monkeypatch):
    relay,bot=build(tmp_path)
    messages=[Operator(number) for number in (10,11,12)]
    original=relay.store.add_route
    def fail_second(**kwargs):
        if kwargs['source_message_id']==11:raise sqlite3.OperationalError('private database diagnostic')
        return original(**kwargs)
    monkeypatch.setattr(relay.store,'add_route',fail_second)
    await relay._handle_message(messages[0],messages)
    assert relay.store.delivery_records(state='delivered')==[(-1001,10,9,'delivered')]
    assert relay.store.delivery_records(state='uncertain')==[(-1001,11,9,'uncertain'),(-1001,12,9,'uncertain')]
    assert not successes(bot) and not relay._ack_tasks
    assert messages[0].answers==[relay.locales.get('admin_delivery_uncertain')]
    await relay._handle_message(messages[0],messages)
    assert len([n for n,_ in bot.calls if n=='copy_messages'])==1
    await relay.stop()


@pytest.mark.asyncio
async def test_error_notice_transport_failure_does_not_repeat_delivery(tmp_path):
    relay,bot=build(tmp_path)
    async def broken_copy(**kwargs):
        bot.calls.append(('copy_message',kwargs));raise failure('bad')
    async def broken_notice(text):raise OSError('private notice diagnostic')
    bot.copy_message=broken_copy
    message=Operator();message.answer=broken_notice
    await relay._handle_message(message)
    await relay._handle_message(message)
    assert len([n for n,_ in bot.calls if n=='copy_message'])==1
    assert relay.store.delivery_records(state='uncertain')==[(-1001,10,9,'uncertain')]
    assert not relay._ack_tasks
    await relay.stop()


@pytest.mark.asyncio
async def test_stopping_cancels_operator_ack_timer(tmp_path,monkeypatch):
    relay,bot=build(tmp_path)
    started=asyncio.Event()
    async def wait(seconds):
        started.set();await asyncio.Event().wait()
    monkeypatch.setattr(asyncio,'sleep',wait)
    await relay._handle_message(Operator())
    await started.wait()
    tasks=list(relay._ack_tasks)
    await relay.stop()
    assert all(task.cancelled() for task in tasks) and not relay._ack_tasks
    assert not any(n=='delete' for n,_ in bot.calls)


def test_legacy_config_keeps_operator_acks_off_and_user_acks_on(tmp_path):
    path=tmp_path/'config.yaml'
    path.write_text(yaml.safe_dump({'notifications':{'delivery_ack':{'enabled':True}}}),encoding='utf-8')
    config=Settings.from_files(path,environ={},validate_locales=False)
    assert config.delivery_ack_enabled and config.delivery_ack_user_enabled and not config.delivery_ack_admin_enabled
    for key in ('user_enabled','admin_enabled'):
        path.write_text(yaml.safe_dump({'notifications':{'delivery_ack':{key:1}}}),encoding='utf-8')
        with pytest.raises(ConfigError,match=key):Settings.from_files(path,environ={},validate_locales=False)
