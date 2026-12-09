"""Evidence normalization for the existing WriteOutcome; no retries or writes."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs

from .interaction import WriteOutcome, WriteState


def exact_comment_selector(comment_id: str) -> str:
    # Platform IDs are opaque. Reject unsafe/ambiguous selector input, never text-match.
    if not re.fullmatch(r'[A-Za-z0-9_:-]+', comment_id or ''):
        raise ValueError('invalid_comment_id')
    return f'[data-comment-id="{comment_id}"]'


def comment_outcome(platform, transport, work_id, target_id, payload, *, accepted=False):
    related = tuple((k, v) for k, v in (
        ('work_id', work_id), ('parent_comment_id', target_id)) if v)
    def result(state, reason='', cid='', evidence=()):
        return WriteOutcome(state, platform, 'comments.reply_exact' if target_id else 'comments.create',
                            transport, cid, reason, evidence, related_ids=related)
    if not isinstance(payload, dict):
        return result(WriteState.UNCERTAIN, 'missing_response')
    code = payload.get('status_code') if platform == 'douyin' else payload.get('code')
    if payload.get('success') is False or code is not None and str(code) != '0':
        return result(WriteState.REJECTED, f'api_rejected:code={code}',
                      evidence=('platform_business_rejection',))
    accepted = accepted or str(code) == '0' or payload.get('success') is True
    data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    comment = data.get('comment') or {}
    if not isinstance(comment, dict):
        return result(WriteState.UNCERTAIN, 'invalid_comment_response')
    cid = str(comment.get('cid') or comment.get('id') or comment.get('comment_id') or '')
    work = str(comment.get('aweme_id') or comment.get('note_id') or '')
    target = comment.get('target_comment') or {}
    direct = comment.get('reply_to_reply_id')
    direct = direct if str(direct or '') not in {'', '0'} else ''
    parent = str(direct or comment.get('target_comment_id')
                 or (target.get('id') if isinstance(target, dict) else '')
                 or comment.get('reply_id') or '')
    if work and work != work_id or parent and target_id and parent != target_id:
        return result(WriteState.UNCERTAIN, 'response_target_mismatch', cid,
                      ('platform_returned_different_target',))
    if cid and cid != 'ok' and (not target_id or parent == target_id) and accepted:
        return result(WriteState.CONFIRMED, cid=cid,
                      evidence=('platform_comment_id_and_reply_relation',))
    if accepted:
        return result(WriteState.SUBMITTED, 'reply_confirmation_missing', cid,
                      ('platform_accepted_not_confirmed',))
    return result(WriteState.UNCERTAIN, 'missing_confirmation', cid)


class CommentWriteProbe:
    """Bind the sole browser POST to work/target/content before it can leave.

    Only known request shapes can pass. Missing/changed platform schemas fail
    closed. A matching 2xx alone never proves a comment was stored.
    """
    def __init__(self, platform, work_id, target_id, content):
        self.platform, self.work_id, self.target_id, self.content = platform, work_id, target_id, content
        self.responses, self.blocked, self.dispatched = [], False, False
        self.pattern = re.compile(r'https://(?:[A-Za-z0-9-]+\.)*douyin\.com/aweme/v1/web/comment/publish/?(?:\?.*)?$' if platform == 'douyin'
                                  else r'https://(?:[A-Za-z0-9-]+\.)*xiaohongshu\.com/api/sns/web/v\d+/comment/(?:post|create|add).*')

    def matches(self, request):
        try:
            raw = request.post_data or ''
            body = json.loads(raw) if raw.lstrip().startswith('{') else {
                k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}
            work = body.get('aweme_id') if self.platform == 'douyin' else body.get('note_id')
            parent = body.get('reply_comment_id') or body.get('reply_id') if self.platform == 'douyin' else body.get('target_comment_id')
            if self.platform == 'douyin' and str(body.get('reply_to_reply_id') or '') not in {'', '0'}:
                parent = body['reply_to_reply_id']
            content = body.get('text') if self.platform == 'douyin' else body.get('content')
            return str(work or '') == self.work_id and str(parent or '') == self.target_id and content == self.content
        except (ValueError, TypeError, AttributeError):
            return False

    async def route(self, route):
        if route.request.method != 'POST':
            await route.continue_()
        elif self.dispatched:
            await route.abort()  # includes automatic page/SDK retries
        elif not self.matches(route.request):
            self.blocked = True
            await route.abort()
        else:
            self.dispatched = True
            await route.continue_()

    def response(self, response):
        if self.dispatched and self.pattern.fullmatch(response.url) and self.matches(response.request):
            self.responses.append(response)

    async def outcome(self):
        if self.blocked and not self.dispatched:
            return WriteOutcome(WriteState.NOT_SUBMITTED, self.platform, 'comments.reply_exact',
                                'browser', reason='outgoing_target_mismatch')
        if not self.responses:
            return None
        response = self.responses.pop(0)
        if response.status >= 500:
            return WriteOutcome(WriteState.UNCERTAIN, self.platform, 'comments.reply_exact',
                                'browser', reason=f'http_{response.status}')
        try:
            payload = await response.json()
        except Exception:
            payload = None
        # Body evidence is trusted only on a successful HTTP envelope.
        return comment_outcome(self.platform, 'browser', self.work_id, self.target_id,
                               payload if response.status == 200 else None)
