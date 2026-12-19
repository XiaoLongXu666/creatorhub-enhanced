"""PR 3: deterministic fakes/temporary SQLite, never platform accounts or sends."""
import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.usefixtures("signed_mall_license")
from sqlmodel import Session, select

from app import db
from app.config import Config
from app.engine.monitor import MonitorEngine
from app.engine.interaction import execute_interaction_task
from app.models import CommentTask, DouyinAccount, TaskSubmission
from app.platforms.interaction import (CommentRef, UserRef, InteractionRequest,
    CapabilityVerification, WriteOutcome, WriteState, capability)
from app.platforms.interaction_adapters import DouyinInteractionAdapter
from app.platforms.write_evidence import CommentWriteProbe, comment_outcome, exact_comment_selector
from app.submissions import claim_platform_write, saved_write_outcome, write_receipt_key


def run(coro):
    return asyncio.run(coro)


def comment_payload(cid='new', parent='target', work='work'):
    return {'status_code': 0, 'comment': {'cid': cid, 'reply_id': parent, 'aweme_id': work}}


@pytest.mark.parametrize('platform', ['douyin', 'xhs'])
@pytest.mark.parametrize('parent,work,expected', [
    ('target','work',WriteState.CONFIRMED), ('other','work',WriteState.UNCERTAIN),
    ('target','other',WriteState.UNCERTAIN), ('','work',WriteState.SUBMITTED)])
def test_response_requires_exact_reply_relation(platform, parent, work, expected):
    payload = comment_payload(parent=parent, work=work)
    if platform == 'xhs':
        payload = {'code': 0, 'data': {'comment': {'id': 'new', 'note_id': work, 'target_comment_id': parent}}}
    result = comment_outcome(platform, 'api', 'work', 'target', payload)
    assert result.state == expected and result.result_id == 'new'
    assert not result.allows_fallback
    assert dict(result.related_ids)['parent_comment_id'] == 'target'


@pytest.mark.parametrize('payload,expected', [
    ({'status_code':0}, WriteState.SUBMITTED), (None, WriteState.UNCERTAIN),
    ({'status_code':9}, WriteState.REJECTED)])
def test_http_acceptance_missing_payload_and_rejection(payload, expected):
    assert comment_outcome('douyin','api','work','target',payload).state == expected


@pytest.mark.parametrize('parent', ['target','other',''])
def test_outbound_browser_post_is_bound_to_id_not_same_text(parent):
    probe=CommentWriteProbe('douyin','work','target','identical text')
    request=SimpleNamespace(method='POST', post_data=json.dumps({
        'aweme_id':'work','reply_comment_id':parent,'text':'identical text'}))
    route=SimpleNamespace(request=request,continue_=AsyncMock(),abort=AsyncMock())
    run(probe.route(route))
    assert route.continue_.await_count == int(parent=='target')
    assert route.abort.await_count == int(parent!='target')
    if parent!='target':
        assert run(probe.outcome()).state == WriteState.NOT_SUBMITTED


@pytest.mark.parametrize('cid',['','abc"],[data-comment-id="other','x\nother'])
def test_unsafe_or_missing_dom_comment_id_is_rejected(cid):
    with pytest.raises(ValueError): exact_comment_selector(cid)


def test_child_reply_matches_exact_child_instead_of_root():
    payload=comment_payload(parent='root')
    payload['comment']['reply_to_reply_id']='child'
    assert comment_outcome('douyin','api','work','child',payload).ok
    assert not comment_outcome('douyin','api','work','other-child',payload).ok


@pytest.mark.parametrize('suffix', ['', '/', '?aid=6383', '/?aid=6383'])
def test_native_comment_publish_endpoint_with_or_without_trailing_slash(suffix):
    probe = CommentWriteProbe('douyin', 'work', 'target', 'text')
    assert probe.pattern.fullmatch('https://www.douyin.com/aweme/v1/web/comment/publish' + suffix)
    assert not probe.pattern.search('https://www.douyin.com/aweme/v1/web/comment/publish-other')


