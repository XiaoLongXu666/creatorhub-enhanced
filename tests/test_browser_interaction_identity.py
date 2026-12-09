"""Offline current-user identity checks; no platform or account browser access."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.browser.interaction_identity import PageIdentityGuard
from app.platforms.browser_interaction import BrowserInteractionAdapter
from app.platforms.interaction import CommentRef, InteractionRequest, WriteOutcome, WriteState


SELF = 'https://www.douyin.com/aweme/v1/web/user/profile/self/?a_bogus=secret-signature'
USER = {'uid': '123456', 'sec_uid': 'fixture-sec-uid'}


def account(platform='douyin'):
    return SimpleNamespace(id=7, platform=platform, uid=USER['uid'],
                           sec_uid=USER['sec_uid'], status='active')


def response(payload=None, *, url=SELF, status=200, method='GET', error=None):
    return SimpleNamespace(url=url, status=status, request=SimpleNamespace(url=url, method=method),
                           json=AsyncMock(side_effect=error, return_value=payload))


class Page:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.listeners = {}
        self.visits = []
        self.url = 'about:blank'
        self.context = SimpleNamespace(cookies=AsyncMock(return_value=[
            {'name': 'sessionid', 'domain': '.douyin.com', 'value': 'secret-cookie'}]))
        self.cdp = SimpleNamespace(send=AsyncMock(), detach=AsyncMock())
        self.context.new_cdp_session = AsyncMock(return_value=self.cdp)
        self.evaluate = AsyncMock(return_value=False)
        self.route = AsyncMock()
        self.route_web_socket = AsyncMock()
        self.close = AsyncMock()

    def on(self, event, callback):
        self.listeners.setdefault(event, []).append(callback)

    def remove_listener(self, event, callback):
        self.listeners[event].remove(callback)

    def emit(self, result):
        for callback in self.listeners.get('request', []):
            callback(result.request)
        for callback in self.listeners.get('response', []):
            callback(result)

    async def goto(self, url, **_kwargs):
        self.url = url
        self.visits.append(url)
        if self.responses:
            result = self.responses.pop(0)
            if result is not None:
                self.emit(result)

    async def wait_for_timeout(self, _milliseconds):
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def mock_read_retry(monkeypatch):
    retry = AsyncMock(return_value=None)
    monkeypatch.setattr('app.browser.fetcher._refetch_in_page', retry)
    return retry


@pytest.mark.parametrize('payload', [
    {'user': USER}, {'user_info': USER}, {'data': {'user': USER}},
    {'data': {'user_info': USER}}, USER,
])
def test_supported_current_user_shapes_match(payload, mock_read_retry):
    async def scenario():
        guard, page = PageIdentityGuard(account(), exact_reply=True), Page([response(payload)])
        await guard.prepare(page)
        await guard.validate()
        assert guard.identity is True
        assert page.visits == ['https://www.douyin.com/user/self']
        page.route.assert_awaited_once()
        page.route_web_socket.assert_awaited_once()
        mock_read_retry.assert_not_awaited()
        await guard.close()
        page.close.assert_awaited_once()
        assert not any(page.listeners.values())
    asyncio.run(scenario())


def test_service_worker_is_bypassed_only_for_guarded_task_tab():
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([response({'user': USER})])
        page.evaluate.return_value = True
        await guard.prepare(page)
        await guard.validate()
        page.context.new_cdp_session.assert_awaited_once_with(page)
        assert page.cdp.send.await_args_list[-1].args == ('Network.setBypassServiceWorker', {'bypass': True})
        await guard.close()
        assert page.cdp.send.await_args_list[-1].args == ('Network.setBypassServiceWorker', {'bypass': False})
        page.cdp.detach.assert_awaited_once()
    asyncio.run(scenario())


@pytest.mark.parametrize('phase', ['prepare', 'validate'])
def test_service_worker_coverage_failure_blocks_write(phase):
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([response({'user': USER})])
        if phase == 'validate':
            await guard.prepare(page)
        page.cdp.send.side_effect = ConnectionError('closed')
        with pytest.raises(ValueError, match='service_worker_write_cannot_be_verified'):
            await (guard.prepare(page) if phase == 'prepare' else guard.validate())
        await guard.close()
    asyncio.run(scenario())


def test_own_profile_only_triggers_authoritative_self_check(mock_read_retry):
    async def scenario():
        public = response({'user': USER}, url=SELF.replace('/self/', '/other/'))
        guard, page = PageIdentityGuard(account()), Page([public, response({'data': {'user': USER}})])
        await guard.prepare(page)
        assert len(page.visits) == 2
        assert guard.responses_seen == 1 and guard.identity is True
        mock_read_retry.assert_not_awaited()
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('user', [
    dict(USER, uid='999'), dict(USER, sec_uid='other-user'), {'uid': '999'},
])
def test_real_identity_conflict_is_sticky(user, mock_read_retry):
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([response({'user': user})])
        with pytest.raises(ValueError, match='^browser_logged_in_identity_mismatch$'):
            await guard.prepare(page)
        await guard.consume(response({'user': USER}))
        assert guard.identity is False
        assert len(page.visits) == 1
        mock_read_retry.assert_not_awaited()
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('payload,reason', [
    ({'user': {'sec_uid': USER['sec_uid']}}, 'browser_identity_fields_missing'),
    ({'user': {'uid': USER['uid']}}, 'browser_identity_fields_missing'),
    ({'user': {'nickname': 'same nickname', 'unique_id': USER['uid']}}, 'browser_identity_fields_missing'),
    ({'status_code': 8}, 'browser_identity_response_rejected'),
])
def test_incomplete_or_refused_identity_never_grants(payload, reason):
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([response(payload)])
        with pytest.raises(ValueError, match='^' + reason + '$'):
            await guard.prepare(page)
        assert guard.identity is not True
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('result,reason', [
    (response({'user': USER}, status=403), 'browser_identity_response_http_error'),
    (response(error=RuntimeError('body unavailable')), 'browser_identity_response_unreadable'),
])
def test_http_and_body_failures_are_distinct(result, reason):
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([result])
        with pytest.raises(ValueError, match='^' + reason + '$'):
            await guard.prepare(page)
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('url,method', [
    (SELF.replace('/self/', '/other/'), 'GET'),
    (SELF.replace('www.douyin.com', 'douyin.com.example.org'), 'GET'),
    (SELF.replace('https:', 'http:'), 'GET'), (SELF, 'POST'),
])
def test_public_or_wrong_origin_response_is_not_login_evidence(url, method, mock_read_retry):
    # Even a helper return body cannot grant; only a matching HTTP response can.
    mock_read_retry.return_value = {'user': USER}
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([response({'user': USER}, url=url, method=method)])
        with pytest.raises(ValueError, match='^browser_identity_response_missing$'):
            await guard.prepare(page)
        assert len(page.visits) == 2 and guard.responses_seen == 0
        mock_read_retry.assert_awaited_once()
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('initial', [None, response(error=RuntimeError('navigation interrupted body'))])
def test_one_read_retry_recovers_missing_or_unreadable_self_response(initial, mock_read_retry):
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([initial])
        async def retry(actual_page, url):
            assert actual_page is page
            assert '/aweme/v1/web/user/profile/self/' in url
            page.emit(response({'data': {'user_info': USER}}))
        mock_read_retry.side_effect = retry
        await guard.prepare(page)
        await guard.validate()
        assert guard.identity is True and guard.read_retried
        mock_read_retry.assert_awaited_once()
        evidence = guard.diagnostic_evidence()[0]
        for secret in (*USER.values(), 'secret-cookie', 'secret-signature', 'a_bogus'):
            assert secret not in evidence
        info = json.loads(evidence.split(':', 1)[1])
        assert info['identity_fields'] == ['sec_uid', 'uid']
        await guard.close()
    asyncio.run(scenario())


def test_login_redirect_stops_without_read_retry(mock_read_retry):
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page()
        async def redirected(*_args, **_kwargs):
            page.url = 'https://www.douyin.com/login'
        page.goto = redirected
        with pytest.raises(ValueError, match='^browser_login_required$'):
            await guard.prepare(page)
        mock_read_retry.assert_not_awaited()
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('guest', [False, True])
def test_xhs_current_user_and_guest(guest):
    async def scenario():
        guard = PageIdentityGuard(account('xhs'))
        page = Page([response({'success': True, 'data': {'user_id': USER['sec_uid'], 'guest': guest}},
                              url='https://edith.xiaohongshu.com/api/sns/web/v2/user/me')])
        if guest:
            with pytest.raises(ValueError, match='^browser_login_required$'):
                await guard.prepare(page)
        else:
            await guard.prepare(page)
            assert guard.identity is True
        await guard.close()
    asyncio.run(scenario())


def test_session_switch_and_late_identity_mismatch_still_block():
    async def scenario():
        guard, page = PageIdentityGuard(account()), Page([response({'user': USER})])
        await guard.prepare(page)
        page.context.cookies.return_value = [{'name': 'sessionid', 'domain': '.douyin.com', 'value': 'other'}]
        with pytest.raises(ValueError, match='browser_account_changed_before_submit'):
            await guard.validate()
        page.emit(response({'user': dict(USER, uid='999')}))
        with pytest.raises(ValueError, match='browser_logged_in_identity_mismatch'):
            await guard.validate()
        await guard.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('callback_result', [False, True])
def test_adapter_retains_identity_diagnostics_and_never_submits_on_failure(monkeypatch, callback_result):
    # Existing writers can either raise or return an outcome from prepare_page.
    async def fake_writer(*_args, **kwargs):
        try:
            await kwargs['prepare_page'](Page([response({'user': dict(USER, uid='999')})]))
        except ValueError as exc:
            if not callback_result:
                raise
            kwargs['on_outcome'](WriteOutcome(WriteState.NOT_SUBMITTED, 'douyin',
                'comments.reply_exact', 'browser', reason=str(exc), evidence=('existing-evidence',)))
            return False, str(exc)
        pytest.fail('identity conflict allowed writer to continue')
    monkeypatch.setattr('app.browser.fetcher.post_comment_browser', fake_writer)
    adapter = BrowserInteractionAdapter(account(), SimpleNamespace(), manager=object(),
                                        identity=SimpleNamespace(account_id=7, platform='douyin'))
    before_submit = Mock()
    result = asyncio.run(adapter.execute(InteractionRequest('douyin', 7, 'comments.reply_exact', 'browser',
        comment=CommentRef('douyin', 'work', 'target'), text='fixture'), before_submit=before_submit))
    before_submit.assert_not_called()
    assert result.state == WriteState.NOT_SUBMITTED and result.submission_state == 'not_submitted'
    assert not result.allows_fallback
    assert result.reason == 'browser_logged_in_identity_mismatch'
    assert any(e.startswith('browser_identity_check:') for e in result.evidence)
    if callback_result:
        assert result.evidence[0] == 'existing-evidence'
