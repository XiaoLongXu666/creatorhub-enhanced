"""Focused XHS fixtures from the native DOM/protocol observed in November 2026.

No network, account profiles or platform writes. Encrypted native IM envelopes
remain blocked until their recipient and message evidence can be verified.
"""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from fastapi import Request
from sqlmodel import SQLModel, Session, create_engine

from app import db, interaction_service
from app.browser.xhs_selectors import unique_visible_locator, find_unique_visible
from app.platforms.xhs.browser_writes import _find_reply_target, _exact_reply_entry
from app.platforms.xhs.note_context import note_context, remember_note_context
from app.comment_reads import save_read_state
from app.models import (CommentWatch, CommentRecord, CommentTask, DouyinAccount,
                        InteractionIntent, KeywordCollectionContent, AccountWork)
from app.platforms.interaction import WriteOutcome, WriteState, InteractionRequest, UserRef


def run(value):
    return asyncio.run(value)


class Loc:
    def __init__(self, visible=(), **children):
        self.visible, self.children = visible, children
    async def count(self): return len(self.visible)
    async def is_visible(self): return self.visible == (True,)
    async def is_enabled(self): return True
    def nth(self, n): return Loc((self.visible[n],))
    def locator(self, selector): return self.children.get(selector, Loc())
    def get_by_text(self, *args, **kwargs): return self.children.get('text', Loc())


def test_native_comment_id_and_numeric_reply_icon():
    reply = Loc((True,))
    row = Loc((True,), **{
        ':scope > .comment-inner-container > .right > .info > .interactions > .reply': reply,
        'text': Loc((True, True)),  # child replies must not select the target
    })
    selectors = []
    def lookup(selector):
        selectors.append(selector)
        return row if '.comment-item[id="comment-child123"]' in selector else Loc()
    page = NS(locator=lookup)
    found = run(_find_reply_target(page, 'child123', 'same text as another comment'))
    assert found is row and run(_exact_reply_entry(found)) is reply
    assert run(_find_reply_target(page, 'wrong123', 'same text as another comment')) is None
    assert all('same text' not in s for s in selectors)
    with pytest.raises(ValueError):
        run(_find_reply_target(page, 'unsafe"]', ''))


def test_hidden_duplicate_is_ignored_but_visible_ambiguity_stops_fallback():
    assert run(unique_visible_locator(Loc((False, True)))) is not None
    with pytest.raises(ValueError, match='ambiguous'):
        run(unique_visible_locator(Loc((True, True))))
    page = NS(locator=lambda _: Loc((True, True)))
    with pytest.raises(ValueError, match='ambiguous'):
        run(find_unique_visible(page, 'comment.editor'))


def test_creator_profile_token_never_becomes_note_token():
    watch = CommentWatch(platform='xhs', kind='user', xsec_token='profile-token')
    assert note_context(watch, 'note') == {}
    remember_note_context(watch, 'note', 'note-token', 'pc_user')
    save_read_state(watch, [], transport='browser', work_id='other')
    assert note_context(watch, 'note')['xsec_token'] == 'note-token'
    assert note_context(watch, 'note')['xsec_source'] == 'pc_user'
    assert note_context(watch, 'other') == {}


@pytest.mark.parametrize('source', [
    KeywordCollectionContent(platform='xhs',job_id=1,aweme_id='note',xsec_token='token',xsec_source='pc_search'),
    AccountWork(platform='xhs',account_id=1,item_id='note',xsec_token='token',raw_json=json.dumps(
        {'id':'note','xsec_token':'token','xsec_source':'pc_search'})),
])
def test_source_context_is_bound_to_note_and_token(source):
    assert note_context(source, 'note')['xsec_source'] == 'pc_search'
    assert note_context(source, 'wrong') == {}
    source.platform = 'douyin'
    assert note_context(source, 'note') == {}


