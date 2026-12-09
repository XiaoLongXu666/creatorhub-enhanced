"""Offline PR8 contracts: no network, real browser or account state."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.config import Config
from app.platforms.interaction import capability, WRITE_OPERATIONS
from app.platforms.tiktok import parse_tiktok_comment, parse_tiktok_app_context
from app.platforms.tiktok.urls import parse_video_reference, parse_profile_reference
from app.platforms.tiktok.gates import TikTokGateMiddleware
from app.browser.account_hub import fetch_account_works
from app.browser.tiktok_fetcher import fetch_tiktok_comments
from app.browser.login import interactive_tiktok_login
from app.browser.manager import cookie_string_to_state


def test_identity_preserves_distinct_identifiers():
    c = parse_tiktok_comment({'cid': 'c', 'reply_id': 'parent', 'root_id': 'root',
        'user': {'uid': '12', 'secUid': 'SEC', 'uniqueId': 'handle', 'nickname': 'name'}})
    assert (c['user_uid'], c['user_sec_uid'], c['user_display_id']) == ('12', 'SEC', 'handle')
    assert c['user_profile_url'] == 'https://www.tiktok.com/@handle'
    assert c['identity_status'] == 'observed'
    assert c['reply_to'] == 'parent' and c['root_comment_id'] == 'root'
    anonymous = parse_tiktok_comment({'cid': 'x', 'user': {'nickname': 'name'}})
    assert anonymous['identity_status'] == 'pending'


@pytest.mark.parametrize('url', ['https://evil.test/@a/video/123', 'https://tiktok.com.evil.test/@a/video/123', 'http://www.tiktok.com/@a/video/123'])
def test_references_reject_foreign_hosts(url):
    assert parse_video_reference(url) is None
    assert not parse_profile_reference(url)


def test_reference_and_cookie_domain():
    assert parse_video_reference('https://www.tiktok.com/@author/video/123').author_unique_id == 'author'
    assert parse_video_reference('123') is None
    state = json.loads(cookie_string_to_state('sessionid=fixture', 'tiktok'))
    assert state['cookies'][0]['domain'] == '.tiktok.com'
    assert parse_tiktok_app_context({'isLogin': False, 'user': {'uid': '12'}}) is None


@pytest.mark.parametrize('operation', WRITE_OPERATIONS)
def test_no_write_capability(operation):
    for transport in ('api', 'browser'):
        assert not capability('tiktok', operation, transport).enabled


@pytest.mark.parametrize('enabled', [False, True])
def test_gate_keeps_writes_disabled(enabled):
    app = FastAPI()
    app.add_middleware(TikTokGateMiddleware, enabled=lambda: enabled)
    @app.post('/api/login/tiktok/start')
    async def login():
        return {'called': True}
    @app.post('/api/publish')
    async def publish():
        pytest.fail('write reached implementation')
    with TestClient(app) as client:
        assert client.post('/api/login/tiktok/start').status_code == (200 if enabled else 403)
        assert client.post('/api/publish', json={'platform': 'tiktok'}).status_code == 403
    assert Config().engine.tiktok_web_enabled is True


def test_existing_platform_request_body_preserved():
    from fastapi import Request
    app = FastAPI()
    app.add_middleware(TikTokGateMiddleware, enabled=lambda: False)
    @app.post('/read')
    async def read(request: Request):
        return await request.json()
    body = {'platform': 'douyin', 'text': 'fixture'}
    with TestClient(app) as client:
        assert client.post('/read', json=body).json() == body


def test_account_works_use_tiktok_reader(monkeypatch):
    read = AsyncMock(return_value=([{'id': '123', 'desc': 'fixture', 'author': {'uniqueId': 'me'}}], ''))
    monkeypatch.setattr('app.browser.tiktok_fetcher.fetch_tiktok_profile_works', read)
    rows, error = asyncio.run(fetch_account_works(object(), object(), 'tiktok', 'me'))
    assert not error and rows[0]['item_id'] == '123'
    assert read.call_args.args[2] == 'me'


class Page:
    url = 'https://www.tiktok.com/'
    def __init__(self, response=None, context=None):
        self.response, self.context, self.handler = response, context, None
        self.close = AsyncMock()
        self.wait_for_timeout = AsyncMock()
        self.bring_to_front = AsyncMock()
    def on(self, event, handler):
        self.handler = handler
    def is_closed(self):
        return False
    def locator(self, _):
        node = SimpleNamespace(inner_text=AsyncMock(return_value=''), click=AsyncMock())
        node.first = node
        return node
    async def goto(self, *_args, **_kwargs):
        if self.handler and self.response:
            await self.handler(self.response)
    async def evaluate(self, script):
        return self.context


@pytest.mark.parametrize('kind,expected', [('none', 'tiktok_comments_no_response'), ('empty', ''), ('rejected', 'tiktok_comments_api_rejected'), ('foreign', 'tiktok_comments_no_response')])
def test_comment_response_evidence(kind, expected):
    response = None if kind == 'none' else SimpleNamespace(
        url=('https://evil.test' if kind == 'foreign' else 'https://www.tiktok.com')+'/api/comment/list/?aweme_id=123',
        status=200, json=AsyncMock(return_value={'status_code': 5 if kind == 'rejected' else 0, 'comments': []}))
    page = Page(response)
    mgr = SimpleNamespace(new_page=AsyncMock(return_value=page))
    rows, error = asyncio.run(fetch_tiktok_comments(mgr, object(), '123', author_unique_id='me', max_scrolls=1))
    assert rows == [] and error == expected
    page.close.assert_awaited_once()


def test_login_uses_authenticated_identity():
    page = Page(context={'user': {'uid': '123', 'uniqueId': 'me', 'nickname': 'Fixture'}})
    ctx = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock(),
                          storage_state=AsyncMock(return_value={'cookies': []}))
    identity = SimpleNamespace()
    ok, state, nickname = asyncio.run(interactive_tiktok_login(
        SimpleNamespace(open_headed=AsyncMock(return_value=ctx)), identity, timeout_seconds=1))
    assert ok and nickname == 'Fixture'
    assert identity.observed_login_profile['user']['uid'] == '123'
    ctx.close.assert_awaited_once()


@pytest.fixture
def tiktok_account(tmp_path):
    import app.db as db
    from app.models import DouyinAccount
    previous = db._engine
    db.init_db(str(tmp_path / 'fixture.db'))
    with db.get_session() as session:
        account = DouyinAccount(platform='tiktok', status='active', douyin_id='me',
                                sec_uid='SEC_ME', uid='123', storage_state='{"cookies": []}')
        session.add(account)
        session.commit()
        session.refresh(account)
        account_id = account.id
    yield account_id
    db._engine.dispose()
    db._engine = previous


def test_comments_persist_author_and_deduplicate(tiktok_account, monkeypatch):
    from sqlmodel import select
    import app.db as db
    from app.engine.monitor import MonitorEngine
    from app.models import CommentRecord
    cfg = Config()
    cfg.engine.tiktok_web_enabled = True
    engine = MonitorEngine(cfg, SimpleNamespace(identity_for=lambda a: SimpleNamespace(account_id=a.id)))
    reader = AsyncMock(return_value=([{'cid': 'c1', 'text': 'hello', 'user': {
        'uid': '456', 'secUid': 'SEC_OTHER', 'uniqueId': 'other'}}], ''))
    monkeypatch.setattr('app.browser.tiktok_fetcher.fetch_tiktok_comments', reader)
    result = asyncio.run(engine._sync_work_comments_locked(tiktok_account, 'tiktok', '123', ''))
    assert result['added'] == 1
    again = asyncio.run(engine._sync_work_comments_locked(tiktok_account, 'tiktok', '123', ''))
    assert again['added'] == 0
    with db.get_session() as session:
        rows = session.exec(select(CommentRecord)).all()
        assert len(rows) == 1 and rows[0].user_uid == '456'
        assert rows[0].collection_account_id == tiktok_account
    assert reader.call_args.kwargs['author_unique_id'] == 'me'


def test_disabled_account_sync_gate(tiktok_account):
    app = FastAPI()
    app.add_middleware(TikTokGateMiddleware, enabled=lambda: False)
    @app.post('/api/accounts/{account_id}/works/sync')
    async def sync(account_id: int):
        pytest.fail('disabled reader invoked')
    with TestClient(app) as client:
        response = client.post(f'/api/accounts/{tiktok_account}/works/sync')
        assert response.status_code == 403


def test_legacy_writes_cannot_fall_through_to_douyin():
    from app.browser.account_hub import send_dm, do_follow
    for call in (send_dm(None, None, 'tiktok', text='fixture'), do_follow(None, None, 'tiktok')):
        ok, error = asyncio.run(call)
        assert not ok and error == 'tiktok_write_not_enabled'


def test_existing_queue_cannot_execute_unverified_tiktok_tasks():
    from datetime import datetime
    from app.engine.monitor import MonitorEngine
    row = SimpleNamespace(platform='tiktok')
    assert MonitorEngine._task_due(row, datetime.utcnow()) is False
    assert MonitorEngine._task_deferral(row)['error'] == 'tiktok_automation_not_enabled'
    assert MonitorEngine(Config(), object())._native_write_environment_error(row) == 'tiktok_write_not_enabled'


def test_tiktok_work_source_round_trip():
    from app.browser.account_hub import _norm_tiktok_work
    from app.main import _work_dict
    from app.models import AccountWork
    normalized = _norm_tiktok_work({'id': '123', 'author': {'uniqueId': 'me'}})
    work = AccountWork(platform='tiktok', account_id=1, **normalized)
    assert _work_dict(work)['source_url'] == 'https://www.tiktok.com/@me/video/123'


def test_account_sync_reuses_existing_upsert(tiktok_account, monkeypatch):
    import app.main as main
    import app.db as db
    from sqlmodel import select
    from app.models import AccountWork
    cfg = Config()
    cfg.engine.tiktok_web_enabled = True
    async def guarded(_account_id, _kind, _key, callback, **kwargs):
        return await callback()
    monkeypatch.setattr(main, 'cfg', cfg)
    monkeypatch.setattr(main, 'engine', SimpleNamespace(_proxy_bad=lambda a: False, guarded_read_pair=guarded))
    monkeypatch.setattr(main, 'browser', SimpleNamespace(identity_for=lambda a: SimpleNamespace(ua='', platform='tiktok')))
    reader = AsyncMock(return_value=([{'item_id': '123', 'desc': 'fixture'}], ''))
    monkeypatch.setattr(main, 'fetch_account_works', reader)
    assert asyncio.run(main.sync_account_works(tiktok_account))['added'] == 1
    assert asyncio.run(main.sync_account_works(tiktok_account))['added'] == 0
    assert reader.call_args.args[2:] == ('tiktok', 'me')
    with db.get_session() as session:
        rows = session.exec(select(AccountWork)).all()
        assert len(rows) == 1 and rows[0].platform == 'tiktok'


def test_login_timeout_never_saves_cookie_only_session():
    page = Page(context={'user': {'nickname': 'visitor'}})
    ctx = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock(),
                          storage_state=AsyncMock(return_value={'cookies': [{'name': 'sessionid'}]}))
    ok, state, _ = asyncio.run(interactive_tiktok_login(
        SimpleNamespace(open_headed=AsyncMock(return_value=ctx)), SimpleNamespace(), timeout_seconds=0))
    assert not ok and not state
    ctx.storage_state.assert_not_awaited()
    ctx.close.assert_awaited_once()


@pytest.mark.parametrize('as_string', [False, True])
def test_write_gate_resolves_account_body_even_without_platform(tiktok_account, as_string):
    app = FastAPI()
    app.add_middleware(TikTokGateMiddleware, enabled=lambda: True)
    @app.post('/api/publish')
    async def publish():
        pytest.fail('TikTok write reached implementation')
    with TestClient(app) as client:
        response = client.post('/api/publish', json={
            'account_id': str(tiktok_account) if as_string else tiktok_account})
        assert response.status_code == 403


@pytest.mark.parametrize('parent', ['', '&comment_id=parent123'])
def test_reply_response_never_uses_video_id_as_parent(parent):
    response = SimpleNamespace(url='https://www.tiktok.com/api/comment/list/reply/?item_id=123'+parent,
        status=200, json=AsyncMock(return_value={'comments': [{'cid': 'child', 'user': {'uid': '2'}}]}))
    page = Page(response)
    rows, error = asyncio.run(fetch_tiktok_comments(SimpleNamespace(new_page=AsyncMock(return_value=page)),
        object(), '123', author_unique_id='me', include_replies=True, max_scrolls=1))
    if parent:
        assert rows[0]['reply_id'] == 'parent123' and not error
    else:
        assert not rows and error == 'tiktok_reply_missing_parent'


@pytest.mark.parametrize('enabled', [False, True])
def test_manual_switch_never_hides_platform_or_enables_writes(enabled, monkeypatch):
    import app.main as main
    cfg = Config()
    cfg.engine.tiktok_web_enabled = enabled
    monkeypatch.setattr(main, 'cfg', cfg)
    status = asyncio.run(main.tiktok_status())
    assert status['platform_visible'] is True
    assert status['manual_login_enabled'] is enabled
    assert status['manual_read_enabled'] is enabled
    assert not status['writes_enabled'] and not status['verified']


def test_tiktok_login_attaches_only_its_new_page(monkeypatch):
    import sys
    from types import ModuleType
    from unittest.mock import Mock
    extension = ModuleType('app.browser.login_view')
    extension.attach = Mock()
    monkeypatch.setitem(sys.modules, 'app.browser.login_view', extension)
    page = Page(context={'user': {'uid': '123', 'uniqueId': 'me'}})
    ctx = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock(),
                          storage_state=AsyncMock(return_value={'cookies': []}))
    ok, _, _ = asyncio.run(interactive_tiktok_login(
        SimpleNamespace(open_headed=AsyncMock(return_value=ctx)), SimpleNamespace(), timeout_seconds=1))
    assert ok
    extension.attach.assert_called_once_with(page)
