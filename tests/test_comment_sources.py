import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import inspect, text
from sqlmodel import Session, create_engine, select

from app import db
from app.comment_reads import (CommentBatch, first_dm_target_key, query_comments,
                               read_comments, reply_target_key, save_read_state)
from app.config import Config
from app.engine.collection import KeywordCollector
from app.engine.monitor import MonitorEngine
from app.models import (AccountWork, CommentRecord, CommentWatch, DouyinAccount,
                        KeywordCollectionComment, KeywordCollectionContent,
                        KeywordCollectionJob)
from app.platforms.douyin.extract import parse_comment as dy_comment
from app.platforms.xhs.extract import parse_comment as xhs_comment, flatten_comments
from app.platforms.interaction import (CapabilityVerification, CommentRef,
                                      InteractionRequest, UserRef)
from app.platforms.interaction_adapters import DouyinInteractionAdapter


@pytest.fixture
def database(tmp_path):
    previous = db._engine
    engine = db.init_db(str(tmp_path / 'comments.db'))
    yield engine
    engine.dispose()
    db._engine = previous


def add(session, row):
    session.add(row); session.commit(); session.refresh(row)
    return row


def dy(cid='c', uid='12', sec='sec', display='shown'):
    return dy_comment({'cid': cid, 'text': 'same', 'user': {
        'uid': uid, 'sec_uid': sec, 'unique_id': display, 'nickname': 'same nickname'}})


def test_identity_namespaces_no_nickname_or_display_id_inference():
    a, b, c = dy('a'), dy('b', uid='13', sec='sec2'), dy('c')
    assert a['user_nickname'] == b['user_nickname']
    assert a['user_uid'] != b['user_uid']
    assert a['user_uid'] == c['user_uid'] and a['comment_id'] != c['comment_id']
    assert (a['user_uid'], a['user_sec_uid'], a['user_display_id']) == ('12', 'sec', 'shown')
    missing = dy(uid='', sec='', display='12345')
    assert missing['user_uid'] is None and missing['user_sec_uid'] == ''
    assert missing['identity_status'] == 'pending'
    assert missing['user_profile_url'] is None
    assert dy(uid='not-a-number')['user_uid'] is None
    xhs = xhs_comment({'id':'x', 'user_info': {'user_id':'12', 'red_id':'shown', 'nickname':'same nickname'}})
    assert xhs['user_uid'] == '12' and xhs['user_sec_uid'] == ''
    assert xhs['user_profile_url'].endswith('/12')
    assert dy()['user_profile_url'].endswith('/sec')


def test_nested_reply_preserves_immediate_parent_and_root_without_mutation():
    raw = [{'id':'root', 'user_info':{}, 'sub_comments': [
        {'id':'sub', 'target_comment':{'id':'other-child'}, 'user_info':{}}]}]
    flat = flatten_comments(raw)
    root, sub = map(xhs_comment, flat)
    assert root['reply_to'] == '' and root['root_comment_id'] is None
    assert sub['reply_to'] == 'other-child' and sub['root_comment_id'] == 'root'
    assert 'root_comment_id' not in raw[0]['sub_comments'][0]


def test_three_sources_use_pr1_references_and_capture_account(database):
    with Session(database) as s:
        own = add(s, AccountWork(platform='douyin', account_id=1, item_id='work'))
        watch = add(s, CommentWatch(platform='douyin', account_id=1, aweme_id='work'))
        job = add(s, KeywordCollectionJob(platform='douyin', account_id=1))
        content = add(s, KeywordCollectionContent(job_id=job.id, platform='douyin', aweme_id='work'))
        own_id, watch_id, content_id, job_id = own.id, watch.id, content.id, job.id
        add(s, CommentRecord(platform='douyin', watch_id=0, aweme_id='work', collection_account_id=1, **dy('own')))
        add(s, CommentRecord(platform='douyin', watch_id=watch.id, aweme_id='work', collection_account_id=1, **dy('watch')))
    KeywordCollector._persist_comments(job_id, content_id, 'douyin', 'work', CommentBatch([dy('keyword')], transport='api', complete=False))
    with Session(database) as s:
        for kind, source in [('own_work', own_id), ('watch', watch_id), ('keyword', content_id)]:
            page = query_comments(s, platform='douyin', source_type=kind, source_record_id=source)
            row = page.items[0]
            assert isinstance(row.comment_ref, CommentRef) and isinstance(row.author_user_ref, UserRef)
            assert row.author_user_ref.uid == '12' and row.collection_account_id == 1
            assert row.source_type == kind and row.source_record_id == source
            assert reply_target_key(2, row.comment_ref) != reply_target_key(1, row.comment_ref)
        page = query_comments(s, platform='douyin', source_type='keyword', source_record_id=content_id)
        assert page.platform_complete is False and page.transport == 'api'