def test_native_child_reply_request_binds_direct_child_not_root():
    probe = CommentWriteProbe('douyin', 'work', 'child', 'text')
    req = SimpleNamespace(post_data='aweme_id=work&reply_id=root&reply_to_reply_id=child&text=text')
    assert probe.matches(req)
    assert not CommentWriteProbe('douyin', 'work', 'root', 'text').matches(req)


@pytest.fixture
def database(tmp_path):
    previous=db._engine
    engine=db.init_db(str(tmp_path/'pr3.db'))
    yield engine
    engine.dispose();db._engine=previous


def environment(database, *, operation='comments.reply_exact'):
    cfg=Config();cfg.engine.douyin_write_mode='api';cfg.engine.comment_daily_cap_per_account=0
    with Session(database) as s:
        account=DouyinAccount(platform='douyin',uid='100',identity_mode='legacy')
        s.add(account);s.commit();s.refresh(account)
        task=CommentTask(platform='douyin',account_id=account.id,aweme_id='work',
                         target_comment_id='target',content='text',status='pending')
        s.add(task);s.commit();s.refresh(task)
        aid,tid=account.id,task.id
        s.expunge(account)
    row={'conv_id':'conv','conv_short_id':'short','ticket':'secret','peer_uid':'42','peer_sec_uid':'sec'}
    client=SimpleNamespace(last_error='',conversation_snapshot_complete=True,
        fetch_profile=AsyncMock(return_value={'uid':'42','sec_uid':'sec'}),
        fetch_dm_conversations=AsyncMock(return_value=[]),
        create_dm_conversation=AsyncMock(return_value=(row,'')),
        send_dm=AsyncMock(return_value=(True,'')),
        post_comment=AsyncMock(return_value=(True,'new','')),
        last_comment_response=comment_payload())
    grant=CapabilityVerification('douyin',aid,operation,'api','fixture only',
                                datetime.now(timezone.utc)+timedelta(hours=1))
    adapter=DouyinInteractionAdapter(account,cfg,client=client,verifications=[grant])
    request=InteractionRequest('douyin',aid,operation,'api',comment=CommentRef('douyin','work','target'),
                               user=UserRef('douyin',uid='42',sec_uid='sec'),text='text')
    browser=SimpleNamespace(lock_for=lambda _: asyncio.Lock())
    engine=MonitorEngine(cfg,browser)
    return engine,adapter,request,tid,row


@pytest.mark.parametrize('state',[WriteState.CONFIRMED,WriteState.UNCERTAIN,WriteState.SUBMITTED])
def test_task_replay_and_channel_change_never_send_twice(database, monkeypatch, state):
    engine,adapter,request,tid,_=environment(database)
    if state==WriteState.UNCERTAIN:
        adapter.client.post_comment.side_effect=TimeoutError('lost')
    elif state==WriteState.SUBMITTED:
        adapter.client.last_comment_response={'status_code':0}
    async def scenario():
        first=await execute_interaction_task(engine,tid,request,adapter)
        with db.get_session() as s:
            task=s.get(CommentTask,tid);task.status='pending';s.add(task);s.commit()
        second=await execute_interaction_task(engine,tid,replace(request,transport='browser'),adapter)
        return first,second
    first,second=run(scenario())
    assert first.state==state and second==first
    assert adapter.client.post_comment.await_count==1
    with Session(database) as s:
        receipt=s.exec(select(TaskSubmission).where(TaskSubmission.scope=='platform-write')).one()
        assert saved_write_outcome(receipt)==first
        assert 'secret' not in receipt.response_json


def test_process_restart_claim_is_durable_even_if_task_reset(database):
    engine,adapter,r,tid,_=environment(database)
    with Session(database) as s:
        task=s.get(CommentTask,tid)
        payload=asdict(r)
        for key in ('ticket','xsec_token','transport'): payload.pop(key,None)
        assert claim_platform_write(s,task,r.operation,r.transport,payload=payload)[0]
    engine.recover_interrupted_tasks()
    with Session(database) as s:
        task=s.get(CommentTask,tid);assert task.status=='uncertain'
        task.status='pending';s.add(task);s.commit()
    result=run(execute_interaction_task(engine,tid,r,adapter))
    assert result.state==WriteState.UNCERTAIN
    adapter.client.post_comment.assert_not_awaited()


