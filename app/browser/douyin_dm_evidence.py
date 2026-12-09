"""Confirm native webpage sends with existing read-only conversation history."""
import asyncio
from dataclasses import replace
import json

from ..platforms.interaction import WriteState
from . import douyin_im_pb as pb


SEND_REJECTIONS = {
    1: 'USER_NOT_IN_CONVERSATION', 2: 'CHECK_CONV_NOT_PASS',
    3: 'CHECK_MSG_NOT_PASS', 4: 'CHECK_MSG_NOT_PASS_BUT_SELF_VISIBLE',
    5: 'USER_HAS_BEEN_BLOCKED', 6: 'CHECK_SUB_CONV_STATUS_ERROR',
    7: 'CHECK_CONVERSATION_NOT_FOUND',
}


def native_send_receipt(raw):
    """Decode the native SDK's SendMessageResponseBody, not just its envelope.

    Schema verified against the deployed Douyin pcim SDK on 2026-11-08:
    fields 1/3/4/5 are server ID/status/client ID/check code. Status 4 is
    self-visible only and must never be reported as delivered to the peer.
    """
    try:
        status = pb.parse_send_response(raw)
        if not status.get('ok') or status.get('cmd') != 100:
            return {}
        if raw.lstrip().startswith(b'{'):
            body = json.loads(raw).get('body', {}).get('send_message_body', {})
            if not isinstance(body, dict) or not body:
                return {}
            value, code = body.get('server_message_id'), body.get('status', 0)
            check, client = body.get('check_code', 0), body.get('client_message_id', '')
        else:
            envelope = pb._get_fields(raw)
            body = pb._get_fields(pb._first(envelope, 6, b''))
            receipt = pb._get_fields(pb._first(body, 100, b''))
            if not receipt or any(len(receipt.get(k, [])) > 1 for k in (1, 3, 4, 5)):
                return {}
            values = receipt.get(1, [])
            value = values[0] if len(values) == 1 else None
            code, check = pb._first(receipt, 3, 0), pb._first(receipt, 5, 0)
            client = pb._s(pb._first(receipt, 4, b''))
        if any(isinstance(v, bool) or not isinstance(v, (str, int)) for v in (code, check)):
            return {}
        mid = str(value) if not isinstance(value, bool) and isinstance(value, (str, int)) else ''
        mid = mid if mid.isascii() and mid.isdecimal() and int(mid) > 0 else ''
        return {'status': int(code), 'check_code': int(check), 'client_message_id': client,
                'message_id': mid}
    except (TypeError, ValueError, AttributeError, IndexError):
        return {}


def message_id_hint(raw):
    """An ACK ID is only a lookup hint, never delivery/storage confirmation."""
    receipt = native_send_receipt(raw)
    return receipt.get('message_id', '') if receipt.get('status') == 0 and receipt.get('check_code') == 0 else ''


def classify_native_send(raw, client_message_id):
    receipt = native_send_receipt(raw)
    if not receipt:
        return WriteState.UNCERTAIN, 'native_message_receipt_missing', '', ()
    code, check = receipt['status'], receipt['check_code']
    evidence = (f'native_message_status:{code}:check_code:{check}',)
    if receipt['client_message_id'] and receipt['client_message_id'] != client_message_id:
        return WriteState.UNCERTAIN, 'native_message_identity_conflict', '', evidence
    if code in SEND_REJECTIONS:
        return WriteState.REJECTED, f'platform_refused:{SEND_REJECTIONS[code]}:check_code={check}', '', evidence
    if code != 0 or check != 0:
        return WriteState.UNCERTAIN, 'native_message_status_unverified', '', evidence
    return WriteState.SUBMITTED, 'accepted_not_confirmed', receipt['message_id'], evidence


async def confirm_native_message(result, *, mgr, identity, sender_uid, request):
    """One bounded read; missing evidence keeps the original non-retryable ACK."""
    if (result.platform != 'douyin' or result.state != WriteState.SUBMITTED
            or not result.result_id):
        return result
    related = dict(result.related_ids)
    cid, short = related.get('conversation_id', ''), related.get('conversation_short_id', '')
    parts = cid.split(':')
    if (not short or len(parts) != 4 or parts[:2] != ['0', '1']
            or sender_uid == request.user.uid
            or set(parts[2:]) != {sender_uid, request.user.uid}):
        return result
    try:
        from .account_hub import fetch_dm_history
        data, error = await asyncio.wait_for(fetch_dm_history(
            mgr, identity, 'douyin', cid, short, peer_uid=request.user.uid,
            self_uid=sender_uid, debug=False), timeout=12)
        matches = [m for m in data.get('messages', [])
                   if str(m.get('server_msg_id', '')) == result.result_id]
        if not error and str(data.get('self_uid', '')) == sender_uid and len(matches) == 1:
            message = matches[0]
            if (message.get('conv_id') == cid and message.get('sender_uid') == sender_uid
                    and message.get('text') == request.text):
                return replace(result, state=WriteState.CONFIRMED, reason='', error_category='',
                    evidence=result.evidence + ('native_ack_id_and_conversation_history_identity_text',))
        detail = 'history_unavailable' if error else 'history_not_yet_confirmed'
    except Exception:
        # Do not log raw API exceptions (they may contain session data).
        detail = 'history_read_failed'
    return replace(result, evidence=result.evidence + (detail,))