def test_platform_and_work_query_isolation_including_legacy_endpoint(database):
    from app.main import list_work_comments
    with Session(database) as s:
        works = []
        for pf in ['douyin', 'xhs']:
            w = add(s, AccountWork(platform=pf, account_id=1, item_id='same-work'))
            works.append(w.id)
            add(s, CommentRecord(platform=pf, watch_id=0, aweme_id='same-work', comment_id='same-comment', text=pf))
    for pf, wid in zip(['douyin','xhs'], works):
        result = asyncio.run(list_work_comments(wid))
        assert len(result) == 1 and result[0]['text'] == pf
        with Session(database) as s:
            result = query_comments(s, platform=pf, source_type='own_work', source_record_id=wid)
            assert result.items[0].comment_ref.platform == pf and len(result.items) == 1
            with pytest.raises(ValueError):
                query_comments(s, platform='unknown', source_type='own_work', source_record_id=wid)


def test_dedupe_targets_do_not_use_comment_count_nick_or_collector():
    assert reply_target_key(9, CommentRef('douyin','work','a')) != reply_target_key(9, CommentRef('douyin','work','b'))
    user = UserRef('douyin', uid='12', sec_uid='sec', display_id='shown')
    key = first_dm_target_key(9, user, identity_confirmed=True)
    assert key == first_dm_target_key(9, UserRef('douyin', uid='12'), identity_confirmed=True)
    assert key != first_dm_target_key(9, UserRef('xhs', uid='12'), identity_confirmed=True)
    assert key != first_dm_target_key(8, user, identity_confirmed=True)
    with pytest.raises(ValueError): first_dm_target_key(9, user)
    with pytest.raises(ValueError): first_dm_target_key(9, UserRef('douyin', display_id='12'), identity_confirmed=True)
    with pytest.raises(ValueError): reply_target_key(9, CommentRef('douyin','work'))


def test_empty_failure_and_incomplete_query_are_not_empty_success(database):
    with Session(database) as s:
        w = add(s, CommentWatch(platform='xhs', account_id=2, aweme_id='note'))
        save_read_state(w, CommentBatch(transport='browser', error='timeout'), work_id='note')
        s.add(w); s.commit()
        page = query_comments(s, platform='xhs', source_type='watch', source_record_id=w.id)
        assert page.status == 'failed' and not page.items and page.error == 'timeout'
        add(s, CommentRecord(platform='xhs', watch_id=w.id, aweme_id='note', comment_id='old'))
        page = query_comments(s, platform='xhs', source_type='watch', source_record_id=w.id)
        assert page.status == 'partial' and page.error == 'timeout'
        save_read_state(w, CommentBatch(transport='api', complete=False), work_id='note')
        s.add(w); s.commit()
        assert query_comments(s, platform='xhs', source_type='watch', source_record_id=w.id).platform_complete is False


def test_query_has_more_is_separate_from_platform_complete(database):
    with Session(database) as s:
        w = add(s, CommentWatch(platform='douyin', account_id=1, aweme_id='w'))
        for cid in ['a','b']:
            add(s, CommentRecord(watch_id=w.id, aweme_id='w', **dy(cid)))
        save_read_state(w, CommentBatch(transport='api', complete=True), work_id='w')
        s.add(w); s.commit()
        page = query_comments(s, platform='douyin', source_type='watch', source_record_id=w.id, limit=1)
        assert page.has_more and page.platform_complete is True
        assert page.items[0].collection_account_id is None  # don't infer historical account
        assert not query_comments(s, platform='douyin', source_type='watch', source_record_id=w.id, offset=1).has_more