def test_drafts_keep_note_context_and_idempotency_without_releasing(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///' + str(tmp_path/'drafts.db'))
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, '_engine', engine)
    with Session(engine) as s:
        acc = DouyinAccount(platform='xhs', sec_uid='self')
        s.add(acc);s.commit();s.refresh(acc)
        watch = CommentWatch(platform='xhs',kind='user',account_id=acc.id,xsec_token='profile-token')
        remember_note_context(watch, 'note', 'note-token', 'pc_user')
        s.add(watch);s.commit();s.refresh(watch)
        row = CommentRecord(platform='xhs',watch_id=watch.id,aweme_id='note',comment_id='child',
                            reply_to='parent',root_comment_id='root',user_uid='self')
        s.add(row);s.commit();s.refresh(row)
        body = dict(account_id=acc.id,platform='xhs',operation='comments.reply_exact',content='draft',
                    targets=[dict(source_type='watch',source_record_id=watch.id,record_id=row.id)])
    req = Request({'type':'http','headers':[(b'idempotency-key',b'xhs-draft-context-001')]})
    result = interaction_service.create_batch(body,req)
    replay = interaction_service.create_batch(body,req)
    assert replay['replayed'] and all(replay[k] == v for k, v in result.items())
    with Session(engine) as s:
        intent = s.get(InteractionIntent,result['intent_ids'][0]);task=interaction_service.task_for(s,intent)
        snapshot=json.loads(intent.snapshot_json)
        assert task.status=='draft' and task.interaction_hold and task.xsec_token=='note-token'
        assert snapshot['note_context']=={'work_id':'note','xsec_source':'pc_user'}
        assert snapshot['comment_ref']['parent_comment_id']=='parent'
        assert 'note-token' not in intent.snapshot_json and 'profile-token' not in intent.snapshot_json
    body['operation']='dm.send_first'
    result=interaction_service.create_batch(body,Request({'type':'http','headers':[(b'idempotency-key',b'xhs-self-dm-context-001')]}))
    with Session(engine) as s:
        intent=s.get(InteractionIntent,result['intent_ids'][0]);task=interaction_service.task_for(s,intent)
        assert 'recipient_is_sender' in interaction_service.eligibility(s,intent,task)['review_reasons']
    engine.dispose()


@pytest.mark.parametrize('total,rows,expected',[
    (0,[],('absent','')),
    (200,[],'unknown'),
    (1,[{'user_id':'self','chat_user_id':'peer'}],('existing','peer')),
    (1,[{'user_id':'wrong','chat_user_id':'peer'}],'conflict'),
    (1,[{'user_id':'self','chat_user_id':'peer','group_chat':True}],'conflict'),
])
def test_native_conversation_binding_and_incomplete_list(monkeypatch,total,rows,expected):
    from app.browser import xhs_im
    response={'status':200,'body':{'success':True,'code':0,'data':{'total':total,'chats':rows}}}
    monkeypatch.setattr(xhs_im,'_page_json',AsyncMock(return_value=response))
    if isinstance(expected,tuple):
        assert run(xhs_im.resolve_conversation_in_page(object(),'peer','self'))==expected
    else:
        with pytest.raises(ValueError,match=expected):run(xhs_im.resolve_conversation_in_page(object(),'peer','self'))


@pytest.mark.parametrize('kind', ['matching','wrong_sender','wrong_recipient','wrong_id','group','read_error'])
def test_dm_ack_requires_exact_history(monkeypatch,kind):
    from app.browser.xhs_dm_evidence import confirm_message
    from app.browser import xhs_im
    req=InteractionRequest(platform='xhs',account_id=3,operation='dm.send_first',transport='browser',
                           user=UserRef('xhs',uid='peer'),text='text')
    outcome=WriteOutcome(WriteState.SUBMITTED,'xhs','dm.send_first','browser',result_id='mid',
                         evidence=('native_message_ack',),
                         related_ids=(('conversation_id','peer'),))
    m=dict(server_msg_id='mid',sender_uid='self',receiver_uid='peer',text='text',group_chat=False)
    if kind=='wrong_sender':m['sender_uid']='other'
    if kind=='wrong_recipient':m['receiver_uid']='other'
    if kind=='wrong_id':m['server_msg_id']='older-message'
    if kind=='group':m['group_chat']=True
    monkeypatch.setattr(xhs_im,'fetch_history_in_page',AsyncMock(return_value=({'messages':[m]},'failed' if kind=='read_error' else '')))
    result=run(confirm_message(outcome,page=object(),sender_uid='self',request=req))
    assert result.state==(WriteState.CONFIRMED if kind=='matching' else WriteState.SUBMITTED)


@pytest.mark.parametrize('submit_control', ['button', 'native_enter', 'unknown_editor'])
def test_encrypted_native_dm_is_aborted_before_network(monkeypatch, submit_control):
    from app.browser import xhs_dm
    monkeypatch.setattr('app.browser.xhs_dm_target.verify_active_recipient', AsyncMock())
    route=NS(request=NS(method='POST',post_data=json.dumps({'message':'encrypted-native-payload'})),
             abort=AsyncMock(),continue_=AsyncMock(),fallback=AsyncMock())
    handlers=[]
    async def install(pattern,handler):handlers.append(handler)
    async def click():await handlers[0](route)
    async def press(key):
        assert key == 'Enter'
        await click()
    locator=NS(is_editable=AsyncMock(return_value=True),click=click,
               evaluate=AsyncMock(return_value=submit_control=='native_enter'),
               press=AsyncMock(side_effect=press))
    page=NS(url='https://www.xiaohongshu.com/chat/peer',route=install,unroute=AsyncMock(),
            on=lambda *a:None,remove_listener=lambda *a:None,is_closed=lambda:False)
    policy=NS(type_short=AsyncMock(),insert_long=AsyncMock(),pause=AsyncMock())
    async def click_visible(loc):await loc.click()
    policy.click_visible=click_visible
    async def visible(page, policy, group, **kwargs):
        return (None, '') if group=='dm.submit' and submit_control!='button' else (locator,'fixture')
    monkeypatch.setattr(xhs_dm,'_wait_visible',visible)
    ok,error=run(xhs_dm.send_xhs_dm_page(NS(xhs_interaction=policy),page,'text',target_uid='peer',strict=True))
    policy.insert_long.assert_awaited_once_with(locator,'text',page=page)
    policy.type_short.assert_not_awaited()
    if submit_control == 'unknown_editor':
        assert not ok and error=='web_dm_send_entry_unavailable'
        route.abort.assert_not_awaited();locator.press.assert_not_awaited()
        return
    assert not ok and error=='xhs_encrypted_dm_request_unverified:request_aborted'
    route.abort.assert_awaited_once();route.continue_.assert_not_awaited();route.fallback.assert_not_awaited()
    assert locator.press.await_count == (1 if submit_control=='native_enter' else 0)


