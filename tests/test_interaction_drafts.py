"""PR4: temporary databases, local ASGI, fake AI; never platform writes."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

pytestmark = pytest.mark.usefixtures("signed_mall_license")
from fastapi import HTTPException, Request
from sqlalchemy import inspect, text
from sqlmodel import Session, select, create_engine

from app import db, interaction_service as service
from app.engine import compose
from app.engine.monitor import MonitorEngine
from app.config import Config
from app.models import (AccountActionTask, AccountRiskState, AccountWork, CommentRecord,
    CommentTask, CommentWatch, DouyinAccount, InteractionBatch, InteractionIntent,
    KeywordCollectionComment, KeywordCollectionContent, KeywordCollectionJob, TaskSubmission)
from app.platforms.interaction import CapabilityVerification
from app.submissions import claim_platform_write, finish_platform_write
from app.platforms.interaction import WriteOutcome, WriteState


def request(key='pr4-request-key-0001'):
    return Request({'type': 'http', 'headers': [(b'idempotency-key', key.encode())]})


def store(row):
    with db.get_session() as s:
        s.add(row); s.commit(); s.refresh(row)
        return getattr(row, 'id', None)


@pytest.fixture
def project(tmp_path, monkeypatch):
    import app.main as main
    previous = db._engine
    path = str(tmp_path / 'drafts.db')
    database = db.init_db(path)
    cfg = Config()
    cfg.engine.douyin_write_mode = "api"
    cfg.engine.xhs_comment_write_mode = "api"
    cfg.engine.active_hours_start = 0
    cfg.engine.active_hours_end = 24
    browser = SimpleNamespace(lock_for=lambda _: asyncio.Lock())
    engine = MonitorEngine(cfg, browser)
    monkeypatch.setattr(main, 'engine', engine)
    monkeypatch.setattr(main, 'cfg', cfg)
    # Any accidental dispatch is a failure even when every platform is mocked.
    engine.execute_comment_task = AsyncMock(side_effect=AssertionError('draft dispatched'))
    engine.execute_action_task = AsyncMock(side_effect=AssertionError('draft dispatched'))
    monkeypatch.setattr(compose, 'generate_interaction', AsyncMock(side_effect=AssertionError('AI was not explicitly mocked')))
    yield SimpleNamespace(engine=engine, path=path, database=database)
    database.dispose(); db._engine = previous


def sources(platform='douyin', uid='42', count=1, kind='watch', comment_id='comment'):
    collector = store(DouyinAccount(platform=platform, uid='100', sec_uid='sender100'))
    sending = store(DouyinAccount(platform=platform, uid='200', sec_uid='sender200'))
    if kind == 'own_work':
        sid = store(AccountWork(account_id=collector, platform=platform, item_id='same-work', desc='known work'))
    elif kind == 'watch':
        sid = store(CommentWatch(account_id=collector, platform=platform, aweme_id='same-work', title='public work'))
    else:
        job = store(KeywordCollectionJob(account_id=collector, platform=platform))
        sid = store(KeywordCollectionContent(job_id=job, platform=platform, aweme_id='same-work', desc='known work'))
    targets = []
    for n in range(count):
        kwargs = dict(platform=platform, aweme_id='same-work', comment_id=comment_id + str(n) if comment_id else '',
            user_uid=uid or None, user_sec_uid='sec'+uid if uid and platform == 'douyin' else '',
            user_display_id='display42', user_nickname='same nickname', text='original comment',
            collection_account_id=collector, identity_source='fixture', identity_status='observed',
            reply_to='parent' if n else '', root_comment_id='root' if n else None)
        row = (KeywordCollectionComment(**kwargs, job_id=job, content_id=sid) if kind == 'keyword'
               else CommentRecord(**kwargs, watch_id=sid if kind == 'watch' else 0))
        targets.append({'source_type': kind, 'source_record_id': sid, 'record_id': store(row)})
    return {'account_id': sending, 'platform': platform, 'operation': 'comments.reply_exact',
            'targets': targets, 'content': 'manual text'}


def create(body, key='pr4-request-key-0001'):
    return service.create_batch(body, request(key))


def details(iid, engine=None):
    with db.get_session() as s:
        return service.detail(s, s.get(InteractionIntent, iid), engine)


def verified(project, body):
    project.engine.interaction_verifications = [CapabilityVerification(body['platform'],body['account_id'],
        body['operation'],'api' if body['operation']=='comments.reply_exact' else 'browser',
        'offline fixture only', datetime.now(timezone.utc)+timedelta(hours=1))]


def approve(iids, project, version=1, key='review-key-0000001', decision='approved'):
    return service.review({'items':[{'id': iid,'version':version} for iid in iids],
        'decision':decision,'note':'reviewed'}, request(key), project.engine)


@pytest.mark.parametrize('platform', ['douyin','xhs'])
@pytest.mark.parametrize('kind', ['own_work','watch','keyword'])
def test_sources_server_identity_sender_and_reply_relations(project, platform, kind):
    body = sources(platform=platform, kind=kind, count=2)
    result = create(body)
    assert result['created'] == 2
    rows = [details(i) for i in result['intent_ids']]
    assert rows[0]['source']['collection_account_id'] != body['account_id']
    assert rows[0]['source']['author_user_ref']['uid'] == '42'
    assert rows[1]['source']['comment_ref']['parent_comment_id'] == 'parent'
    assert rows[1]['source']['comment_ref']['root_comment_id'] == 'root'
    assert all(r['task_status'] == 'draft' and not r['dispatch_enabled'] for r in rows)
    assert rows[0]['source']['author_user_ref']['display_id'] == 'display42'


def test_same_user_many_comments_reply_and_dm_deduplicate_separately(project):
    body = sources(count=3)
    assert create(body)['created'] == 3
    body['operation'] = 'dm.send_first'
    dm = create(body, 'pr4-request-key-0002')
    assert dm['created'] == 1 and dm['deduplicated'] == 2 and len(dm['intent_ids']) == 1
    again = create(body, 'pr4-request-key-0003')
    assert again['created'] == 0 and again['intent_ids'] == dm['intent_ids']
    assert 'recipient_requires_resolution' in details(dm['intent_ids'][0])['reasons']


def test_same_nickname_different_users_and_platform_namespaces(project):
    one, two, three = sources(uid='42'), sources(uid='43'), sources(platform='xhs',uid='42')
    # Same sender for the first two, same work/comment strings on different sources.
    two['account_id'] = one['account_id']
    for body in (one,two,three): body['operation'] = 'dm.send_first'
    ids = [create(b,f'namespace-key-000{i}')['intent_ids'][0] for i,b in enumerate((one,two,three))]
    assert len(set(ids)) == 3
    assert details(ids[0])['source']['author_user_ref']['platform'] != details(ids[2])['source']['author_user_ref']['platform']


@pytest.mark.parametrize('operation',['comments.reply_exact','dm.send_first'])
def test_missing_identity_keeps_editable_draft_not_executable(project,operation):
    body=sources(uid='',comment_id='' if operation=='comments.reply_exact' else 'c')
    body['operation']=operation
    iid=create(body)['intent_ids'][0]
    result=service.edit_draft(iid,{'version':1,'content':'edited'},request('edit-key-000000001'))
    assert result['content']=='edited' and not result['eligible']
    assert result['source']['author_user_ref']['uid']==''
    assert result['source']['author_user_ref']['display_id']=='display42'
    with pytest.raises(HTTPException): approve([iid],project,version=2)


@pytest.mark.parametrize('mutation',['sender','source_platform','record','collector'])
def test_scope_revalidation_rolls_back_entire_batch(project,mutation):
    body=sources(count=2)
    if mutation=='sender': body['platform']='xhs'
    elif mutation=='source_platform':
        other=sources(platform='xhs'); body['targets'][1]=other['targets'][0]
    elif mutation=='record': body['targets'][1]['record_id']=9999
    else:
        with db.get_session() as s:
            row=s.get(CommentRecord,body['targets'][1]['record_id'])
            row.collection_account_id=store(DouyinAccount(platform='xhs'));s.add(row);s.commit()
    with pytest.raises(HTTPException): create(body)
    with db.get_session() as s:
        for model in (InteractionBatch,InteractionIntent,CommentTask,TaskSubmission):
            assert not s.exec(select(model)).all()


def test_same_work_id_on_other_platform_cannot_be_selected(project):
    body=sources(kind='own_work'); other=sources(platform='xhs',kind='own_work')
    body['targets'][0]['record_id']=other['targets'][0]['record_id']
    with pytest.raises(HTTPException): create(body)


@pytest.mark.parametrize('same_key',[True,False])
def test_concurrent_batches_atomic_uniqueness(project,same_key):
    body=sources(count=3); barrier=threading.Barrier(4)
    def submit(n):
        barrier.wait()
        return create(body,'concurrent-key-000'+str(0 if same_key else n))
    with ThreadPoolExecutor(max_workers=4) as pool: results=list(pool.map(submit,range(4)))
    assert len({tuple(r['intent_ids']) for r in results})==1
    with db.get_session() as s:
        assert len(s.exec(select(CommentTask)).all())==3
        assert len(s.exec(select(InteractionIntent)).all())==3
        assert len(s.exec(select(InteractionBatch)).all())==(1 if same_key else 4)


def test_idempotency_payload_conflict_and_replay(project):
    body=sources(); first=create(body); second=create(body)
    assert second['replayed'] and first['id']==second['id']
    with pytest.raises(HTTPException) as exc: create({**body,'content':'different'})
    assert exc.value.status_code==409


@pytest.mark.parametrize('status',['draft','pending','doing','done','uncertain','failed','canceled'])
@pytest.mark.parametrize('operation',['comments.reply_exact','dm.send_first'])
def test_historical_task_preserved_and_never_duplicated(project,status,operation):
    body=sources(); body['operation']=operation
    common=dict(account_id=body['account_id'],platform=body['platform'],status=status,content='historical')
    task=(CommentTask(**common,aweme_id='same-work',target_comment_id='comment0') if operation=='comments.reply_exact'
          else AccountActionTask(**common,action='send_dm',target_uid='42',target_sec_uid='sec42'))
    tid=store(task)
    result=create(body); assert result['created']==0
    row=details(result['intent_ids'][0])
    assert row['task_id']==tid and row['content']=='historical' and row['task_status']==status
    with pytest.raises(HTTPException): service.edit_draft(row['id'],{'version':1,'content':'overwrite'},request())


def test_manual_without_ai_approval_edit_invalidates_and_stale_rejected(project):
    body=sources(); iid=create(body)['intent_ids'][0]; verified(project,body)
    approve([iid],project)
    row=details(iid,project.engine)
    assert row['review']=='approved' and row['approved_version']==1 and row['task_status']=='draft'
    edit=service.edit_draft(iid,{'version':1,'content':'new'},request('edit-key-000000001'),project.engine)
    assert edit['version']==2 and edit['review']=='draft' and edit['approved_version'] is None
    with pytest.raises(HTTPException): approve([iid],project,key='review-key-0000002')
    approve([iid],project,version=2,key='review-key-0000003',decision='rejected')
    assert details(iid)['review']=='rejected'


def test_batch_review_is_atomic_on_stale_version(project):
    body=sources(count=2); ids=create(body)['intent_ids']; verified(project,body)
    service.edit_draft(ids[1],{'version':1,'content':'new'},request('edit-key-000000001'))
    with pytest.raises(HTTPException): approve(ids,project)
    assert details(ids[0])['review']=='draft'
    with db.get_session() as s:
        assert len(s.exec(select(TaskSubmission).where(TaskSubmission.scope=='interaction-review')).all())==0


@pytest.mark.parametrize('platform,operation',[('douyin','comments.reply_exact'),('xhs','dm.send_first'),
    ('kuaishou','comments.reply_exact'),('shipinhao','comments.reply_exact'),('bilibili','comments.reply_exact')])
def test_unverified_restricted_unsupported_capabilities_cannot_approve(project,platform,operation):
    body=sources(platform=platform);body['operation']=operation
    if platform == 'bilibili':
        # Unregistered platforms now fail the mall policy before draft creation.
        from app.mall.security import MallError
        with pytest.raises(MallError):
            create(body)
        return
    iid=create(body)['intent_ids'][0]
    with pytest.raises(HTTPException):approve([iid],project)
    assert details(iid)['task_status']=='draft'


@pytest.mark.parametrize('change',['content','sender','target','account_identity','canceled'])
def test_external_binding_changes_invalidate_review(project,change):
    body=sources();iid=create(body)['intent_ids'][0];verified(project,body);approve([iid],project)
    with db.get_session() as s:
        intent=s.get(InteractionIntent,iid); task=s.get(CommentTask,intent.task_id)
        if change=='content':task.content='external'
        elif change=='sender':task.account_id=store(DouyinAccount())
        elif change=='target':task.target_comment_id='other'
        elif change=='canceled':task.status='canceled'
        else:
            account=s.get(DouyinAccount,body['account_id']);account.uid='switched';s.add(account)
        s.add(task);s.commit()
    assert details(iid)['review']!='approved'


def test_risk_check_is_read_only_inside_review_transaction(project):
    body=sources();iid=create(body)['intent_ids'][0];verified(project,body)
    approve([iid],project)
    with db.get_session() as s: assert s.get(AccountRiskState,body['account_id']) is None
    store(AccountRiskState(account_id=body['account_id'],manual_review_required=True))
    with pytest.raises(HTTPException):approve([iid],project,key='review-key-0000002')


def test_ai_partial_failure_replay_regenerate_and_no_approval(project,monkeypatch):
    body=sources(count=3);ids=create(body)['intent_ids']
    monkeypatch.setattr(compose,'interaction_ai_settings',lambda:{'model':'fake-model'})
    fake=AsyncMock(side_effect=['ai one',RuntimeError('secret provider URL'), 'ai three'])
    monkeypatch.setattr(compose,'generate_interaction',fake)
    selection={'items':[{'id':i,'version':1} for i in ids],'instructions':'be brief'}
    result=asyncio.run(service.generate(selection,request('generate-key-00001')))
    assert [bool(x['error']) for x in result['items']]==[False,True,False]
    assert 'secret' not in json.dumps(result)
    assert asyncio.run(service.generate(selection,request('generate-key-00001')))['replayed']
    assert fake.await_count==3
    assert details(ids[0])['content_origin']=='ai' and details(ids[0])['review']=='draft'
    assert details(ids[1])['content']=='manual text'
    fake.side_effect=None;fake.return_value='regenerated'
    asyncio.run(service.generate({'items':[{'id':ids[1],'version':2}],'instructions':''},request('generate-key-00002')))
    assert details(ids[1])['content']=='regenerated'


def test_ai_missing_configuration_keeps_manual_workflow(project,monkeypatch):
    body=sources();iid=create(body)['intent_ids'][0]
    result=asyncio.run(service.generate({'items':[{'id':iid,'version':1}],'instructions':''},request()))
    assert result['items'][0]['error'].startswith('ai_generation_failed:')
    assert details(iid)['content']=='manual text'
    service.edit_draft(iid,{'version':2,'content':'manual recovery'},request('edit-key-000000001'))
    assert details(iid)['content']=='manual recovery'


def test_ai_does_not_overwrite_manual_edit_and_retry_does_not_generate_twice(project,monkeypatch):
    body=sources();iid=create(body)['intent_ids'][0]
    monkeypatch.setattr(compose,'interaction_ai_settings',lambda:{'model':'fake'})
    async def scenario():
        entered,release=asyncio.Event(),asyncio.Event()
        async def ai(*args,**kwargs):entered.set();await release.wait();return 'late AI'
        fake=AsyncMock(side_effect=ai);monkeypatch.setattr(compose,'generate_interaction',fake)
        payload={'items':[{'id':iid,'version':1}],'instructions':''}
        running=asyncio.create_task(service.generate(payload,request()))
        await entered.wait()
        replay=await service.generate(payload,request())
        assert replay['status']=='generating' and replay['replayed']
        service.edit_draft(iid,{'version':2,'content':'human wins'},request('edit-key-000000001'))
        release.set();result=await running
        assert result['items'][0]['error']=='stale_draft_version' and fake.await_count==1
    asyncio.run(scenario());assert details(iid)['content']=='human wins'


def test_ai_interrupt_receipt_persists_and_can_explicitly_regenerate(project,monkeypatch):
    body=sources();iid=create(body)['intent_ids'][0]
    monkeypatch.setattr(compose,'interaction_ai_settings',lambda:{'model':'fake'})
    fake=AsyncMock(side_effect=asyncio.CancelledError);monkeypatch.setattr(compose,'generate_interaction',fake)
    payload={'items':[{'id':iid,'version':1}],'instructions':''}
    with pytest.raises(asyncio.CancelledError):asyncio.run(service.generate(payload,request()))
    assert asyncio.run(service.generate(payload,request()))['status']=='generating'
    assert fake.await_count==1
    assert details(iid)['generation_error']=='generation_in_progress_or_interrupted'


def test_ai_scenes_use_existing_client_and_never_inject_identity(project,monkeypatch):
    # Test real compose code through a fake HTTP provider, not the scene mock.
    bodies=[]
    class HTTP:
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def post(self,url,**kw):
            bodies.append(kw['json'])
            return httpx.Response(200,json={'choices':[{'message':{'content':'safe draft'}}]},request=httpx.Request('POST',url))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:HTTP())
    for scene in ('comments.reply_exact','dm.send_first'):
        result=asyncio.run(compose.generate({'interaction_scene':scene,'source_text':'comment','work_text':'facts'},
            {'base_url':'https://fake.invalid','api_key':'test-secret','model':'fake'}))
        assert result=='safe draft'
    assert '公开回复' in bodies[0]['messages'][0]['content']
    assert '首次主动私信' in bodies[1]['messages'][0]['content']
    assert '不得编造' in bodies[1]['messages'][0]['content']
    assert 'test-secret' not in json.dumps(bodies)


def test_drafts_never_claimed_even_after_legacy_status_change(project):
    body=sources();reply=create(body);body['operation']='dm.send_first';dm=create(body,'pr4-request-key-0002')
    for iid in reply['intent_ids']+dm['intent_ids']:
        with db.get_session() as s:
            intent=s.get(InteractionIntent,iid);task=service.task_for(s,intent)
            task.status='pending';s.add(task);s.commit()
            assert not MonitorEngine._task_due(task,datetime.utcnow())
            assert MonitorEngine._task_deferral(task)['error']=='interaction_draft_hold'
            claimed,outcome=claim_platform_write(s,task,'comments.reply_exact','api')
            assert not claimed and outcome.reason=='interaction_draft_hold'
    asyncio.run(project.engine._process_comment_tasks());asyncio.run(project.engine._process_action_tasks())
    assert project.engine.execute_comment_task.await_count==0 and project.engine.execute_action_task.await_count==0


def test_existing_write_receipt_prevents_edit_or_new_effective_task(project):
    body=sources();iid=create(body)['intent_ids'][0]
    with db.get_session() as s:
        intent=s.get(InteractionIntent,iid);task=service.task_for(s,intent)
        task.interaction_hold=False;task.status='pending';s.add(task);s.commit()
        assert claim_platform_write(s,task,'comments.reply_exact','api')[0]
        finish_platform_write(s,task,WriteOutcome(WriteState.UNCERTAIN,'douyin','comments.reply_exact','api'))
        task.status='draft';task.interaction_hold=True;s.add(task);s.commit()
    assert create(body,'pr4-request-key-0002')['intent_ids']==[iid]
    with pytest.raises(HTTPException):service.edit_draft(iid,{'version':1,'content':'retry'},request())


def test_migration_repeatable_legacy_tasks_unchanged(project):
    path=project.path+'-legacy'
    old=create_engine('sqlite:///'+path)
    with old.begin() as c:
        c.execute(text('CREATE TABLE commenttask (id INTEGER PRIMARY KEY, content VARCHAR, status VARCHAR, created_at DATETIME)'))
        c.execute(text("INSERT INTO commenttask VALUES (1,'keep','pending','2026-01-01'),(2,'keep','uncertain','2026-01-01')"))
        c.execute(text('CREATE TABLE accountactiontask (id INTEGER PRIMARY KEY, account_id INTEGER, content VARCHAR, status VARCHAR, created_at DATETIME)'))
        c.execute(text("INSERT INTO accountactiontask VALUES (1,1,'old DM','draft','2026-01-01')"))
    previous=db._engine
    try:
        engine=db.init_db(path);db._auto_migrate(engine);db._auto_migrate(engine)
        with Session(engine) as s:
            assert [(x.content,x.status,x.interaction_hold) for x in s.exec(select(CommentTask)).all()]==[('keep','pending',False),('keep','uncertain',False)]
            assert not s.get(AccountActionTask,1).interaction_hold
        assert any(x['unique'] for x in inspect(engine).get_indexes('interactionintent'))
        assert len(inspect(engine).get_columns('commenttask'))==len(CommentTask.__table__.columns)
        engine.dispose()
    finally:db._engine=previous;old.dispose()


def test_api_auth_idempotency_validation_and_old_approval_guards(project):
    import app.main as main
    body=sources();headers={'Idempotency-Key':'api-create-key-0001'}
    async def scenario():
        transport=httpx.ASGITransport(app=main.app,client=('127.0.0.1',123))
        async with httpx.AsyncClient(transport=transport,base_url='http://127.0.0.1') as client:
            assert (await client.post('/api/interactions/batches',json=body)).status_code==422
            assert (await client.post('/api/interactions/batches',json={**body,'user_id':'forged'},headers=headers)).status_code==422
            first=await client.post('/api/interactions/batches',json=body,headers=headers);assert first.status_code==200,first.text
            again=await client.post('/api/interactions/batches',json=body,headers=headers);assert again.json()['replayed']
            bid=first.json()['id'];iid=first.json()['intent_ids'][0]
            row=(await client.get(f'/api/interactions/intents/{iid}')).json();tid=row['task_id']
            assert (await client.get(f'/api/interactions/batches/{bid}')).json()['counts']['unique']==1
            assert (await client.get('/api/interactions/batches')).json()['items'][0]['id']==bid
            params={**body['targets'][0], 'account_id':body['account_id'],'platform':'douyin','operation':body['operation']};params.pop('record_id')
            assert (await client.get('/api/interactions/targets',params=params)).json()['items'][0]['comment_ref']['comment_id']=='comment0'
            assert (await client.post(f'/api/comment-tasks/{tid}/approve')).status_code==409
            assert (await client.put(f'/api/comment-tasks/{tid}',json={'content':'bypass'})).status_code==409
            assert (await client.post('/api/comment-tasks/batch-approve',json={'ids':[tid],'platform':'douyin'})).status_code==409
            response=await client.put(f'/api/interactions/intents/{iid}',json={'version':1,'content':'edited'},headers={'Idempotency-Key':'api-edit-key-000001'})
            assert response.status_code==200,response.text
            assert (await client.put(f'/api/interactions/intents/{iid}',json={'version':1,'content':'edited'},headers={'Idempotency-Key':'api-edit-key-000001'})).json()['replayed']
            body['operation']='dm.send_first'
            dm=(await client.post('/api/interactions/batches',json=body,headers={'Idempotency-Key':'api-create-key-0002'})).json()
            task=(await client.get(f"/api/interactions/intents/{dm['intent_ids'][0]}")).json()['task_id']
            assert (await client.post(f'/api/account-actions/{task}/approve')).status_code==409
            assert (await client.put(f'/api/account-actions/{task}',json={'content':'bypass'})).status_code==409
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app,client=('192.0.2.1',123)),base_url='http://127.0.0.1') as remote:
            assert (await remote.get('/api/interactions/batches')).status_code==403
    asyncio.run(scenario())


def test_sec_uid_enrichment_reuses_one_review_version(project):
    body=sources()
    rid=body['targets'][0]['record_id']
    with db.get_session() as s:
        row=s.get(CommentRecord,rid);row.user_uid=None;s.add(row);s.commit()
    body['operation']='dm.send_first';first=create(body)
    with db.get_session() as s:
        row=s.get(CommentRecord,rid);row.user_uid='42';s.add(row);s.commit()
    second=create(body,'pr4-request-key-0002')
    assert first['intent_ids']==second['intent_ids']
    with db.get_session() as s:
        assert len(s.exec(select(InteractionIntent)).all())==1
        assert len(s.exec(select(AccountActionTask)).all())==1
    # Enrichment does not silently retarget or confirm the old snapshot.
    assert details(first['intent_ids'][0])['source']['author_user_ref']['uid']==''


def test_conflicting_known_uids_are_not_merged_by_sec_uid(project):
    body=sources();body['operation']='dm.send_first'
    first=create(body)
    with db.get_session() as s:
        row=s.get(CommentRecord,body['targets'][0]['record_id']);row.user_uid='43';s.add(row);s.commit()
    second=create(body,'pr4-request-key-0002')
    assert first['intent_ids']!=second['intent_ids']
    assert not details(second['intent_ids'][0])['eligible']


def test_expired_pause_is_not_written_by_review(project):
    body=sources();iid=create(body)['intent_ids'][0];verified(project,body)
    with db.get_session() as s:
        account=s.get(DouyinAccount,body['account_id']);account.write_paused_until=datetime.utcnow()-timedelta(days=1)
        account.write_pause_reason='old pause';s.add(account);s.commit()
    approve([iid],project)
    with db.get_session() as s:assert s.get(DouyinAccount,body['account_id']).write_pause_reason=='old pause'


@pytest.mark.parametrize('mode',['manual','hybrid','browser'])
def test_approval_honors_configured_transport_no_implicit_switch(project,mode):
    body=sources();iid=create(body)['intent_ids'][0];verified(project,body)
    project.engine.cfg.engine.douyin_write_mode=mode
    with pytest.raises(HTTPException):approve([iid],project)
    assert details(iid,project.engine)['transport']['effective_mode']=='unavailable'


def test_generation_selection_failure_rolls_back_reservations(project):
    body=sources(count=2);ids=create(body)['intent_ids']
    payload={'items':[{'id':ids[0],'version':1},{'id':ids[1],'version':99}],'instructions':''}
    with pytest.raises(HTTPException):asyncio.run(service.generate(payload,request()))
    assert details(ids[0])['version']==1 and not details(ids[0])['generation_error']
    with db.get_session() as s:assert not s.exec(select(TaskSubmission).where(TaskSubmission.scope=='interaction-generate')).all()


def test_review_retry_returns_receipt_without_reapproving_new_content(project):
    body=sources();iid=create(body)['intent_ids'][0];verified(project,body)
    first=approve([iid],project)
    service.edit_draft(iid,{'version':1,'content':'changed'},request('edit-key-000000001'))
    replay=approve([iid],project)
    assert replay['replayed'] and replay['items']==first['items']
    assert details(iid)['review']=='draft'


def test_deleted_task_is_not_recreated_by_new_batch_or_old_key(project):
    body=sources();first=create(body);iid=first['intent_ids'][0]
    with db.get_session() as s:
        intent=s.get(InteractionIntent,iid);s.delete(service.task_for(s,intent));s.commit()
    second=create(body,'pr4-request-key-0002')
    assert second['created']==0 and second['intent_ids']==[iid]
    with db.get_session() as s:
        assert service.batch_detail(s,second['id'])['items'][0]['error']=='interaction_task_deleted'


def test_target_lookup_beyond_page_500_and_read_failure_preserved(project):
    body=sources();target=body['targets'][0]
    with db.get_session() as s:
        original=s.get(CommentRecord,target['record_id'])
        for n in range(501):
            s.add(CommentRecord(watch_id=original.watch_id,aweme_id=original.aweme_id,comment_id=f'other{n}'))
        row=CommentRecord(watch_id=original.watch_id,aweme_id=original.aweme_id,comment_id='last')
        s.add(row);s.flush();target['record_id']=row.id
        watch=s.get(CommentWatch,target['source_record_id'])
        watch.comment_read_state=json.dumps({'complete':False,'error':'timeout','transport':'api'})
        s.add(watch);s.commit()
    iid=create(body)['intent_ids'][0]
    result=details(iid)
    assert result['source']['comment_ref']['comment_id']=='last'
    assert result['source']['read_state']['status']=='partial'
    assert result['source']['read_state']['error']=='timeout'


def test_hold_never_hides_a_previous_uncertain_receipt(project):
    body=sources();iid=create(body)['intent_ids'][0]
    with db.get_session() as s:
        task=service.task_for(s,s.get(InteractionIntent,iid))
        task.interaction_hold=False;task.status='pending';s.add(task);s.commit()
        assert claim_platform_write(s,task,'comments.reply_exact','api')[0]
        task.interaction_hold=True;s.add(task);s.commit()
        claimed,outcome=claim_platform_write(s,task,'comments.reply_exact','browser')
        assert not claimed and outcome.state==WriteState.UNCERTAIN


def test_readonly_review_does_not_invert_executor_risk_lock(project,monkeypatch):
    body=sources();iid=create(body)['intent_ids'][0];verified(project,body)
    class ExecutionLock:
        def __enter__(self):raise AssertionError('execution lock acquired under draft database transaction')
        def __exit__(self,*args):pass
    monkeypatch.setattr(project.engine.risk,'_decision_lock',ExecutionLock())
    approve([iid],project)
    from app.risk import OperationKind
    with pytest.raises(AssertionError):project.engine.risk.preflight(body['account_id'],OperationKind.COMMENT)


def test_api_review_and_generation_single_and_batch_contract(project,monkeypatch):
    import app.main as main
    body=sources(count=2);ids=create(body)['intent_ids'];verified(project,body)
    monkeypatch.setattr(compose,'interaction_ai_settings',lambda:{'model':'fake'})
    fake=AsyncMock(return_value='generated draft');monkeypatch.setattr(compose,'generate_interaction',fake)
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app,client=('127.0.0.1',123)),base_url='http://127.0.0.1') as client:
            payload={'items':[{'id':i,'version':1} for i in ids]}
            headers={'Idempotency-Key':'api-generate-key-001'}
            response=await client.post('/api/interactions/generate',json=payload,headers=headers)
            assert response.status_code==200,response.text
            assert (await client.post('/api/interactions/generate',json=payload,headers=headers)).json()['replayed']
            current=[(await client.get(f'/api/interactions/intents/{i}')).json() for i in ids]
            payload={'items':[{'id':r['id'],'version':r['version']} for r in current], 'decision':'approved'}
            response=await client.post('/api/interactions/review',json=payload,headers={'Idempotency-Key':'api-review-key-0001'})
            assert response.status_code==200,response.text
            assert all(x['review']=='approved' and x['task_status']=='draft' for x in response.json()['items'])
            payload['items']=[payload['items'][0]];payload['decision']='rejected'
            response=await client.post('/api/interactions/review',json=payload,headers={'Idempotency-Key':'api-review-key-0002'})
            assert response.status_code==200 and response.json()['items'][0]['review']=='rejected'
    asyncio.run(scenario())
    assert fake.await_count==2


def failed_reviewed_attempt(project, state=WriteState.NOT_SUBMITTED):
    from app import interaction_execution as execution
    body = sources()
    iid = create(body)['intent_ids'][0]
    approve([iid], project)
    execution.release(iid, {'version': 1, 'authorized_target': True},
                      request('initial-release-key-001'), project.engine, 'test')
    with db.get_session() as s:
        intent = s.get(InteractionIntent, iid)
        task = service.task_for(s, intent)
        assert claim_platform_write(s, task, 'comments.reply_exact', 'browser')[0]
        finish_platform_write(s, task, WriteOutcome(state, 'douyin', 'comments.reply_exact',
            'browser', reason='fixture_pre_submit_failure', evidence=('fixture_evidence',),
            result_id='reply-id' if state == WriteState.CONFIRMED else ''))
        task.status = 'failed'
        s.add(task); s.commit()
    return iid


def test_explicit_not_submitted_retry_preserves_history_and_http_idempotency(project):
    from app import interaction_execution as execution
    from app.submissions import write_receipt_key
    iid = failed_reviewed_attempt(project)
    body = {'version': 1, 'authorized_target': True}
    req = request('explicit-retry-key-0001')
    result = execution.retry_not_submitted(iid, body, req, project.engine, 'test')
    with db.get_session() as s:
        task = service.task_for(s, s.get(InteractionIntent, iid))
        assert task.status == 'pending' and not task.interaction_hold
        assert s.get(TaskSubmission, write_receipt_key(task)) is None
        history = s.get(TaskSubmission, result['previous_receipt'])
        assert history.scope == 'platform-write-history'
        assert json.loads(history.response_json)['state'] == 'not_submitted'
        # A newly claimed attempt is never rearmed by replaying the retry request.
        assert claim_platform_write(s, task, 'comments.reply_exact', 'browser')[0]
    replay = execution.retry_not_submitted(iid, body, req, project.engine, 'test')
    assert replay['replayed'] and replay['task_id'] == result['task_id']
    with db.get_session() as s:
        task = service.task_for(s, s.get(InteractionIntent, iid))
        assert task.status == 'doing'
        assert s.get(TaskSubmission, write_receipt_key(task)) is not None
    project.engine.execute_comment_task.assert_not_awaited()


@pytest.mark.parametrize('state', [WriteState.SUBMITTED, WriteState.UNCERTAIN,
                                   WriteState.CONFIRMED, WriteState.REJECTED])
def test_explicit_retry_never_rearms_possibly_submitted_or_rejected(project, state):
    from app import interaction_execution as execution
    iid = failed_reviewed_attempt(project, state)
    with pytest.raises(HTTPException, match='only_proven_not_submitted_can_retry'):
        execution.retry_not_submitted(iid, {'version': 1, 'authorized_target': True},
            request('explicit-retry-key-0001'), project.engine, 'test')


@pytest.mark.parametrize('body', [{'version': 2, 'authorized_target': True},
                                {'version': 1, 'authorized_target': False}])
def test_explicit_retry_requires_current_review_and_authorization(project, body):
    from app import interaction_execution as execution
    iid = failed_reviewed_attempt(project)
    with pytest.raises(HTTPException):
        execution.retry_not_submitted(iid, body, request('explicit-retry-key-0001'), project.engine, 'test')


def test_concurrent_explicit_retries_requeue_same_task_once(project):
    from app import interaction_execution as execution
    iid = failed_reviewed_attempt(project)
    barrier = threading.Barrier(2)
    def attempt(n):
        barrier.wait(timeout=5)
        try:
            return execution.retry_not_submitted(iid, {'version': 1, 'authorized_target': True},
                request('concurrent-retry-key-000' + str(n)), project.engine, 'test')['released']
        except HTTPException as exc:
            assert exc.status_code == 409
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(attempt, range(2))) == 1
    with db.get_session() as s:
        assert len(s.exec(select(TaskSubmission).where(TaskSubmission.scope == 'platform-write-history')).all()) == 1
        assert service.task_for(s, s.get(InteractionIntent, iid)).status == 'pending'
