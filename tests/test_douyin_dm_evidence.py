"""ACKs alone never imply delivery; history must match every bound identity."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.browser import douyin_im_pb as pb
from app.browser.douyin_dm_evidence import message_id_hint, confirm_native_message, classify_native_send
from app.platforms.interaction import WriteOutcome, WriteState


def ack(mid=123):
    receipt = pb._enc_v(1, mid)
    return (pb._enc_v(1, 100) + pb._enc_ld(4, b'OK')
            + pb._enc_ld(6, pb._enc_ld(100, receipt)))


def test_ack_extracts_lookup_hint_not_success():
    assert message_id_hint(ack()) == '123'
    assert message_id_hint(ack(0)) == ''
    assert message_id_hint(b'{"cmd":100,"status_code":0}') == ''
    assert message_id_hint(b'{"cmd":301,"status_code":0,"body":{"send_message_body":{"server_message_id":"123"}}}') == ''
    assert message_id_hint(b'') == ''


def status_ack(code, check=0, client='client-1'):
    receipt = pb._enc_v(3, code) + pb._enc_v(5, check) + pb._enc_ld(4, client.encode())
    return pb._enc_v(1, 100) + pb._enc_ld(4, b'OK') + pb._enc_ld(6, pb._enc_ld(100, receipt))


@pytest.mark.parametrize('code', range(1, 8))
def test_http_200_ok_envelope_with_business_rejection_is_not_acceptance(code):
    state, reason, mid, evidence = classify_native_send(status_ack(code, 2), 'client-1')
    assert state == WriteState.REJECTED and reason.startswith('platform_refused:')
    assert 'check_code=2' in reason and mid == '' and evidence
    assert message_id_hint(status_ack(code, 2)) == ''


def test_unknown_or_conflicting_ack_never_confirms():
    assert classify_native_send(status_ack(0), 'another-client')[0] == WriteState.UNCERTAIN
    assert classify_native_send(status_ack(99), 'client-1')[0] == WriteState.UNCERTAIN
    assert classify_native_send(b'{"cmd":100,"status_code":0}', 'client-1')[0] == WriteState.UNCERTAIN
    assert classify_native_send(status_ack(0), 'client-1')[0] == WriteState.SUBMITTED


def run(monkeypatch, *, field=None, value=None, error='', mid='123'):
    from app.browser import account_hub
    message = dict(server_msg_id='123', conv_id='0:1:100:200', sender_uid='100', text='hello')
    data = dict(self_uid='100', messages=[message])
    if field == 'self_uid':
        data[field] = value
    elif field:
        message[field] = value
    read = AsyncMock(return_value=(data, error))
    monkeypatch.setattr(account_hub, 'fetch_dm_history', read)
    result = WriteOutcome(WriteState.SUBMITTED, 'douyin', 'dm.send_first', 'browser',
        result_id=mid, reason='accepted_not_confirmed', evidence=('native_message_ack',),
        related_ids=(('conversation_id', '0:1:100:200'), ('conversation_short_id', '456')))
    request = SimpleNamespace(user=SimpleNamespace(uid='200'), text='hello')
    out = asyncio.run(confirm_native_message(result, mgr=object(), identity=object(),
                     sender_uid='100', request=request))
    return out, read


def test_matching_platform_history_confirms_native_message(monkeypatch):
    result, read = run(monkeypatch)
    assert result.state == WriteState.CONFIRMED
    assert result.result_id == '123' and result.error_category == '' and result.reason == ''
    assert not result.allows_fallback
    read.assert_awaited_once()
    assert read.call_args.kwargs['debug'] is False


@pytest.mark.parametrize('field,value', [('server_msg_id', '124'), ('conv_id', '0:1:100:201'),
    ('sender_uid', '200'), ('text', 'other'), ('self_uid', '201')])
def test_mismatched_history_keeps_non_retryable_submission(monkeypatch, field, value):
    result, _ = run(monkeypatch, field=field, value=value)
    assert result.state == WriteState.SUBMITTED and not result.allows_fallback


def test_history_error_or_missing_ack_id_never_confirms(monkeypatch):
    result, _ = run(monkeypatch, error='read failed')
    assert result.state == WriteState.SUBMITTED
    result, read = run(monkeypatch, mid='')
    assert result.state == WriteState.SUBMITTED
    read.assert_not_awaited()
