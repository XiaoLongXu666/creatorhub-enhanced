"""Read-only confirmation for an already submitted XHS message; never resends."""
import asyncio
from dataclasses import replace

from ..platforms.interaction import WriteState


async def confirm_message(result, *, page, sender_uid, request):
    client_id = dict(result.related_ids).get('client_message_id', '')
    if not (result.result_id or client_id):
        return result
    # Native HTTP/ACK fields can disagree with storage. A durably bound client
    # message ID permits a read-only check even after rejection/timeout. Only
    # the exact server record can resolve that contradiction; never resend.
    if result.state != WriteState.SUBMITTED and not (
            client_id and result.state in {WriteState.UNCERTAIN, WriteState.REJECTED}):
        return result
    cid = dict(result.related_ids).get('conversation_id', '')
    if not cid or not sender_uid or sender_uid == request.user.uid:
        return result
    try:
        from .xhs_im import fetch_history_in_page
        for attempt in range(3):
            data, error = await asyncio.wait_for(fetch_history_in_page(
                page, cid, peer_uid=request.user.uid, self_uid=sender_uid), timeout=4)
            matches = [m for m in data.get('messages', []) if (
                m.get('server_msg_id') == result.result_id if result.result_id else
                (m.get('raw') or {}).get('uuid') == client_id)]
            if not error and len(matches) == 1:
                m = matches[0]
                if (m.get('sender_uid') == sender_uid and m.get('receiver_uid') == request.user.uid
                        and not m.get('group_chat') and m.get('text') == request.text
                        and m.get('server_msg_id')
                        and (not client_id or (
                            (m.get('raw') or {}).get('uuid') == client_id
                            # The shared reader can fall back to uuid/store_id.
                            # Confirmation needs the real server ID, not that fallback.
                            and (m.get('raw') or {}).get('id') == m['server_msg_id']))):
                    related = dict(result.related_ids)
                    if related.get('conversation_state') == 'absent_before_send':
                        related['conversation_state'] = 'created'
                    evidence = result.evidence
                    if result.state != WriteState.SUBMITTED:
                        evidence += ('prior_native_result:' + result.state.value + ':' + result.reason,)
                    return replace(result, state=WriteState.CONFIRMED, reason='', error_category='',
                        result_id=m['server_msg_id'],
                        related_ids=tuple(related.items()),
                        evidence=evidence + (
                            'native_client_id_and_exact_peer_history' if client_id else
                            'native_ack_id_and_exact_peer_history',))
                break  # contradictory evidence is not an eventually consistent miss
            if matches or error:
                break
            if attempt < 2:
                await asyncio.sleep(0.5)  # read-only reconciliation, never resubmit
    except Exception:
        pass
    return replace(result, evidence=result.evidence + ('xhs_history_not_confirmed',))
