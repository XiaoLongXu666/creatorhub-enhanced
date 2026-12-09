"""PR8.2 offline regression; all remote boundaries mocked, isolated SQLite."""
import asyncio
import json
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select
from app.config import Config
from app import db
from app.models import DouyinAccount, MonitorTarget, CommentWatch, CommentRecord, ContentRecord, KeywordCollectionJob, KeywordCollectionContent
from app.platforms.tiktok.client import TikTokNativeClient, TikTokNativeResult, _cookie_map
from app.platforms.tiktok import reads
from app.engine.monitor import MonitorEngine
from app.engine.collection import KeywordCollector


@pytest.fixture
def env(tmp_path, monkeypatch):
    previous = db._engine
    db.init_db(str(tmp_path / 'test.db'))
    cfg = Config()
    with db.get_session() as session:
        acc = DouyinAccount(platform='tiktok', douyin_id='me', uid='1', storage_state='{"cookies":[]}')
        session.add(acc); session.commit(); session.refresh(acc)
    identity = NS(ua=cfg.engine.user_agent, proxy='', locale='en-US', timezone_id='UTC', viewport_w=1280, viewport_h=800, fp_seed='fixture', account_id=acc.id)
    browser = NS(identity_for=lambda _: identity)
    engine = MonitorEngine(cfg, browser)
    import app.main as main
    monkeypatch.setattr(main, 'cfg', cfg)
    monkeypatch.setattr(main, 'engine', None)
    yield NS(cfg=cfg, acc=acc, identity=identity, browser=browser, engine=engine, main=main)
    db._engine.dispose(); db._engine = previous


def work(id='123', timestamp=1700000000, author='creator'):
    return {'id': id, 'createTime': timestamp, 'author': {'id': '99','secUid':'SEC','uniqueId':author}, 'desc':'fixture'}


def test_search_pagination_dedupe_and_repeated_cursor(env, monkeypatch):
    fetch = AsyncMock(side_effect=[TikTokNativeResult(items=[work('1')],has_more=True,cursor='10'),
        TikTokNativeResult(items=[work('1'),work('2')],has_more=True,cursor='10')])
    monkeypatch.setattr(reads, 'client_for', lambda *args: NS(search=fetch))
    job=KeywordCollectionJob(max_contents_per_keyword=5,max_pages_per_keyword=4,stagnant_pages=2)
    rows,error=asyncio.run(reads.search(env.browser,env.acc,env.identity,env.cfg,'fixture',job))
    assert not error and len(rows)==2
    assert [c.kwargs['offset'] for c in fetch.call_args_list] == [0,10]


def test_partial_reply_error_is_preserved():
    client=TikTokNativeClient(storage_state='',user_agent='fixture')
    client._get_json=AsyncMock(side_effect=[
        (TikTokNativeResult(),{'comments':[{'cid':'root','reply_comment_total':1},{'cid':'other','reply_comment_total':1}],'has_more':False}),
        (TikTokNativeResult(error='denied',category='auth_failure'),None)])
    result=asyncio.run(client.comments('123',count=5,include_replies=True))
    assert result.error=='denied' and not result.compatible and len(result.items)==2
    assert client._get_json.await_count == 2


def test_native_reply_keeps_parent_root_and_identity():
    client=TikTokNativeClient(storage_state='',user_agent='fixture')
    client._get_json=AsyncMock(side_effect=[
        (TikTokNativeResult(),{'comments':[{'cid':'root','reply_comment_total':1}],'has_more':False}),
        (TikTokNativeResult(),{'comments':[{'cid':'child','reply_id':'0','user':{'uid':'12','secUid':'S','uniqueId':'alice'}}],'has_more':False})])
    result=asyncio.run(client.comments('123',count=5,include_replies=True))
    from app.platforms.tiktok.extract import parse_tiktok_comment
    c=parse_tiktok_comment(result.items[1])
    assert c['reply_to']==c['root_comment_id']=='root'
    assert (c['user_uid'],c['user_sec_uid'],c['user_display_id'])==('12','S','alice')


def test_native_repeated_cursor_is_bounded():
    client=TikTokNativeClient(storage_state='',user_agent='fixture')
    client._get_json=AsyncMock(return_value=(TikTokNativeResult(),{'comments':[],'has_more':True,'cursor':'0'}))
    asyncio.run(client.comments('123',count=200))
    assert client._get_json.await_count==1