def test_native_dm_icon_is_found_but_generic_search_is_not_editor():
    icon=Loc((True,))
    page=NS(locator=lambda selector:icon if selector=='button.xhs-user-im-btn[title="发消息"]' else Loc(),
            get_by_text=lambda *a,**kw:Loc())
    assert run(find_unique_visible(page,'dm.entry'))[0] is icon
    page.locator=lambda selector:Loc((True,)) if selector=='input[type="text"]' else Loc()
    assert run(find_unique_visible(page,'dm.editor'))[0] is None


def test_first_contact_popup_stops_without_typing_or_submitting(monkeypatch):
    from app.browser import xhs_dm
    from patchright._impl._async_base import mapping
    popup=NS(close=AsyncMock())
    listeners={}
    async def click_visible(_):listeners['popup'](popup)
    def on(event, callback):
        # The real SDK decorates callbacks. A permissive mock hid the failure
        # when list.append was passed directly as the native popup handler.
        listeners[event] = mapping.wrap_handler(callback)
    def remove_listener(event, callback):
        if event in listeners:
            assert listeners[event] is mapping.wrap_handler(callback)
            listeners.pop(event)
    page=NS(url='https://www.xiaohongshu.com/user/profile/peer',
        on=on,remove_listener=remove_listener)
    policy=NS(click_visible=click_visible,pause=AsyncMock(),type_short=AsyncMock())
    monkeypatch.setattr(xhs_dm,'_wait_visible',AsyncMock(side_effect=[(None,''),(object(),'profile_entry')]))
    submit=AsyncMock()
    ok,error=run(xhs_dm.send_xhs_dm_page(NS(xhs_interaction=policy),page,'text',strict=True,on_submit=submit))
    assert not ok and error=='xhs_dm_popup_target_unverified'
    policy.type_short.assert_not_awaited();submit.assert_not_awaited();popup.close.assert_awaited_once()
    assert not listeners


@pytest.mark.parametrize('failure_stage', ['register_popup_listener', 'click_entry', 'wait_entry'])
def test_dm_entry_errors_report_stage_and_clean_up_without_sending(monkeypatch, caplog, failure_stage):
    from app.browser import xhs_dm
    from patchright._impl._async_base import mapping
    secret = 'signed-url-token-and-private-editor-content'
    listeners = {}
    popup = NS(close=AsyncMock())
    def on(event, callback):
        if failure_stage == 'register_popup_listener':
            raise AttributeError(secret)
        listeners[event] = mapping.wrap_handler(callback)
    def remove_listener(event, callback):
        assert listeners[event] is mapping.wrap_handler(callback)
        listeners.pop(event)
    async def click_visible(_):
        if failure_stage == 'click_entry':
            raise AttributeError(secret)
        listeners['popup'](popup)
    async def pause(*_):
        raise AttributeError(secret)
    page = NS(url='https://www.xiaohongshu.com/user/profile/peer', on=on, remove_listener=remove_listener)
    policy = NS(click_visible=click_visible, pause=pause, type_short=AsyncMock())
    monkeypatch.setattr(xhs_dm, '_wait_visible', AsyncMock(side_effect=[(None, ''), (object(), 'profile_entry')]))
    submit = AsyncMock()
    ok, error = run(xhs_dm.send_xhs_dm_page(NS(xhs_interaction=policy), page, 'draft',
        strict=True, on_submit=submit))
    assert not ok and f'stage={failure_stage}' in error and 'AttributeError' in error
    assert f'stage={failure_stage}' in caplog.text and 'locations=xhs_dm.py:' in caplog.text
    assert secret not in error + caplog.text
    assert not listeners
    assert popup.close.await_count == (1 if failure_stage == 'wait_entry' else 0)
    policy.type_short.assert_not_awaited()
    submit.assert_not_awaited()