def test_two_workers_use_existing_submission_unique_arbitration(database):
    engine,adapter,r,tid,_=environment(database)
    with Session(database) as a, Session(database) as b:
        first=a.get(CommentTask,tid);stale=b.get(CommentTask,tid)
        assert claim_platform_write(a,first,r.operation,r.transport)[0]
        assert not claim_platform_write(b,stale,r.operation,'browser')[0]
    adapter.client.post_comment.assert_not_awaited()


@pytest.mark.parametrize('status',['draft','canceled','done','uncertain','doing'])
def test_non_pending_task_never_executes(database,status):
    engine,adapter,r,tid,_=environment(database)
    with Session(database) as s:
        task=s.get(CommentTask,tid);task.status=status;s.add(task);s.commit()
    assert run(execute_interaction_task(engine,tid,r,adapter)).state==WriteState.NOT_SUBMITTED
    adapter.client.post_comment.assert_not_awaited()


def test_cancel_during_preparation_blocks_submit(database):
    engine,adapter,r,tid,_=environment(database)
    original=adapter.execute
    async def cancel_then_execute(request, **kwargs):
        with db.get_session() as s:
            task=s.get(CommentTask,tid);task.status='canceled';s.add(task);s.commit()
        return await original(request,**kwargs)
    adapter.execute=cancel_then_execute
    assert run(execute_interaction_task(engine,tid,r,adapter)).state==WriteState.NOT_SUBMITTED
    adapter.client.post_comment.assert_not_awaited()
    with Session(database) as s: assert s.get(CommentTask,tid).status=='canceled'


def test_risk_and_account_switch_block_before_write(database,monkeypatch):
    engine,adapter,r,tid,_=environment(database)
    monkeypatch.setattr(engine,'_comment_gate_error',lambda _: 'risk_blocked')
    assert run(execute_interaction_task(engine,tid,r,adapter)).reason=='risk_blocked'
    adapter.client.post_comment.assert_not_awaited()
    monkeypatch.setattr(engine,'_comment_gate_error',lambda _: '')
    adapter.account.platform='xhs'
    assert run(execute_interaction_task(engine,tid,r,adapter)).state==WriteState.NOT_SUBMITTED
    adapter.client.post_comment.assert_not_awaited()


@pytest.mark.parametrize('state',['existing','not_found','unknown','conflict'])
def test_conversation_stages_never_implicitly_send(database,state):
    _,adapter,r,_,row=environment(database,operation='dm.ensure_conversation')
    if state=='existing': adapter.client.fetch_dm_conversations.return_value=[row]
    if state=='unknown': adapter.client.conversation_snapshot_complete=False
    if state=='conflict': adapter.client.fetch_dm_conversations.return_value=[{**row,'peer_sec_uid':'different'}]
    result=run(adapter.execute(r))
    assert result.ok==(state in {'existing','not_found'})
    assert adapter.client.create_dm_conversation.await_count==int(state=='not_found')
    adapter.client.send_dm.assert_not_awaited()
    if result.ok:
        assert dict(result.related_ids)['conversation_id']=='conv'
        assert result.submission_state == ('not_submitted' if state=='existing' else 'submitted')


def test_unknown_creation_queries_once_without_repeating_or_sending(database):
    _,adapter,r,_,row=environment(database,operation='dm.ensure_conversation')
    adapter.client.fetch_dm_conversations.side_effect=[[],[row]]
    adapter.client.create_dm_conversation.return_value=(None,'write_uncertain:timeout')
    assert run(adapter.execute(r)).ok
    assert adapter.client.create_dm_conversation.await_count==1
    assert adapter.client.fetch_dm_conversations.await_count==2
    adapter.client.send_dm.assert_not_awaited()