@pytest.mark.parametrize('payload',[{},[],{'status_code':0}])
def test_native_malformed_comments_are_failure(payload):
    client=TikTokNativeClient(storage_state='',user_agent='fixture')
    client._get_json=AsyncMock(return_value=(TikTokNativeResult(),payload))
    result=asyncio.run(client.comments('123'))
    assert result.error and not result.compatible


def test_cookie_scope_rejects_unknown_and_foreign_domains():
    assert _cookie_map({'cookies':[{'domain':'evil.test','name':'a','value':'secret'}, {'name':'b','value':'secret'}, {'domain':'.tiktok.com','name':'ok','value':'fixture'}]})=={'ok':'fixture'}


def test_creator_manual_backfill_dedupe_and_no_download(env,monkeypatch):
    with db.get_session() as s:
        t=MonitorTarget(platform='tiktok',sec_uid='creator',account_id=env.acc.id,initial_backfill_count=1,download_enabled=True)
        s.add(t);s.commit();s.refresh(t)
    read=AsyncMock(return_value=([work('123'),work('124',1600000000)],''))
    monkeypatch.setattr('app.engine.tiktok_reads.fetch_tiktok_profile_works',read)
    assert asyncio.run(env.engine._scan_tiktok_target_locked(t.id))['new']==1
    assert asyncio.run(env.engine._scan_tiktok_target_locked(t.id))['new']==0
    with db.get_session() as s:
        rows=s.exec(select(ContentRecord)).all()
        assert len(rows)==1 and rows[0].download_status=='skipped'
    assert not env.engine._periodic_due(t,'monitor')


def test_failed_first_scan_does_not_consume_backfill(env,monkeypatch):
    with db.get_session() as s:
        t=MonitorTarget(platform='tiktok',sec_uid='creator',account_id=env.acc.id)
        s.add(t);s.commit();s.refresh(t)
    monkeypatch.setattr('app.engine.tiktok_reads.fetch_tiktok_profile_works',AsyncMock(return_value=([],'blocked')))
    assert not asyncio.run(env.engine._scan_tiktok_target_locked(t.id))['ok']
    with db.get_session() as s: assert s.get(MonitorTarget,t.id).last_scan_at is None


@pytest.mark.parametrize('kind',['video','user'])
def test_comment_watch_identity_dedupe_and_author_scope(env,monkeypatch,kind):
    with db.get_session() as s:
        w=CommentWatch(platform='tiktok',kind=kind,aweme_id='123',sec_uid='creator',account_id=env.acc.id)
        s.add(w);s.commit();s.refresh(w)
    monkeypatch.setattr('app.engine.tiktok_reads.fetch_tiktok_profile_works',AsyncMock(return_value=([work(timestamp=int(datetime.utcnow().timestamp()))],'')))
    from app.platforms.tiktok.extract import parse_tiktok_comment
    batch=reads.CommentBatch([parse_tiktok_comment({'cid':'child','reply_id':'root','root_id':'root','user':{'uid':'12','secUid':'S','uniqueId':'alice'}})],transport='api')
    reader=AsyncMock(return_value=(batch,'')); monkeypatch.setattr(reads,'comments',reader)
    assert asyncio.run(env.engine._scan_tiktok_watch_locked(w.id))['new_comments']==1
    assert asyncio.run(env.engine._scan_tiktok_watch_locked(w.id))['new_comments']==0
    assert reader.call_args.kwargs['author']=='creator'
    with db.get_session() as s:
        c=s.exec(select(CommentRecord)).one()
        assert c.user_uid=='12' and c.collection_account_id==env.acc.id and c.reply_to==c.root_comment_id=='root'
    assert not env.engine._periodic_due(w,'comment_watch')


def test_collection_reuses_models_and_retains_author_context(env,monkeypatch):
    with db.get_session() as s:
        j=KeywordCollectionJob(platform='tiktok',account_id=env.acc.id,keywords='["fixture"]',max_comments_per_content=0)
        s.add(j);s.commit();s.refresh(j)
    monkeypatch.setattr(reads,'search',AsyncMock(return_value=([work()],'')))
    collector=KeywordCollector(env.cfg,env.browser,None)
    assert asyncio.run(collector.run(j.id,env.acc))['contents']==1
    assert asyncio.run(collector.run(j.id,env.acc))['contents']==1
    with db.get_session() as s:
        c=s.exec(select(KeywordCollectionContent)).one()
        context=json.loads(c.comment_read_state)['work_context']
        assert c.author_id=='99' and context['author']['secUid']=='SEC' and context['source_url'].endswith('/123')


