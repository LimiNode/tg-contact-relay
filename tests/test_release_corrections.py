import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tg_contact_relay import __version__
from tg_contact_relay import health
from tg_contact_relay import relay as relay_module
from tg_contact_relay.health import RuntimeHealth
from tg_contact_relay.main import create_app
from tg_contact_relay.relay import TelegramRelay
from tests.test_relay import FakeBot, FakeMessage, settings
from tests.test_admin_delivery_ack import failure


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,key',[('bad','delivery_failed'),('forbidden','delivery_failed'),('os','delivery_uncertain'),('timeout','delivery_uncertain'),('server','delivery_uncertain')])
async def test_user_delivery_outcomes_preserve_claims_and_do_not_invite_blind_retry(tmp_path,kind,key):
    relay=TelegramRelay(settings(tmp_path/'relay.sqlite3'),bot=FakeBot())
    relay.store.create_dialog(9,701)
    calls=[]
    async def broken(**kwargs):
        calls.append(kwargs);raise failure(kind)
    relay.bot.copy_message=broken
    message=FakeMessage(chat_id=9,user_id=9,message_id=10,text='Synthetic user message')
    await relay._handle_message(message)
    assert message.answers==[relay.locales.get(key)]
    assert relay.store.delivery_records(state='uncertain')==[(9,10,-1001,'uncertain')]
    await relay._handle_message(message)
    assert len(calls)==1 and len(message.answers)==1
    assert not relay._ack_tasks
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('count,key',[(0,'delivery_failed'),(1,'delivery_partial')])
async def test_user_receives_partial_album_warning_without_poller_failure_or_replay(tmp_path,count,key):
    bot=FakeBot();bot.album_result=count
    relay=TelegramRelay(settings(tmp_path/'relay.sqlite3'),bot=bot)
    relay.store.create_dialog(9,701)
    messages=[FakeMessage(chat_id=9,user_id=9,message_id=n,text='') for n in (10,11,12)]
    for message in messages:
        message.content_type='photo'
    await relay._handle_message(messages[0],messages)
    assert messages[0].answers==[relay.locales.get(key)] and not relay._ack_tasks
    assert len(relay.store.delivery_records(state='uncertain'))==3
    await relay._handle_message(messages[0],messages)
    assert len([name for name,_ in bot.calls if name=='copy_messages'])==1
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('condition',['stalled','network_failure'])
async def test_successful_ack_cleanup_cannot_refresh_polling_or_readiness(tmp_path,monkeypatch,condition):
    now=[0.0]
    fake_time=SimpleNamespace(monotonic=lambda:now[0])
    monkeypatch.setattr(health,'time',fake_time)
    monkeypatch.setattr(relay_module,'time',fake_time)
    config=replace(settings(tmp_path/'relay.sqlite3'),telegram_polling_enabled=True)
    relay=TelegramRelay(config,bot=FakeBot())
    relay.diagnostics.progress('telegram',success=True,poll=True)
    now[0]=200 if condition=='stalled' else 20
    if condition=='network_failure':relay.diagnostics.progress('telegram',success=False)
    previous=relay.diagnostics.telegram.updated
    calls=[]
    async def delete(**kwargs):calls.append(kwargs)
    relay.bot.delete_message=delete
    message=FakeMessage(chat_id=9,user_id=9,message_id=10,text='Synthetic')
    await relay._expire_ack(message,999,now[0])
    assert calls==[{'chat_id':9,'message_id':999}]
    assert relay.diagnostics.telegram.updated==previous
    assert relay.diagnostics.telegram.last_poll==0
    assert not relay.diagnostics.ready
    assert relay.diagnostics.live == (condition=='network_failure')
    await relay.stop()


def test_readiness_requires_a_fresh_completed_poll_not_just_successful_api_calls(tmp_path,monkeypatch):
    now=[0.0]
    monkeypatch.setattr(health,'time',SimpleNamespace(monotonic=lambda:now[0]))
    state=RuntimeHealth(replace(settings(tmp_path/'relay.sqlite3'),telegram_polling_enabled=True))
    state.progress('telegram',success=True)
    assert state.live and not state.ready and state.state('telegram')=='starting'
    state.progress('telegram',success=True,poll=True)
    assert state.ready
    now[0]=100
    state.progress('telegram',success=True)
    assert state.live and not state.ready and state.state('telegram')=='degraded'
    state.progress('telegram',success=True,poll=True)
    assert state.ready


def test_http_and_diagnostics_use_one_installed_package_version(tmp_path):
    config=settings(tmp_path/'relay.sqlite3')
    assert create_app(config).version==RuntimeHealth(config).version==__version__


def test_http_readiness_is_not_ready_before_first_completed_poll(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from tg_contact_relay import main
    from tests.test_lifecycle import StableRelay
    class StartingRelay(StableRelay):
        async def run(self,**kwargs):
            await self.event.wait()
    monkeypatch.setattr(main,'TelegramRelay',StartingRelay)
    config=replace(settings(tmp_path/'relay.sqlite3'),telegram_polling_enabled=True)
    with TestClient(create_app(config)) as client:
        response=client.get('/healthz')
        assert response.status_code==503 and response.json()['polling']=='starting'