def test_uid_sec_uid_conflict_and_permission_denial(database):
    _,adapter,r,_,_=environment(database,operation='dm.ensure_conversation')
    adapter.client.fetch_profile.return_value={'uid':'999'}
    assert run(adapter.execute(r)).reason=='user_identity_conflict'
    adapter.client.create_dm_conversation.assert_not_awaited()
    adapter.client.fetch_profile.return_value={'uid':'42'}
    adapter.client.create_dm_conversation.return_value=(None,'api_rejected:recipient_denies_contact')
    assert run(adapter.execute(r)).state==WriteState.REJECTED
    adapter.client.send_dm.assert_not_awaited()


def test_existing_dm_ack_is_submitted_not_delivered(database):
    _,adapter,r,_,row=environment(database,operation='dm.send_existing')
    adapter.client.fetch_dm_conversations.return_value=[row]
    r=replace(r,conversation_id='conv',conversation_short_id='short',ticket='secret')
    result=run(adapter.execute(r))
    assert result.state==WriteState.SUBMITTED and not result.ok
    assert dict(result.related_ids)['conversation_id']=='conv'
    assert not result.allows_fallback


@pytest.mark.parametrize('status',[500,503])
def test_browser_5xx_after_dispatch_is_uncertain(status):
    probe=CommentWriteProbe('douyin','work','target','text')
    probe.responses=[SimpleNamespace(status=status)]
    assert run(probe.outcome()).state==WriteState.UNCERTAIN


def test_all_new_capabilities_still_disabled_without_verification():
    for platform in ['douyin','xhs','kuaishou','shipinhao','bilibili']:
        for op in ['comments.reply_exact','dm.send_first']:
            for transport in ['api','browser']:
                assert not capability(platform,op,transport).enabled


class BrowserLocator:
    def __init__(self,page,kind): self.page,self.kind=page,kind
    def nth(self,index):
        assert self.kind in {'target', 'reply'} and index == 0
        return self
    async def evaluate(self,script,args,*,isolated_context=True):
        from app.browser.douyin_comment_submit import CHECK as SUBMIT_CHECK
        if script == SUBMIT_CHECK:
            assert self.kind == 'editor' and args.kind == 'send'
            return True
        from app.browser.douyin_comment_target import CHECK, REPLY_CHECK
        if script == REPLY_CHECK:
            assert self.kind == 'reply' and isolated_context is False
            return True
        assert script == CHECK and args == {'work_id': 'work', 'comment_id': 'target'}
        assert isolated_context is False
        return self.kind == 'target' and self.page.target_count == 1
    async def evaluate_handle(self,script):
        from app.browser.douyin_comment_submit import FIND
        assert script == FIND and self.kind == 'editor'
        button = BrowserLocator(self.page, 'send')
        return SimpleNamespace(evaluate=AsyncMock(return_value={'scope_depth': 1,
            'visible_candidates': 1, 'enabled': True, 'label': '发送', 'reason': ''}),
            get_property=AsyncMock(return_value=button), dispose=AsyncMock())
    def as_element(self): return self
    async def dispose(self): pass
    async def count(self): return self.page.target_count if self.kind=='target' else 0 if self.kind=='panel' else 1
    async def is_visible(self): return True
    async def is_enabled(self): return True
    def get_by_text(self,text,exact):
        assert text=='回复' and exact
        return BrowserLocator(self.page,'reply')
    async def fill(self,content,**kwargs): self.page.content=content
    async def click(self,**kwargs):
        if self.kind!='send': return
        self.page.clicks+=1
        request=SimpleNamespace(method='POST',post_data=json.dumps({
            'aweme_id':'work','reply_comment_id':self.page.outgoing_target,'text':self.page.content}))
        route=SimpleNamespace(request=request,continue_=AsyncMock(),abort=AsyncMock())
        await self.page.route_handler(route)
        if self.page.disconnect: raise ConnectionError('closed')
        if self.page.respond and route.continue_.await_count:
            self.page.listener(SimpleNamespace(url='https://www.douyin.com/aweme/v1/web/comment/publish/',
                request=request,status=200,json=AsyncMock(return_value=comment_payload())))


