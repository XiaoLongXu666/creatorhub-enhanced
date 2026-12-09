"""Thin opt-in wrappers; legacy engine routes do not import this module.

Clients/managers must be supplied by the existing account environment owner.
No client/session/profile is created here. No retries or transport fallback.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .interaction import (InteractionRequest, UserRef, WriteOutcome, WriteState,
                          WRITE_OPERATIONS)
from .xhs.responses import XhsApiError
from ..transport_matrix import resolve_transport


class InteractionUnavailable(ValueError):
    pass


class LegacyInteractionAdapter:
    platform = ""

    def __init__(self, account: Any, cfg: Any, *, client: Any = None,
                 manager: Any = None, identity: Any = None, verifications=()):
        if account.platform != self.platform or not account.id:
            raise ValueError("account_platform_mismatch")
        if identity is not None and identity.account_id != account.id:
            raise ValueError("browser_identity_account_mismatch")
        self.account, self.account_id, self.cfg = account, account.id, cfg
        self.client, self.manager, self.identity = client, manager, identity
        self.verifications = tuple(verifications)

    def _guard(self, r: InteractionRequest) -> None:
        if (r.platform, r.account_id) != (self.platform, self.account_id):
            raise InteractionUnavailable("account_platform_mismatch")
        if (self.account.platform, self.account.id) != (self.platform, self.account_id):
            raise InteractionUnavailable("account_binding_changed")
        if ((r.comment and r.comment.platform != self.platform)
                or (r.user and r.user.platform != self.platform)):
            raise InteractionUnavailable("target_platform_mismatch")
        if r.transport not in {"api", "browser"}:
            raise InteractionUnavailable("explicit_single_transport_required")
        self._check_transport(r)
        if r.operation.startswith('comments.'):
            if not r.comment or not r.comment.work_id.strip():
                raise InteractionUnavailable("missing_work_id")
            if r.operation == 'comments.reply_exact' and not r.comment.comment_id.strip():
                raise InteractionUnavailable("missing_comment_id")
        if r.operation in {'comments.reply_exact', 'dm.send_existing', 'dm.send_first'} and not r.text.strip():
            raise InteractionUnavailable("empty_content")
        if r.operation in {'users.resolve', 'dm.ensure_conversation', 'dm.send_first'}:
            if not r.user:
                raise InteractionUnavailable("missing_user_identity")
            if r.operation == 'users.resolve':
                valid = (r.user.sec_uid or r.user.display_id or r.user.profile_url) if self.platform == 'douyin' else r.user.uid
            else:
                valid = r.user.uid.isdecimal() if self.platform == 'douyin' and r.transport == 'api' else (r.user.sec_uid if self.platform == 'douyin' else r.user.uid)
            if not valid or not str(valid).strip():
                raise InteractionUnavailable("incomplete_user_identity")
        if r.operation == 'dm.ensure_conversation':
            own_uid = str(getattr(self.account, 'uid', '') or '')
            if not own_uid.isdecimal() or own_uid == r.user.uid:
                raise InteractionUnavailable("invalid_self_uid")
        if r.operation == 'dm.send_existing' and not all(x.strip() for x in (r.conversation_id, r.conversation_short_id, r.ticket)):
            raise InteractionUnavailable("incomplete_conversation_identity")
        if r.transport == 'api' and self.client is None:
            raise InteractionUnavailable("missing_account_client")
        if r.transport == 'browser':
            if (self.manager is None or self.identity is None or self.identity.account_id != self.account_id
                    or getattr(self.identity, "platform", self.platform) != self.platform):
                raise InteractionUnavailable("missing_or_mismatched_browser_identity")

    def _check_transport(self, r: InteractionRequest) -> None:
        route = resolve_transport(self.cfg, self.platform, r.operation, self.account,
                                  verifications=self.verifications, explicit_transport=getattr(self, "explicit_transport", None))
        if route['effective_mode'] != r.transport:
            raise InteractionUnavailable(route['reason'] or "configured_transport_mismatch")

    async def read(self, r: InteractionRequest) -> Any:
        self._guard(r)
        if r.operation not in {'comments.read', 'users.resolve'}:
            raise InteractionUnavailable("not_a_read_operation")
        if r.operation == 'users.resolve':
            if self.platform == 'douyin':
                data, error = await self.client.resolve_user_identifier(r.user.sec_uid or r.user.display_id or r.user.profile_url)
                if not data:
                    raise InteractionUnavailable(error or 'user_not_resolved')
                return UserRef(self.platform, uid=str(data.get('uid') or ''),
                               sec_uid=str(data.get('sec_uid') or ''),
                               display_id=str(data.get('unique_id') or data.get('short_id') or ''),
                               profile_url=r.user.profile_url)
            data = await self.client.user_info(r.user.uid)
            if not data:
                raise InteractionUnavailable('user_not_resolved')
            return UserRef(self.platform, uid=r.user.uid, profile_url=r.user.profile_url)
        if r.transport == 'api':
            if self.platform == 'douyin':
                return await self.client.fetch_all_comments(r.comment.work_id)
            return await self.client.collect_note_comments(r.comment.work_id, xsec_token=r.xsec_token)
        if self.platform == 'douyin':
            from ..browser.fetcher import fetch_comments
            return await fetch_comments(self.manager, self.identity, r.comment.work_id, known_cids=set())
        from ..browser.xhs_fetcher import fetch_xhs_comments
        return await fetch_xhs_comments(self.manager, self.identity, r.comment.work_id,
                                        known_cids=set(), xsec_token=r.xsec_token)

    async def _conversation(self, r):
        """A partial/local absence is UNKNOWN, never permission to create."""
        fetch = getattr(self.client, 'fetch_dm_conversations', None)
        if not callable(fetch):
            return 'unknown', None
        rows = await fetch()
        if getattr(self.client, 'last_error', '') or not isinstance(rows, list):
            return 'unknown', None
        matches = []
        for row in rows:
            uid, sec = str(row.get('peer_uid') or ''), str(row.get('peer_sec_uid') or '')
            by_id = bool(r.conversation_id and row.get('conv_id') == r.conversation_id)
            by_user = bool(r.user and (r.user.uid and uid == r.user.uid or r.user.sec_uid and sec == r.user.sec_uid))
            if by_id or by_user:
                if (r.user and (r.user.uid and uid != r.user.uid or r.user.sec_uid and sec != r.user.sec_uid)
                        or r.conversation_id and row.get('conv_id') != r.conversation_id):
                    return 'conflict', None
                matches.append(row)
        if len(matches) == 1:
            return 'existing', matches[0]
        if matches:
            return 'conflict', None
        return ('not_found' if getattr(self.client, 'conversation_snapshot_complete', False) else 'unknown'), None

    async def execute(self, r: InteractionRequest, *, before_submit=None) -> WriteOutcome:
        from .write_evidence import comment_outcome
        from dataclasses import replace
        def outcome(state, reason='', result_id='', evidence=(), **kwargs):
            return WriteOutcome(state, self.platform, r.operation, r.transport,
                                result_id, reason, tuple(evidence), **kwargs)
        try:
            self._guard(r)
            if r.operation not in WRITE_OPERATIONS:
                raise InteractionUnavailable('not_an_implemented_write_operation')
            if r.transport == 'api':
                method = {'comments.reply_exact': 'post_comment',
                          'dm.ensure_conversation': 'create_dm_conversation',
                          'dm.send_existing': 'send_dm'}.get(r.operation)
                if method is None or not callable(getattr(self.client, method, None)):
                    raise InteractionUnavailable('executor_not_implemented')
        except (InteractionUnavailable, KeyError) as exc:
            return outcome(WriteState.NOT_SUBMITTED, str(exc), error_category='preflight')

        submitted = False
        evidence_outcomes = []
        def on_submit():
            nonlocal submitted
            if before_submit is not None:
                before_submit()
            submitted = True
        try:
            if r.transport == 'browser':
                if r.operation == 'comments.reply_exact':
                    if self.platform == 'xhs':
                        from .xhs.browser_writes import comment_xhs_browser
                        value = await comment_xhs_browser(
                            self.manager, self.identity, r.comment.work_id, r.xsec_token,
                            r.text, target_comment_id=r.comment.comment_id, target_text='',
                            on_submit=on_submit, on_outcome=evidence_outcomes.append)
                    else:
                        from ..browser.fetcher import post_comment_browser
                        from types import SimpleNamespace
                        ok, error = await post_comment_browser(self.manager, self.identity,
                            r.comment.work_id, r.text, target_comment_id=r.comment.comment_id,
                            require_reply=True, on_submit=on_submit, on_outcome=evidence_outcomes.append)
                        value = SimpleNamespace(status='success' if ok else 'failed', error=error)
                    if evidence_outcomes:
                        return evidence_outcomes[-1]
                    return outcome(WriteState.UNCERTAIN if submitted or value.status in {'success', 'uncertain'}
                                   else WriteState.NOT_SUBMITTED, value.error or 'missing_reply_evidence')
                if r.operation == 'dm.send_first':
                    from ..browser.account_hub import send_dm
                    ok, error = await send_dm(self.manager, self.identity, self.platform,
                        target_uid=r.user.uid, target_sec_uid=r.user.sec_uid,
                        text=r.text, on_submit=on_submit)
                    if str(error).endswith('target_identity_mismatch:request_aborted'):
                        return outcome(WriteState.NOT_SUBMITTED, error)
                    if 'accepted_without_message_confirmation' in str(error):
                        return outcome(WriteState.SUBMITTED, 'accepted_not_delivered',
                                       evidence=('platform_business_acceptance',))
                    if str(error).startswith('api_rejected:'):
                        return outcome(WriteState.REJECTED, error, evidence=('platform_business_rejection',))
                    return outcome(WriteState.UNCERTAIN if submitted or ok or str(error).startswith('write_uncertain:')
                                   else WriteState.NOT_SUBMITTED, error or 'missing_message_confirmation')
                return outcome(WriteState.NOT_SUBMITTED, 'executor_not_implemented')
            if r.operation == 'comments.reply_exact':
                on_submit()  # Conservative boundary for existing API clients.
                if self.platform == 'douyin':
                    ok, cid, error = await self.client.post_comment(
                        r.comment.work_id, r.text, reply_comment_id=r.comment.comment_id,
                        root_comment_id=r.comment.root_comment_id)
                    if ok and str(error).startswith('write_uncertain:'):
                        return self._tuple_outcome(r, ok, cid, error)
                    data = getattr(self.client, 'last_comment_response', None)
                    if data is not None:
                        return comment_outcome(self.platform, r.transport, r.comment.work_id,
                                               r.comment.comment_id, data)
                    return self._tuple_outcome(r, ok, cid, error)
                data = await self.client.post_comment(r.comment.work_id, r.text,
                    xsec_token=r.xsec_token, target_comment_id=r.comment.comment_id)
                return comment_outcome(self.platform, r.transport, r.comment.work_id,
                                       r.comment.comment_id, data, accepted=bool(data))
            # Resolve canonical UID/sec_uid together before either conversation operation.
            if not r.user or not r.user.uid.isascii() or not r.user.uid.isdecimal():
                return outcome(WriteState.NOT_SUBMITTED, 'incomplete_user_identity')
            if r.user.sec_uid:
                profile = await self.client.fetch_profile(r.user.sec_uid)
                if (str((profile or {}).get('uid') or '') != r.user.uid
                        or (profile or {}).get('sec_uid') and str(profile['sec_uid']) != r.user.sec_uid):
                    return outcome(WriteState.NOT_SUBMITTED, 'user_identity_conflict')
            state, conversation = await self._conversation(r)
            if state == 'not_found' and r.conversation_id:
                return outcome(WriteState.NOT_SUBMITTED, 'existing_conversation_not_found')
            if state in {'unknown', 'conflict'}:
                return outcome(WriteState.NOT_SUBMITTED, f'conversation_{state}')
            if r.operation == 'dm.ensure_conversation':
                if state == 'not_found':
                    on_submit()
                    conversation, error = await self.client.create_dm_conversation(
                        r.user.uid, str(self.account.uid), target_sec_uid=r.user.sec_uid)
                    if conversation is None:
                        if str(error).startswith('api_rejected:'):
                            return outcome(WriteState.REJECTED, error, evidence=('platform_business_rejection',))
                        # Only a query is allowed after an ambiguous create; never send here.
                        _, conversation = await self._conversation(r)
                        if conversation is None:
                            return outcome(WriteState.UNCERTAIN, error or 'conversation_unknown')
                cid = str(conversation.get('conv_id') or '')
                related = (('conversation_id', cid), ('conversation_short_id', str(conversation.get('conv_short_id') or '')),
                           ('user_uid', r.user.uid), ('user_sec_uid', r.user.sec_uid))
                if not cid or not conversation.get('conv_short_id') or not conversation.get('ticket'):
                    return outcome(WriteState.UNCERTAIN if submitted else WriteState.NOT_SUBMITTED,
                                   'incomplete_conversation_identity', result_id=cid, related_ids=related)
                return outcome(WriteState.CONFIRMED, result_id=cid,
                               evidence=('conversation_resolved_no_message_sent',), related_ids=related,
                               submission_state='submitted' if submitted else 'not_submitted')
            if not conversation or any(str(conversation.get(k) or '') != v for k, v in (
                    ('conv_id', r.conversation_id), ('conv_short_id', r.conversation_short_id), ('ticket', r.ticket))):
                return outcome(WriteState.NOT_SUBMITTED, 'conversation_identity_conflict')
            on_submit()
            ok, error = await self.client.send_dm(r.conversation_id, r.conversation_short_id, r.ticket, r.text)
            value = self._tuple_outcome(r, ok, '', error)
            ack = getattr(self.client, 'last_dm_response', None) or {}
            if ack.get('ok') and ack.get('cmd') == 100:
                value = outcome(WriteState.SUBMITTED, 'accepted_not_delivered',
                                evidence=('platform_send_ack_without_message_confirmation',))
                if ack.get('message_id') and ack.get('conversation_id') == r.conversation_id:
                    value = outcome(WriteState.CONFIRMED, result_id=ack['message_id'],
                                    evidence=('platform_message_id_and_conversation',))
            return replace(value, related_ids=(('conversation_id', r.conversation_id), ('user_uid', r.user.uid),
                ('client_message_id', str(getattr(self.client, 'last_dm_client_message_id', '') or ''))))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if (isinstance(exc, XhsApiError) and exc.status_code == 200
                    and exc.category != 'network' and exc.signal != 'ambiguous_response'
                    and isinstance(exc.payload, dict)
                    and (exc.payload.get('success') is False or exc.code not in (None, 0))):
                return outcome(WriteState.REJECTED, f'api_rejected:code={exc.code}',
                               evidence=('legacy_validated_business_rejection',), error_category='business')
            return outcome(WriteState.UNCERTAIN if submitted else WriteState.NOT_SUBMITTED,
                           type(exc).__name__, evidence=('executor_interrupted',), error_category='network')

    def _tuple_outcome(self, r, ok, result, error):
        error = str(error or '')
        if error.startswith('write_uncertain:'):
            state = WriteState.UNCERTAIN
        elif ok:
            state = WriteState.SUBMITTED  # A legacy bool or bare ID lacks association evidence.
        elif error.startswith('api_rejected:'):
            state = WriteState.REJECTED
        else:
            state = WriteState.UNCERTAIN
        return WriteOutcome(state, self.platform, r.operation, r.transport,
                            str(result or ''), error, ('legacy_executor_result',))

class DouyinInteractionAdapter(LegacyInteractionAdapter):
    platform = 'douyin'


class XhsInteractionAdapter(LegacyInteractionAdapter):
    platform = 'xhs'
