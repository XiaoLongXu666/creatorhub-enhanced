"""Normal webpage DM entry, bounded selectors, one native submission.

Only allow the webpage's own writes; never construct IM write requests.
Confirmation reuses the existing read-only conversation history reader.
Unknown transports or request schemas fail closed, including WebSocket writes.
"""
import asyncio
import json
import re
from urllib.parse import quote, urlsplit

from ..platforms.interaction import WriteOutcome, WriteState
from . import douyin_im_pb as pb
from .xhs_dm import send_xhs_dm_page, _DM_WRITE_PATHS, _payload_result


async def unique(page, selectors):
    for selector in selectors:
        loc = page.locator(selector)
        count = await loc.count()
        if count > 32:
            return None
        visible = [loc.nth(i) for i in range(count) if await loc.nth(i).is_visible()]
        if len(visible) > 1:
            return None
        if len(visible) == 1:
            return visible[0]
    return None


async def profile_dm_entry(page):
    for _ in range(32):
        for text in ('私信', '发消息', '发私信'):
            loc = page.get_by_text(text, exact=True)
            count = await loc.count()
            if count > 32:
                return None
            visible = [loc.nth(i) for i in range(count) if await loc.nth(i).is_visible()]
            if len(visible) > 1:
                return None
            if len(visible) == 1 and await visible[0].is_enabled():
                return visible[0]
        await page.wait_for_timeout(250)
    return None