class BrowserPage:
    def __init__(self,target_count=1,outgoing_target='target',disconnect=False,respond=True):
        self.target_count,self.outgoing_target,self.disconnect,self.respond=target_count,outgoing_target,disconnect,respond
        self.clicks=0;self.url='https://www.douyin.com/video/work';self.content=''
    def locator(self,selector):
        from app.browser.fetcher import _COMMENT_INPUT
        if selector == '[data-e2e="comment-icon"]': return BrowserLocator(self,'panel')
        if 'data-comment-id' in selector: return BrowserLocator(self,'target')
        return BrowserLocator(self,'editor' if selector in _COMMENT_INPUT else 'send')
    async def goto(self,*args,**kwargs): pass
    async def wait_for_timeout(self,*args): pass
    async def evaluate(self,script,*args,isolated_context=True):
        from app.browser.douyin_comment_target import SCAN
        if script == SCAN:
            assert isolated_context is False
            return dict(rows=self.target_count, identified=self.target_count, conflicts=0,
                truncated=False, matches=[{'index': i, 'mode': 'attribute'} for i in range(self.target_count)])
    async def route(self,pattern,handler): self.route_handler=handler
    async def unroute(self,*args): pass
    def on(self,event,listener): self.listener=listener
    def remove_listener(self,*args): pass
    async def close(self): pass


@pytest.mark.parametrize('options,clicks,ok,uncertain', [
    ({},1,True,False),({'target_count':0},0,False,False),
    ({'target_count':2},0,False,False),({'outgoing_target':'other'},1,False,False),
    ({'disconnect':True},1,False,True),({'respond':False},1,False,True)])
def test_douyin_browser_exact_id_single_submit(options,clicks,ok,uncertain):
    from app.browser.fetcher import post_comment_browser
    page=BrowserPage(**options);manager=SimpleNamespace(new_page=AsyncMock(return_value=page))
    outcomes=[]
    result=run(post_comment_browser(manager,object(),'work','same text',headed=False,
        target_comment_id='target',require_reply=True,on_outcome=outcomes.append))
    assert result[0]==ok and result[1].startswith('write_uncertain:')==uncertain
    assert page.clicks==clicks
    if ok: assert outcomes[-1].result_id=='new'


@pytest.mark.parametrize('changed', [False, True])
def test_douyin_submit_control_failure_preserves_evidence_without_click(monkeypatch, changed):
    from app.browser.fetcher import post_comment_browser
    from app.browser.douyin_comment_submit import DouyinCommentSubmit
    if changed:
        monkeypatch.setattr(DouyinCommentSubmit, 'validate', AsyncMock(return_value=False))
    else:
        async def ambiguous(self, editor, **kwargs):
            self.started = True
            self.info.update(reason='comment_submit_ambiguous', visible_candidates=2)
            return None
        monkeypatch.setattr(DouyinCommentSubmit, 'find', ambiguous)
    page = BrowserPage()
    outcomes = []
    on_submit = AsyncMock()
    result = run(post_comment_browser(SimpleNamespace(new_page=AsyncMock(return_value=page)),
        object(), 'work', 'same text', headed=False, target_comment_id='target',
        require_reply=True, on_submit=on_submit, on_outcome=outcomes.append))
    assert result == (False, 'comment_submit_changed' if changed else 'comment_submit_ambiguous')
    assert page.clicks == 0
    on_submit.assert_not_awaited()
    assert outcomes[-1].state == WriteState.NOT_SUBMITTED
    assert any(e.startswith('comment_submit_check:') for e in outcomes[-1].evidence)
    assert any(e.startswith('comment_target_check:') for e in outcomes[-1].evidence)


def test_legacy_task_requires_account_verification(database):
    engine,adapter,r,tid,_=environment(database)
    result=run(engine.execute_comment_task(tid))
    assert not result['ok'] and 'unverified' in result['error']
    adapter.client.post_comment.assert_not_awaited()


