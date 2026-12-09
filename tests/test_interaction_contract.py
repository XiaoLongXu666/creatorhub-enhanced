"""New contracts run against fakes only; no account/network/session construction."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Config
from app.platforms.interaction import (
    AdapterRegistry, CapabilityStatus, CapabilityVerification, CommentRef,
    InteractionRequest, OPERATIONS, PlatformAdapter, UserRef, WriteOutcome,
    WriteState, capability,
)
from app.platforms.interaction_adapters import (
    DouyinInteractionAdapter, InteractionUnavailable, XhsInteractionAdapter,
)
from app.transport_matrix import TRANSPORT_SPECS, build_transport_matrix, resolve_transport


def setup(platform='douyin', operation='comments.reply_exact', transport='api', verified=True):
    account = SimpleNamespace(id=7, platform=platform, uid='12345', identity_mode='legacy')
    cfg = Config()
    cfg.engine.douyin_write_mode = cfg.engine.douyin_read_mode = transport
    cfg.engine.xhs_comment_write_mode = cfg.engine.xhs_read_mode = transport
    grant = CapabilityVerification(platform, 7, operation, transport, 'fixture-only evidence',
                                   datetime.now(timezone.utc) + timedelta(hours=1))
    client = SimpleNamespace(post_comment=AsyncMock(return_value=(True, 'new-comment', '')),
                             send_dm=AsyncMock(return_value=(True, '')),
                             create_dm_conversation=AsyncMock(return_value=({'conv_id': 'conv', 'conv_short_id': '10', 'ticket': 'secret'}, '')),
                             fetch_profile=AsyncMock(return_value={'uid':'42','sec_uid':'sec'}),
                             fetch_dm_conversations=AsyncMock(return_value=([{'conv_id':'conv','conv_short_id':'10','ticket':'secret','peer_uid':'42','peer_sec_uid':'sec'}] if operation == 'dm.send_existing' else [])),
                             conversation_snapshot_complete=True, last_error='',
                             last_comment_response={'status_code':0,'comment':{'cid':'new-comment','aweme_id':'work','reply_id':'exact-comment'}},
                             fetch_all_comments=AsyncMock(return_value=[{'cid': 'c1'}]),
                             collect_note_comments=AsyncMock(return_value={'comments': []}),
                             resolve_user_identifier=AsyncMock(return_value=({'uid': '42', 'sec_uid': 'sec'}, '')),
                             user_info=AsyncMock(return_value={'basic_info': {}}))
    if platform == 'xhs':
        client.post_comment.return_value = {'comment': {'id': 'new-comment', 'note_id': 'work', 'target_comment_id': 'exact-comment'}}
    cls = DouyinInteractionAdapter if platform == 'douyin' else XhsInteractionAdapter
    adapter = cls(account, cfg, client=client, manager=object(),
                  identity=SimpleNamespace(account_id=7), verifications=[grant] if verified else [])
    request = InteractionRequest(platform, 7, operation, transport,
                                 comment=CommentRef(platform, 'work', 'exact-comment', 'parent', 'root'),
                                 user=UserRef(platform, uid='42', sec_uid='sec', display_id='handle'),
                                 text='fixture text', conversation_id='' if operation == 'dm.ensure_conversation' else 'conv', conversation_short_id='10', ticket='secret')
    return adapter, request, grant


def run(adapter, request):
    return asyncio.run(adapter.execute(request))


@pytest.mark.parametrize('platform', ['douyin', 'xhs', 'kuaishou', 'shipinhao'])
@pytest.mark.parametrize('operation', OPERATIONS)
def test_catalog_never_enables_unverified_capabilities(platform, operation):
    for transport in ('api', 'browser'):
        c = capability(platform, operation, transport)
        assert not c.enabled
        assert c.status != CapabilityStatus.VERIFIED


@pytest.mark.parametrize('platform', ['douyin', 'xhs'])
def test_unverified_does_not_call_existing_executor(platform):
    a, r, _ = setup(platform, verified=False)
    result = run(a, r)
    assert result.state == WriteState.NOT_SUBMITTED
    assert result.reason == 'account_capability_unverified'
    a.client.post_comment.assert_not_awaited()


@pytest.mark.parametrize('change', [dict(platform='xhs'), dict(account_id=8),
    dict(comment=CommentRef('xhs', 'work', 'cid')), dict(user=UserRef('xhs', uid='42'))])
def test_platform_and_account_mismatch(change):
    a, r, _ = setup()
    assert run(a, replace(r, **change)).state == WriteState.NOT_SUBMITTED
    a.client.post_comment.assert_not_awaited()


def test_constructor_rejects_wrong_account_or_browser_identity():
    a, _, _ = setup()
    with pytest.raises(ValueError, match='account_platform_mismatch'):
        XhsInteractionAdapter(a.account, a.cfg)
    with pytest.raises(ValueError, match='browser_identity_account_mismatch'):
        DouyinInteractionAdapter(a.account, a.cfg, identity=SimpleNamespace(account_id=8))


@pytest.mark.parametrize('comment', [None, CommentRef('douyin', '', 'c'), CommentRef('douyin', 'w', ''), CommentRef('douyin', 'w', '  ')])
def test_exact_reply_requires_real_target_id(comment):
    a, r, _ = setup()
    result = run(a, replace(r, comment=comment))
    assert result.state == WriteState.NOT_SUBMITTED
    a.client.post_comment.assert_not_awaited()


@pytest.mark.parametrize('platform', ['douyin', 'xhs'])
def test_exact_comment_id_forwarded_without_replacing_with_root_or_parent(platform):
    a, r, _ = setup(platform)
    result = run(a, r)
    assert result.state == WriteState.CONFIRMED and result.result_id == 'new-comment'
    kwargs = a.client.post_comment.await_args.kwargs
    assert kwargs['reply_comment_id' if platform == 'douyin' else 'target_comment_id'] == 'exact-comment'
    assert not result.allows_fallback


@pytest.mark.parametrize('operation', ['dm.send_first', 'dm.ensure_conversation', 'users.resolve'])
def test_incomplete_identity_rejected(operation):
    transport = 'browser' if operation == 'dm.send_first' else 'api'
    platform = 'xhs' if operation == 'dm.send_first' else 'douyin'
    a, r, _ = setup(platform, operation=operation, transport=transport)
    r = replace(r, user=UserRef(platform, display_id='42')) if operation != 'users.resolve' else replace(r, user=UserRef(platform, uid='42'))
    if operation == 'users.resolve':
        with pytest.raises(InteractionUnavailable, match='incomplete_user_identity'):
            asyncio.run(a.read(r))
    else:
        assert run(a, r).reason == 'incomplete_user_identity'
    a.client.create_dm_conversation.assert_not_awaited()


@pytest.mark.parametrize('error,expected', [('write_uncertain:lost response', WriteState.UNCERTAIN),
    ('timeout', WriteState.UNCERTAIN), ('', WriteState.UNCERTAIN), ('api_rejected:code=403', WriteState.REJECTED)])
def test_legacy_errors_never_trigger_fallback(error, expected):
    a, r, _ = setup()
    a.client.last_comment_response = None
    a.client.post_comment.return_value = (False, '', error)
    result = run(a, r)
    assert result.state == expected and not result.allows_fallback
    assert result.requires_reconciliation == (expected == WriteState.UNCERTAIN)
    assert a.client.post_comment.await_count == 1


def test_uncertain_marker_takes_precedence_over_legacy_success():
    a, r, _ = setup()
    a.client.last_comment_response = None
    a.client.post_comment.return_value = (True, 'id', 'write_uncertain:ambiguous')
    assert run(a, r).state == WriteState.UNCERTAIN


def test_timeout_after_invocation_is_uncertain_and_does_not_expose_secrets():
    a, r, _ = setup()
    a.client.post_comment.side_effect = TimeoutError('ticket=secret')
    result = run(a, r)
    assert result.state == WriteState.UNCERTAIN
    assert 'secret' not in repr(result) and 'secret' not in repr(r)
    assert a.client.post_comment.await_count == 1


@pytest.mark.parametrize('mode', ['hybrid', 'manual', 'unknown'])
def test_no_implicit_transport_selection(mode):
    a, r, _ = setup()
    a.cfg.engine.douyin_write_mode = mode
    assert run(a, r).reason == 'explicit_single_transport_required'
    a.client.post_comment.assert_not_awaited()


def test_explicit_requested_transport_must_match_config():
    a, r, _ = setup()
    assert run(a, replace(r, transport='browser')).state == WriteState.NOT_SUBMITTED
    a.client.post_comment.assert_not_awaited()


def test_native_xhs_never_silently_switches_api_to_browser():
    a, r, _ = setup('xhs')
    a.account.identity_mode = 'native'
    assert run(a, r).reason == 'native_account_requires_explicit_browser'
    a.client.post_comment.assert_not_awaited()


@pytest.mark.parametrize('mutation', [dict(account_id=8), dict(platform='xhs'), dict(operation='dm.send_existing'),
    dict(transport='browser'), dict(evidence=''), dict(expires_at=datetime(2000,1,1,tzinfo=timezone.utc)),
    dict(expires_at=datetime(2100,1,1))])
def test_verification_is_scoped_and_expires(mutation):
    a, r, grant = setup()
    a.verifications = (replace(grant, **mutation),)
    assert run(a, r).state == WriteState.NOT_SUBMITTED
    a.client.post_comment.assert_not_awaited()


def test_exact_browser_reply_stays_disabled_without_verification():
    a, r, _ = setup(transport='browser', verified=False)
    assert run(a, r).state == WriteState.NOT_SUBMITTED
    assert capability('douyin', r.operation, 'browser').status == CapabilityStatus.IMPLEMENTED


def test_no_implementation_cannot_be_granted():
    a, r, _ = setup('xhs', 'dm.ensure_conversation', 'browser')
    assert run(a, r).state == WriteState.NOT_SUBMITTED
    assert capability('xhs', r.operation, 'browser').status == CapabilityStatus.NOT_IMPLEMENTED


def test_creation_does_not_implicitly_send_first_dm():
    a, r, _ = setup(operation='dm.ensure_conversation')
    result = run(a, r)
    assert result.ok and result.result_id == 'conv'
    a.client.create_dm_conversation.assert_awaited_once_with('42', '12345', target_sec_uid='sec')
    a.client.send_dm.assert_not_awaited()


def test_existing_dm_needs_complete_conversation():
    a, r, _ = setup(operation='dm.send_existing')
    assert run(a, replace(r, ticket='')).state == WriteState.NOT_SUBMITTED
    a.client.send_dm.assert_not_awaited()
    assert run(a, r).state == WriteState.SUBMITTED
    a.client.send_dm.assert_awaited_once_with('conv', '10', 'secret', 'fixture text')


def test_xhs_missing_response_confirmation_stays_uncertain():
    a, r, _ = setup('xhs')
    a.client.post_comment.return_value = {}
    assert run(a, r).state == WriteState.UNCERTAIN


def test_xhs_browser_reply_disables_text_fallback(monkeypatch):
    a, r, _ = setup('xhs', transport='browser')
    async def fake(*args, **kwargs):
        assert kwargs['target_comment_id'] == 'exact-comment'
        assert kwargs['target_text'] == ''
        kwargs['on_submit']()
        return SimpleNamespace(status='failed', result='', error='lost response')
    executor = AsyncMock(side_effect=fake)
    monkeypatch.setattr('app.platforms.xhs.browser_writes.comment_xhs_browser', executor)
    assert run(a, r).state == WriteState.UNCERTAIN
    assert executor.await_count == 1


@pytest.mark.parametrize('platform', ['douyin', 'xhs'])
def test_read_adapters_use_existing_client(platform):
    a, r, _ = setup(platform, 'comments.read')
    result = asyncio.run(a.read(r))
    assert result is not None
    method = a.client.fetch_all_comments if platform == 'douyin' else a.client.collect_note_comments
    assert method.await_count == 1


def test_user_resolution_does_not_treat_display_number_as_uid():
    a, r, _ = setup(operation='users.resolve')
    result = asyncio.run(a.read(replace(r, user=UserRef('douyin', display_id='123'))))
    a.client.resolve_user_identifier.assert_awaited_once_with('123')
    assert isinstance(result, UserRef) and result.uid == '42'


def test_registry_account_isolation_and_duplicate_protection():
    a, _, _ = setup()
    registry = AdapterRegistry()
    assert isinstance(a, PlatformAdapter)
    registry.register(a)
    assert registry.get('douyin', 7) is a
    with pytest.raises(KeyError): registry.get('douyin', 8)
    with pytest.raises(KeyError): registry.get('xhs', 7)
    with pytest.raises(ValueError): registry.register(a)


@pytest.mark.parametrize('state', list(WriteState))
def test_all_write_states_remain_distinct(state):
    value = WriteOutcome(state, 'douyin', 'comments.reply_exact', 'api', evidence=('fixture',))
    assert value.ok == (state == WriteState.CONFIRMED)
    assert not value.allows_fallback
    assert value.requires_reconciliation == (state in {WriteState.SUBMITTED, WriteState.UNCERTAIN})


def test_confirmed_requires_evidence():
    with pytest.raises(ValueError): WriteOutcome(WriteState.CONFIRMED, 'douyin', 'comments.reply_exact', 'api')


def test_legacy_transport_contract_unchanged_and_new_rows_opt_in():
    cfg = Config()
    cfg.engine.douyin_write_mode = 'hybrid'
    old = resolve_transport(cfg, 'douyin', 'comment_write')
    assert old['effective_mode'] == 'hybrid'
    assert old['fallback'] == 'browser_on_confirmed_failure'
    matrix = build_transport_matrix(cfg, [])
    assert len(matrix['rows']) == len(TRANSPORT_SPECS)
    expanded = build_transport_matrix(cfg, [], include_interactions=True)
    assert expanded['rows'][:len(TRANSPORT_SPECS)] == matrix['rows']
    assert len(expanded['rows']) == len(TRANSPORT_SPECS) + 5 * len(OPERATIONS)
    assert {r['platform'] for r in expanded['rows']} == {'douyin', 'xhs', 'kuaishou', 'shipinhao', 'tiktok'}
    assert all(not r['enabled'] and r['fallback'] == 'none' for r in expanded['rows'][len(TRANSPORT_SPECS):])


@pytest.mark.parametrize('platform,module,name', [
    ('douyin', 'app.browser.fetcher', 'fetch_comments'),
    ('xhs', 'app.browser.xhs_fetcher', 'fetch_xhs_comments')])
def test_browser_read_signature_compatibility(monkeypatch, platform, module, name):
    a, r, _ = setup(platform, 'comments.read', 'browser')
    import importlib
    original = getattr(importlib.import_module(module), name)
    from unittest.mock import create_autospec
    mock = create_autospec(original, return_value=([{'id': 'c'}], ''))
    monkeypatch.setattr(module + '.' + name, mock)
    assert asyncio.run(a.read(r)) == ([{'id': 'c'}], '')
    assert mock.await_args.kwargs['known_cids'] == set()


@pytest.mark.parametrize('platform', ['douyin', 'xhs'])
def test_first_dm_wraps_existing_function_once(monkeypatch, platform):
    a, r, _ = setup(platform, 'dm.send_first', 'browser')
    from app.browser.account_hub import send_dm
    from unittest.mock import create_autospec
    mock = create_autospec(send_dm, return_value=(False, 'write_uncertain:lost ack'))
    monkeypatch.setattr('app.browser.account_hub.send_dm', mock)
    result = run(a, r)
    if platform == 'douyin':
        assert result.state == WriteState.NOT_SUBMITTED
        mock.assert_not_awaited()
        return
    assert result.state == WriteState.UNCERTAIN and not result.allows_fallback
    assert mock.await_count == 1
    assert mock.await_args.kwargs['target_uid'] == '42'
    assert mock.await_args.kwargs['target_sec_uid'] == 'sec'
    a.client.send_dm.assert_not_awaited()


def test_xhs_explicit_rejection_vs_ambiguous_http_error():
    from app.platforms.xhs.responses import XhsApiError
    a, r, _ = setup('xhs')
    a.client.post_comment.side_effect = XhsApiError('secret', status_code=200, code=403,
                                                   payload={'success': False, 'code': 403})
    result = run(a, r)
    assert result.state == WriteState.REJECTED and 'secret' not in repr(result)
    a.client.post_comment.side_effect = XhsApiError('secret', category='network', status_code=500)
    assert run(a, r).state == WriteState.UNCERTAIN


def test_cancelled_legacy_write_is_not_retried():
    a, r, _ = setup()
    a.client.post_comment.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError): run(a, r)
    assert a.client.post_comment.await_count == 1


def test_missing_executor_is_not_submitted():
    a, r, _ = setup()
    del a.client.post_comment
    assert run(a, r).reason == 'executor_not_implemented'


def test_registry_changes_do_not_grant_another_account_verification():
    a, r, grant = setup()
    a.account.id = 8
    assert run(a, r).reason == 'account_binding_changed'
    a.client.post_comment.assert_not_awaited()


def test_reconciliation_unimplemented_never_calls_a_write():
    a, r, _ = setup(operation='writes.reconcile')
    assert run(a, r).state == WriteState.NOT_SUBMITTED
    a.client.post_comment.assert_not_awaited()
    a.client.send_dm.assert_not_awaited()