@pytest.mark.parametrize('kind,url',[('creator','@creator'),('video','https://www.tiktok.com/@creator/video/123')])
def test_api_creation_is_paused_and_rejects_enabling(env,kind,url):
    async def local_app(scope, receive, send):
        await env.main.app(dict(scope, client=('127.0.0.1', 50000)), receive, send)
    client=TestClient(local_app, base_url='http://localhost')
    path='/api/monitors' if kind=='creator' else '/api/comment-watches'
    body={'platform':'tiktok','account_id':env.acc.id, 'download_enabled':False}
    body.update({'url_or_secuid':url} if kind=='creator' else {'url_or_id':url,'kind':'video'})
    response=client.post(path,json=body)
    assert response.status_code==200,response.text
    id=response.json()['id']; assert response.json()['enabled'] is False
    assert client.put(path+'/'+str(id),json={'enabled':True}).status_code==403
    assert client.post('/api/publish',json={'account_id':env.acc.id}).status_code==403


@pytest.mark.parametrize('options',[{'download_media':True},{'source_type':'creator','source_ref':'creator'},{'search_sort':'latest'}])
def test_invalid_collection_modes_fail_closed(env,options):
    body=env.main.KeywordCollectionIn(platform='tiktok',account_id=env.acc.id,keywords=['fixture'],**options)
    from fastapi import HTTPException
    with pytest.raises(HTTPException): env.main._validated_collection_input(body)


def test_disabled_read_flag_blocks_engine(env):
    env.cfg.engine.tiktok_web_enabled=False
    with pytest.raises(ValueError):env.engine._tiktok_account(env.acc.id)


def test_profile_filters_foreign_author_and_preserves_empty_valid(monkeypatch):
    from tests.test_tiktok_web import Page
    from app.browser import tiktok_fetcher as f
    response=NS(url='https://www.tiktok.com/api/post/item_list/',status=200,
        json=AsyncMock(return_value={'itemList':[work('1',author='foreign'),work('2',author='me')],'statusCode':0}))
    page=Page(response)
    monkeypatch.setattr(f,'_merge_page_items',AsyncMock())
    monkeypatch.setattr(f,'_page_failure',AsyncMock(return_value=''))
    browser=NS(new_page=AsyncMock(return_value=page))
    rows,error=asyncio.run(f.fetch_tiktok_profile_works(browser,object(),'me',max_scrolls=1))
    assert not error and [v['id'] for v in rows]==['2']
    response.json=AsyncMock(return_value={'itemList':[],'statusCode':0})
    rows,error=asyncio.run(f.fetch_tiktok_profile_works(browser,object(),'me',max_scrolls=1))
    assert not rows and not error


def test_keyword_and_creator_are_separate_and_global_job_dedupes(env,monkeypatch):
    with db.get_session() as s:
        job=KeywordCollectionJob(platform='tiktok',account_id=env.acc.id,keywords='["one","two"]',max_comments_per_content=0)
        s.add(job);s.commit();s.refresh(job)
    monkeypatch.setattr(reads,'search',AsyncMock(return_value=([work()],'')))
    result=asyncio.run(KeywordCollector(env.cfg,env.browser,None).run(job.id,env.acc))
    assert result['contents']==1
    with db.get_session() as s:assert not s.exec(select(MonitorTarget)).all()


def test_download_context_uses_bound_account_without_sending(env):
    from app.platforms.tiktok.download_context import download_context
    env.acc.storage_state=json.dumps({'cookies':[{'domain':'.tiktok.com','name':'sessionid','value':'fixture'}, {'domain':'.douyin.com','name':'foreign','value':'fixture'}]})
    value=download_context(env.acc,env.identity,'https://www.tiktok.com/@creator/video/123')
    assert value['cookies']=={'sessionid':'fixture'} and value['user_agent']==env.identity.ua
    with pytest.raises(ValueError):download_context(env.acc,NS(account_id=999),'https://www.tiktok.com/@creator/video/123')