def test_cancelled_executor_leaves_durable_unknown_receipt(database):
    engine,adapter,r,tid,_=environment(database)
    adapter.client.post_comment.side_effect=asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError): run(execute_interaction_task(engine,tid,r,adapter))
    engine.recover_interrupted_tasks()
    result=run(execute_interaction_task(engine,tid,r,adapter))
    assert result.state==WriteState.UNCERTAIN
    assert adapter.client.post_comment.await_count==1


def test_platform_message_id_is_saved_with_conversation(database):
    _,adapter,r,_,row=environment(database,operation='dm.send_existing')
    adapter.client.fetch_dm_conversations.return_value=[row]
    adapter.client.last_dm_response={'ok':True,'cmd':100,'message_id':'server-id','conversation_id':'conv'}
    r=replace(r,conversation_id='conv',conversation_short_id='short',ticket='secret')
    result=run(adapter.execute(r))
    assert result.ok and result.result_id=='server-id'
    assert dict(result.related_ids)['conversation_id']=='conv'


def test_concurrent_claims_allow_one_executor(database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    _,_,r,tid,_=environment(database)
    ready=Barrier(2)
    def claim():
        with Session(database) as s:
            task=s.get(CommentTask,tid)
            ready.wait(timeout=5)
            return claim_platform_write(s,task,r.operation,'api')[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:claim(),range(2)))
    assert sum(results)==1
    with Session(database) as s: assert len(s.exec(select(TaskSubmission)).all())==1


def test_xhs_dm_target_redirect_is_pre_submit_failure():
    from app.browser.xhs_dm import send_xhs_dm_page
    page=SimpleNamespace(url='https://www.xiaohongshu.com/chat/other')
    ok,error=run(send_xhs_dm_page(SimpleNamespace(),page,'text',target_uid='expected'))
    assert not ok and error=='target_identity_mismatch'


def test_browser_sdk_retry_cannot_repeat_same_post():
    probe=CommentWriteProbe('douyin','work','target','text')
    request=SimpleNamespace(method='POST',post_data='aweme_id=work&reply_comment_id=target&text=text')
    route=SimpleNamespace(request=request,continue_=AsyncMock(),abort=AsyncMock())
    async def scenario():
        await probe.route(route)
        await probe.route(route)
    run(scenario())
    assert route.continue_.await_count==1 and route.abort.await_count==1


def test_single_api_ack_with_named_server_id_retains_evidence():
    from app.platforms.douyin.client import DouyinClient
    client=DouyinClient('fixture','fixture-agent')
    client._session=SimpleNamespace(post=AsyncMock(return_value=SimpleNamespace(
        status_code=200,content=b'{"cmd":100,"status_code":0,"server_message_id":"msg","conversation_id":"conv"}')))
    assert run(client.send_dm('conv','42','ticket','text'))==(True,'')
    assert client.last_dm_response['message_id']=='msg'
    assert client.last_dm_client_message_id
    assert client._session.post.await_count==1


def test_changed_content_cannot_replay_an_old_confirmation(database):
    engine,adapter,r,tid,_=environment(database)
    assert run(execute_interaction_task(engine,tid,r,adapter)).ok
    with Session(database) as s:
        task=s.get(CommentTask,tid);task.status='pending';task.content='new text';s.add(task);s.commit()
    result=run(execute_interaction_task(engine,tid,replace(r,text='new text'),adapter))
    assert result.state==WriteState.NOT_SUBMITTED and result.reason=='task_payload_conflict'
    assert adapter.client.post_comment.await_count==1


def test_new_execution_honors_existing_task_deferral(database):
    engine,adapter,r,tid,_=environment(database)
    with Session(database) as s:
        task=s.get(CommentTask,tid)
        task.next_allowed_at=datetime.utcnow()+timedelta(minutes=5)
        task.blocked_reason='existing risk hold'
        s.add(task);s.commit()
    result=run(execute_interaction_task(engine,tid,r,adapter))
    assert result.state==WriteState.NOT_SUBMITTED and result.reason=='existing risk hold'
    adapter.client.post_comment.assert_not_awaited()
    with Session(database) as s:
        assert not s.exec(select(TaskSubmission)).all()
        assert s.get(CommentTask,tid).status=='pending'