def test_additive_migration_duplicate_history_and_bounded_backfill(tmp_path):
    path = tmp_path/'legacy.db'
    old = create_engine(f'sqlite:///{path}')
    with old.begin() as c:
        c.execute(text('CREATE TABLE commentrecord (id INTEGER PRIMARY KEY, platform VARCHAR, watch_id INTEGER, aweme_id VARCHAR, comment_id VARCHAR, user_sec_uid VARCHAR, created_at DATETIME)'))
        c.execute(text("INSERT INTO commentrecord VALUES (1,'douyin',0,'w','same','old-sec','2026-01-01'), (2,'douyin',0,'w','same','','2026-01-01')"))
        c.execute(text('CREATE TABLE keywordcollectioncomment (id INTEGER PRIMARY KEY, job_id INTEGER, content_id INTEGER, platform VARCHAR, aweme_id VARCHAR, comment_id VARCHAR, created_at DATETIME)'))
        c.execute(text("INSERT INTO keywordcollectioncomment VALUES (1,1,1,'xhs','w','same','2026-01-01'),(2,1,1,'xhs','w','same','2026-01-01')"))
    previous = db._engine
    try:
        engine = db.init_db(str(path))
        def columns_of():
            return [{**c, 'type': str(c['type'])} for c in inspect(engine).get_columns('commentrecord')]
        columns = columns_of()
        indexes = inspect(engine).get_indexes('commentrecord')
        with Session(engine) as s:
            rows = s.exec(select(CommentRecord)).all()
            assert len(rows) == 2 and rows[0].identity_status is None
            assert len(s.exec(select(KeywordCollectionComment)).all()) == 2
        assert all(not i['unique'] for i in indexes)
        assert db.backfill_comment_identities(engine, limit=1) == 1
        with Session(engine) as s:
            first, second = s.exec(select(CommentRecord).order_by(CommentRecord.id)).all()
            assert first.user_sec_uid == 'old-sec' and first.user_uid is None
            assert first.identity_status == 'observed' and second.identity_status is None
        assert db.backfill_comment_identities(engine, after_id=1, limit=1) == 2
        db._auto_migrate(engine); db._auto_migrate(engine)
        assert columns_of() == columns
        assert inspect(engine).get_indexes('commentrecord') == indexes
        with Session(engine) as s:
            assert s.get(CommentRecord,2).identity_status == 'pending'
            assert len(s.exec(select(CommentRecord)).all()) == 2
        engine.dispose()
    finally:
        db._engine = previous
        old.dispose()


def test_douyin_pagination_retains_root_and_reports_budget_or_failure():
    from app.platforms.douyin.client import DouyinClient
    client = object.__new__(DouyinClient)
    client.last_error = ''
    client.fetch_comments_page = AsyncMock(return_value={'comments':[{'cid':'root','reply_comment_total':1}], 'has_more':0})
    client.fetch_replies_page = AsyncMock(return_value={'comments':[{'cid':'sub','reply_id':'other'}], 'has_more':0})
    values = asyncio.run(client.fetch_all_comments('work'))
    assert isinstance(values,list) and values.complete is True
    parsed = dy_comment(values[-1])
    assert parsed['root_comment_id'] == 'root' and parsed['reply_to'] == 'other'
    client.fetch_comments_page.return_value['has_more'] = 1
    assert asyncio.run(client.fetch_all_comments('work', max_pages=1)).complete is False
    client.last_error = 'network_failed'
    client.fetch_comments_page.return_value = {}
    values = asyncio.run(client.fetch_all_comments('work'))
    assert values.error == 'network_failed' and values.complete is False


def test_live_read_reuses_pr1_account_permission_and_refs():
    account=SimpleNamespace(id=1,platform='douyin',identity_mode='legacy')
    cfg=Config();cfg.engine.douyin_read_mode='api'
    client=SimpleNamespace(fetch_all_comments=AsyncMock(return_value=CommentBatch([
        {'cid':'c','user':{'uid':'12','sec_uid':'sec'}}],transport='api',complete=False)))
    request=InteractionRequest('douyin',1,'comments.read','api',comment=CommentRef('douyin','w'))
    adapter=DouyinInteractionAdapter(account,cfg,client=client)
    blocked=asyncio.run(read_comments(adapter,request))
    assert blocked.error and not blocked
    client.fetch_all_comments.assert_not_awaited()
    adapter.verifications=(CapabilityVerification('douyin',1,'comments.read','api','fixture',datetime.now(timezone.utc)+timedelta(hours=1)),)
    batch=asyncio.run(read_comments(adapter,request))
    assert batch[0].comment_ref.comment_id == 'c' and batch[0].author_user_ref.uid == '12'
    assert batch.complete is False and batch[0].collection_account_id == 1


def test_monitor_ingest_keeps_author_and_error_without_new_task(database):
    cfg=Config();engine=MonitorEngine(cfg,SimpleNamespace())
    with Session(database) as s:
        watch=add(s,CommentWatch(platform='douyin',account_id=7,aweme_id='w'));wid=watch.id
    count=asyncio.run(engine._ingest(wid,'w',CommentBatch([dy()],transport='api',complete=False),'name','work',True))
    assert count == 1
    with Session(database) as s:
        page=query_comments(s,platform='douyin',source_type='watch',source_record_id=wid)
        assert page.items[0].collection_account_id == 7 and page.items[0].author_user_ref.uid == '12'
        assert page.platform_complete is False
    asyncio.run(engine._ingest(wid,'w',CommentBatch(transport='browser',error='unavailable'),'name','work',True))
    with Session(database) as s:
        assert query_comments(s,platform='douyin',source_type='watch',source_record_id=wid).error == 'unavailable'