async def send_browser_dm(mgr, identity, account, request, *, guard, before_submit, record_progress=None):
    r = request
    created = sent = attempted = False
    entry_authorized = False
    conversation_id = r.conversation_id
    conversation_short_id = getattr(r, 'conversation_short_id', '')
    conversation_state = 'unknown'
    client_message_id = ''
    final = None
    bootstrap_ready = False
    blocked = ''
    callbacks = set()
    authorized_requests = {}
    blocked_native_requests = set()
    page = None
    native_envelope = None
    if r.platform == 'xhs':
        from .xhs_native_dm import NativeDmEnvelope
        native_envelope = NativeDmEnvelope(account.sec_uid, r.user.uid if r.user else '', r.text)
    pattern = re.compile(r'https://(?:[A-Za-z0-9-]+\.)*(?:douyin|xiaohongshu)\.com/.*')

    def outcome(state, reason='', *, stage=None, result_id='', evidence=()):
        return WriteOutcome(state, r.platform, r.operation, 'browser', result_id=result_id,
            reason=reason, evidence=evidence + tuple(
                'native_request_blocked:' + item for item in sorted(blocked_native_requests)), related_ids=(
                ('user_uid', r.user.uid), ('user_sec_uid', r.user.sec_uid),
                ('conversation_id', conversation_id), ('conversation_state', conversation_state),
                ('conversation_short_id', conversation_short_id),
                ('client_message_id', client_message_id),
                ('stage', stage or ('message' if sent or attempted else 'conversation'))))

    def progress(stage):
        if record_progress:
            record_progress(outcome(WriteState.UNCERTAIN, 'browser_submission_in_progress', stage=stage))

    def same_peer(cid):
        parts = cid.split(':')
        return (len(parts) == 4 and parts[:2] == ['0', '1']
                and set(parts[2:]) == {str(account.uid), r.user.uid}
                and account.uid != r.user.uid)

    async def route_write(route):
        nonlocal created, sent, blocked, conversation_id, conversation_short_id, conversation_state, client_message_id
        req = route.request
        path = urlsplit(req.url).path.rstrip('/')
        host = urlsplit(req.url).hostname or ''
        if req.method != 'POST':
            return await route.continue_()
        is_dy = r.platform == 'douyin' and host == 'imapi.douyin.com'
        is_xhs = r.platform == 'xhs' and path.startswith('/api/im/')
        if (r.platform == 'douyin' and host == 'www.douyin.com'
                and path == '/aweme/v1/web/im/user/info'):
            return await route.continue_()  # native profile hydration, never a send
        if not is_dy and not is_xhs:
            # Unknown native write endpoints are not permission to send.
            return await route.abort()
        stage = ''
        try:
            if is_dy:
                env = pb._get_fields(req.post_data_buffer or b'')
                cmd = pb._first(env, 1)
                inner = pb._get_fields(pb._first(env, 8, b''))
                fields = pb._get_fields(pb._first(inner, cmd, b''))
                # Native read bootstrap can race the self-profile response.
                # It cannot send; require identity only for the writes below.
                if (cmd in {203, 301, 2043} or (cmd, path) in {
                        (2048, '/v1/message/get_user_message'),
                        (1001, '/v1/stranger/get_conversation_list'),
                        (610, '/v2/conversation/get_info_list')}):
                    return await route.continue_()
                await guard.validate()
                if cmd == 609 and path == '/v2/conversation/create':
                    participants = [str(x) for x in fields.get(2, [])]
                    if (r.conversation_id or not entry_authorized or created or sent or pb._first(fields, 1) != 1 or len(participants) != 2
                            or set(participants) != {account.uid, r.user.uid}):
                        raise ValueError('conversation_create_duplicate_or_identity_conflict')
                    stage = 'conversation'
                    created = True  # reserve BEFORE yielding, including concurrent SDK requests
                    await before_submit()
                    progress(stage)  # durable BEFORE allowing the webpage's create
                elif cmd == 100 and path == '/v1/message/send':
                    cid = pb._s(pb._first(fields, 1))
                    content = json.loads(pb._s(pb._first(fields, 4)))
                    if (sent or not attempted or not same_peer(cid) or pb._first(fields, 2) != 1
                            or content.get('text') != r.text
                            or (conversation_id and cid != conversation_id)
                            or (created and conversation_state != 'created')):
                        raise ValueError('message_duplicate_or_conversation_identity_conflict')
                    conversation_id = cid
                    conversation_short_id = str(pb._first(fields, 3) or '')
                    if not created:
                        conversation_state = 'existing'
                    client_message_id = pb._s(pb._first(fields, 8))
                    if not client_message_id:
                        raise ValueError('client_message_identity_missing')
                    stage = 'message'
                    sent = True  # reserve before an await can admit a duplicate
                    await before_submit()
                    progress(stage)
                else:
                    # Ancillary SDK traffic is not a send permission. Abort it
                    # without mistaking an unrelated request for failure of an
                    # already confirmed conversation or a pending message ACK.
                    if len(blocked_native_requests) < 16:
                        blocked_native_requests.add(f'{cmd}:{path}')
                    return await route.abort()
            else:
                await guard.validate()
                if path not in _DM_WRITE_PATHS:
                    # No verified standalone XHS create endpoint: never guess it.
                    if any(part in path for part in ('create', 'send', 'short_link')):
                        raise ValueError('web_conversation_creation_unverified')
                    return await route.abort()
                body = json.loads(req.post_data or '{}')
                encrypted = 'message' in body
                if encrypted:
                    if path != '/api/im/web/short_link/send_message':
                        raise ValueError('xhs_native_encrypted_endpoint_unverified')
                    message = native_envelope.take(body)
                    uid, text = message['receiver'], message['text']
                    client_message_id = message['client_id']
                else:
                    uid = str(body.get('receiver_id') or body.get('target_uid') or body.get('to_user_id') or '')
                    text = body.get('text') or body.get('content')
                if sent or not attempted or uid != r.user.uid or text != r.text:
                    raise ValueError('message_duplicate_or_target_identity_conflict')
                cid = str(body.get('conversation_id') or conversation_id or (uid if encrypted else ''))
                if r.conversation_id and cid != r.conversation_id:
                    raise ValueError('existing_conversation_identity_conflict')
                conversation_id = cid
                # A known peer is not proof that a new conversation was created.
                if conversation_state != 'existing':
                    conversation_state = 'absent_before_send'
                stage = 'message'
                sent = True
                await before_submit()
                progress(stage)
            authorized_requests[req] = stage
            return await route.continue_()
        except Exception as exc:
            blocked = str(exc) if isinstance(exc, ValueError) else 'web_dm_request_could_not_be_verified'
            await route.abort()

    async def consume(response):
        nonlocal final, conversation_id, conversation_short_id, conversation_state, bootstrap_ready
        stage = authorized_requests.get(response.request)
        if not stage:
            # A rendered profile button can precede IM SDK initialization.
            # Observe a successful native read, never manufacture a bootstrap
            # request or repeat a click that might create a conversation.
            if (r.platform == 'douyin' and response.status == 200
                    and urlsplit(response.url).hostname == 'imapi.douyin.com'
                    and urlsplit(response.url).path.rstrip('/') == '/v1/message/get_message_by_init'):
                try:
                    status = pb.parse_send_response(await response.body())
                    bootstrap_ready = bootstrap_ready or bool(status.get('ok') and status.get('cmd') == 2043)
                except Exception:
                    pass
            return
        try:
            if response.status >= 400:
                final = outcome(WriteState.UNCERTAIN, f'http_{response.status}', stage=stage)
                return
            if r.platform == 'douyin':
                raw = await response.body()
                data = pb.parse_create_conversation_response(raw) if stage == 'conversation' else pb.parse_send_response(raw)
                if data.get('error_code') and data.get('cmd') == (609 if stage == 'conversation' else 100):
                    final = outcome(WriteState.REJECTED, 'platform_refused:' + str(data.get('msg') or data['error_code']),
                                    stage=stage, evidence=('native_business_rejection',))
                elif stage == 'conversation' and data.get('ok'):
                    cid = str(data['conversation']['conv_id'])
                    if not same_peer(cid) or (conversation_id and cid != conversation_id):
                        final = outcome(WriteState.UNCERTAIN, 'created_conversation_identity_conflict', stage=stage)
                    else:
                        conversation_id, conversation_state = cid, 'created'
                        conversation_short_id = str(data['conversation'].get('conv_short_id') or '')
                        progress('conversation')
                elif stage == 'message' and data.get('ok') and data.get('cmd') == 100:
                    from .douyin_dm_evidence import classify_native_send
                    state, reason, mid, evidence = classify_native_send(raw, client_message_id)
                    final = outcome(state, reason, result_id=mid,
                                    evidence=('native_message_ack',) + evidence)
            else:
                data = await response.json()
                if client_message_id:
                    from .xhs_native_dm import native_ack
                    state, mid, reason = await native_ack(data, native_envelope, client_message_id)
                    final = outcome(WriteState(state), reason, result_id=mid,
                        evidence=('native_plaintext_ciphertext_binding', 'native_http_response')
                                 + native_envelope.ack_evidence)
                    return
                status = _payload_result(data)
                if status == 'rejected':
                    final = outcome(WriteState.REJECTED, 'platform_refused:' + str(data.get('msg') or data.get('message') or data.get('code'))[:200], evidence=('native_business_rejection',))
                elif status == 'accepted':
                    # HTTP/business acceptance is not proof of delivery or storage.
                    value = data.get('data') or {}
                    cid = str(value.get('conversation_id') or '') if isinstance(value, dict) else ''
                    mid = str(value.get('message_id') or '') if isinstance(value, dict) else ''
                    uid = str(value.get('receiver_id') or '') if isinstance(value, dict) else ''
                    if cid and (not conversation_id or conversation_id == cid):
                        conversation_id = cid
                    if mid and cid and uid == r.user.uid and conversation_id == cid:
                        final = outcome(WriteState.SUBMITTED, 'accepted_not_confirmed', result_id=mid,
                                        evidence=('native_message_id_and_recipient',))
                    else:
                        final = outcome(WriteState.SUBMITTED, 'accepted_not_confirmed',
                                        evidence=('native_message_ack',))
        except Exception:
            final = outcome(WriteState.UNCERTAIN, 'native_response_unreadable', stage=stage)

    def response(value):
        task = asyncio.create_task(consume(value))
        callbacks.add(task); task.add_done_callback(callbacks.discard)

    async def mark_message():
        nonlocal attempted
        await before_submit()
        attempted = True
        progress('message')

    try:
        if not r.user or not r.user.uid or (r.platform == 'douyin' and
                (not r.user.uid.isascii() or not r.user.uid.isdecimal() or not account.uid.isdecimal()
                 or not r.user.sec_uid or account.uid == r.user.uid)):
            return outcome(WriteState.NOT_SUBMITTED, 'recipient_or_sender_identity_missing')
        if r.platform == 'xhs' and (not account.sec_uid or r.user.uid == account.sec_uid):
            return outcome(WriteState.NOT_SUBMITTED, 'recipient_or_sender_identity_missing_or_conflicting')
        async with mgr.visible_page(identity) as leased_page:
            # WebSocket routing has no unroute API; isolate it in a temporary tab.
            page = await leased_page.context.new_page()
            if not hasattr(page, 'route_web_socket'):
                return outcome(WriteState.NOT_SUBMITTED, 'websocket_write_guard_unavailable')
            async def block_socket(socket):
                await socket.close()
            await page.route_web_socket('**/*', block_socket)
            await page.route(pattern, route_write)
            page.on('response', response)
            await guard.prepare(page)
            await guard.validate()
            if r.platform == 'xhs':
                from .xhs_im import CHAT_URL, resolve_conversation_in_page
                from .xhs_dm_target import chat_url
                await page.goto(CHAT_URL, wait_until='domcontentloaded', timeout=30000)
                conversation_state, conversation_id = await resolve_conversation_in_page(
                    page, r.user.uid, account.sec_uid, r.conversation_id)
            url = ('https://www.douyin.com/user/' + quote(r.user.sec_uid, safe='') if r.platform == 'douyin'
                   else chat_url(r.user.uid) if conversation_state == 'existing'
                   else 'https://www.xiaohongshu.com/user/profile/' + quote(r.user.uid, safe=''))
            await page.goto(url, wait_until='domcontentloaded', timeout=30000)
            await page.wait_for_timeout(1500)
            if urlsplit(page.url).path.rstrip('/') != urlsplit(url).path:
                return outcome(WriteState.NOT_SUBMITTED, 'profile_target_identity_mismatch')
            await guard.check_contact_restrictions()
            if r.platform == 'xhs':
                from .xhs_im import fetch_history_in_page
                history, error = await asyncio.wait_for(fetch_history_in_page(
                    page, r.user.uid, peer_uid=r.user.uid, self_uid=account.sec_uid), timeout=12)
                if error:
                    return outcome(WriteState.NOT_SUBMITTED, 'xhs_prior_history_unavailable')
                if any(m.get('sender_uid') == account.sec_uid and m.get('receiver_uid') == r.user.uid
                       and m.get('text') == r.text for m in history.get('messages', [])):
                    return outcome(WriteState.NOT_SUBMITTED, 'xhs_prior_matching_message_reconcile_first')
                _, error = await send_xhs_dm_page(mgr, page, r.text, target_uid=r.user.uid,
                    on_submit=mark_message, strict=True, native_envelope=native_envelope)
                if error.endswith(':request_aborted') and not sent:
                    # Both route guards and the socket guard were installed
                    # before navigation. A rejected request never left this tab.
                    return outcome(WriteState.NOT_SUBMITTED, error,
                                   evidence=('native_dm_request_aborted_before_dispatch',))
            else:
                entry = await profile_dm_entry(page) if not r.conversation_id else None
                if entry is None and not r.conversation_id:
                    return outcome(WriteState.NOT_SUBMITTED, 'web_dm_entry_unavailable')
                for _ in range(48):
                    if bootstrap_ready:
                        break
                    await page.wait_for_timeout(250)
                if not bootstrap_ready:
                    return outcome(WriteState.NOT_SUBMITTED, 'web_dm_bootstrap_unavailable')
                await guard.validate()
                if r.conversation_id:
                    if not same_peer(r.conversation_id):
                        return outcome(WriteState.NOT_SUBMITTED, 'existing_conversation_identity_conflict')
                    from .douyin_dm_target import open_existing_conversation
                    await open_existing_conversation(page, r)
                    conversation_state = 'existing'
                else:
                    entry_authorized = True
                    await entry.click(timeout=4000)
                from .account_hub import _DM_INPUT, _DM_SEND
                editor = None
                for _ in range(48):
                    if final or blocked:
                        break
                    # A generic search input is not a message composer.
                    editor = await unique(page, [s for s in _DM_INPUT if s != 'input[type="text"]'])
                    if editor and (not created or conversation_state == 'created'):
                        break
                    await page.wait_for_timeout(250)
                if final:
                    return final
                if blocked:
                    raise ValueError(blocked)
                if created and conversation_state != 'created':
                    return outcome(WriteState.UNCERTAIN, 'conversation_creation_unconfirmed', stage='conversation')
                if editor is None:
                    return outcome(WriteState.UNCERTAIN if created else WriteState.NOT_SUBMITTED,
                                   'web_dm_editor_unavailable', stage='conversation')
                await guard.check_contact_restrictions()
                if not await editor.is_editable():
                    return outcome(WriteState.UNCERTAIN if created else WriteState.NOT_SUBMITTED,
                                   'web_dm_editor_unavailable', stage='conversation')
                await editor.fill(r.text)
                composer = page.locator('.messageMsgInputinputColumn').filter(has=editor)
                send = None
                if await composer.count() == 1 and await composer.is_visible():
                    for _ in range(32):
                        # Native SVG button: scoped to this editor, enabled
                        # appearance required. No Enter or first-icon fallback.
                        send = await unique(composer, [
                            '.e2e-send-msg-btn.messageMsgInputpublishRedBtn', *_DM_SEND])
                        if send is not None and await send.is_enabled():
                            break
                        await page.wait_for_timeout(250)
                if send is None or not await send.is_enabled():
                    return outcome(WriteState.UNCERTAIN if created else WriteState.NOT_SUBMITTED,
                                   'web_dm_send_entry_unavailable', stage='conversation')
                await mark_message()
                await send.click(timeout=5000)  # never Enter fallback, never repeat
                error = 'missing_message_confirmation'
            for _ in range(24):
                if final or blocked:
                    break
                await page.wait_for_timeout(250)
            if final:
                if r.platform == 'xhs':
                    from .xhs_dm_evidence import confirm_message
                    return await confirm_message(final, page=page, sender_uid=account.sec_uid, request=r)
                from .douyin_dm_evidence import confirm_native_message
                return await confirm_native_message(final, mgr=mgr, identity=identity,
                                                    sender_uid=account.uid, request=r)
            if r.platform == 'xhs' and blocked and not sent:
                return outcome(WriteState.NOT_SUBMITTED, blocked,
                               evidence=('native_dm_request_aborted_before_dispatch',))
            return outcome(WriteState.UNCERTAIN if sent or created or attempted else WriteState.NOT_SUBMITTED,
                           blocked or error)
    except Exception as exc:
        if r.platform == 'xhs':
            from .xhs_dm import _entry_error
            _entry_error(exc, 'executor')
        return outcome(WriteState.UNCERTAIN if sent or created or attempted else WriteState.NOT_SUBMITTED,
                       str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    finally:
        if native_envelope is not None:
            await native_envelope.close()
        if page:
            try:
                page.remove_listener('response', response)
                await page.unroute(pattern, route_write)
                await page.close()
            except Exception:
                pass
        for task in tuple(callbacks):
            task.cancel()
        if callbacks:
            await asyncio.gather(*tuple(callbacks), return_exceptions=True)