def test_own_work_collection_does_not_dedupe_against_another_platform(database, monkeypatch):
    with Session(database) as s:
        account = add(s, DouyinAccount(platform='douyin', storage_state=json.dumps({
            'cookies':[{'name':'sid_tt','value':'fixture','domain':'.douyin.com'}]})))
        aid = account.id
        add(s, CommentRecord(platform='xhs', watch_id=0, aweme_id='same', comment_id='c'))
    @asynccontextmanager
    async def scope(): yield
    client = SimpleNamespace(last_error='', session_scope=scope,
        fetch_all_comments=AsyncMock(return_value=CommentBatch([
            {'cid':'c','user':{'uid':'12','sec_uid':'sec'}}],transport='api',complete=True)))
    monkeypatch.setattr('app.engine.monitor.DouyinClient', lambda *args, **kwargs: client)
    cfg=Config(); cfg.engine.douyin_read_mode='api'
    engine=MonitorEngine(cfg,SimpleNamespace())
    result=asyncio.run(engine._sync_work_comments_locked(aid,'douyin','same',''))
    assert result['added'] == 1 and result['complete'] is True
    with Session(database) as s:
        rows=s.exec(select(CommentRecord).where(CommentRecord.aweme_id=='same')).all()
        assert {r.platform for r in rows} == {'douyin','xhs'}
        assert next(r for r in rows if r.platform=='douyin').collection_account_id == aid
    mismatch=asyncio.run(engine._sync_work_comments_locked(aid,'xhs','same',''))
    assert not mismatch['ok'] and '平台' in mismatch['error']


def test_changed_watch_account_does_not_relabel_historical_collector(database):
    with Session(database) as s:
        watch=add(s,CommentWatch(platform='douyin',account_id=1,aweme_id='w'))
        add(s,CommentRecord(watch_id=watch.id,aweme_id='w',collection_account_id=1,**dy()))
        watch.account_id=2;s.add(watch);s.commit()
        page=query_comments(s,platform='douyin',source_type='watch',source_record_id=watch.id)
        assert page.items[0].collection_account_id == 1
        assert page.items[0].author_user_ref.uid == '12'


def test_xhs_single_page_monitor_records_incompleteness_and_failure(database):
    engine=MonitorEngine(Config(),SimpleNamespace())
    client=SimpleNamespace(note_comments=AsyncMock(return_value={
        'comments':[{'id':'root','user_info':{'user_id':'x'}}], 'has_more': True}))
    batch=asyncio.run(engine._xhs_fetch_comments(client,'note','token',set()))
    assert batch.complete is False and batch.transport == 'api'
    client.note_comments.side_effect=ValueError('invalid comment payload')
    batch=asyncio.run(engine._xhs_fetch_comments(client,'note','token',set()))
    assert batch.error and not batch and batch.complete is False


def test_repeated_init_preserves_historical_comment_tasks_and_new_columns(database):
    from app.models import CommentTask
    with Session(database) as s:
        task=add(s,CommentTask(platform='douyin',account_id=1,aweme_id='work',content='keep',status='uncertain'))
        task_id=task.id
    path=database.url.database
    again=db.init_db(path)
    try:
        with Session(again) as s:
            assert s.get(CommentTask,task_id).status == 'uncertain'
            assert s.get(CommentTask,task_id).content == 'keep'
        assert inspect(again).get_columns('keywordcollectioncomment')
    finally:
        again.dispose()
        db._engine=database


def test_live_read_invalid_records_remain_partial_not_empty_success():
    request = InteractionRequest('douyin', 1, 'comments.read', 'api', comment=CommentRef('douyin', 'w'))
    adapter = SimpleNamespace(read=AsyncMock(return_value=CommentBatch([
        {'cid': 'valid', 'user': {'uid': '12'}}, {'text': 'missing ID'}], complete=True)))
    batch = asyncio.run(read_comments(adapter, request))
    assert len(batch) == 1 and batch.error == 'invalid_comment_record'
    assert batch.complete is False


def test_missing_xhs_credentials_keep_old_return_but_record_failure(database, monkeypatch):
    engine = MonitorEngine(Config(), SimpleNamespace())
    monkeypatch.setattr(engine, '_xhs_browser_reads_enabled', lambda: False)
    monkeypatch.setattr(engine, '_xhs_client', lambda *args: None)
    with Session(database) as s:
        w = add(s, CommentWatch(platform='xhs', account_id=2, aweme_id='note'))
        wid = w.id
    result = asyncio.run(engine._cw_xhs_note(wid, SimpleNamespace(), '', 'note', '', 'name', True))
    assert result == (0, None)
    with Session(database) as s:
        page = query_comments(s, platform='xhs', source_type='watch', source_record_id=wid)
        assert page.status == 'failed' and page.error == 'missing_xhs_a1_cookie'
        assert page.transport == 'api'
