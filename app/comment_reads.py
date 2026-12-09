"""Read-only unified views of existing comment stores; never creates tasks."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from sqlmodel import select

from .models import (AccountWork, CommentRecord, CommentWatch,
                     KeywordCollectionComment, KeywordCollectionContent)
from .platforms.comment_identity import user_ref
from .platforms.interaction import CommentRef, UserRef


class CommentBatch(list):
    """List-compatible traversal metadata; unknown is deliberately not complete."""
    def __init__(self, values=(), *, transport='unknown', error='', complete=None):
        super().__init__(values)
        self.transport = transport
        self.error = str(error or '')
        self.complete = False if self.error else complete


def read_state(values=(), *, transport='unknown', error='', complete=None, work_id=''):
    return {'transport': getattr(values, 'transport', transport),
            'error': str(error or getattr(values, 'error', '') or ''),
            'complete': False if error or getattr(values, 'error', '') else getattr(values, 'complete', complete),
            'work_id': work_id, 'collected_at': datetime.utcnow().isoformat()}


def save_read_state(source, values=(), **kwargs):
    if source is not None:
        state = read_state(values, **kwargs)
        if source.platform == 'xhs':
            contexts = json.loads(source.comment_read_state or '{}').get('note_contexts')
            if contexts:
                state['note_contexts'] = contexts
        if source.platform == 'tiktok':
            context = json.loads(source.comment_read_state or '{}').get('work_context')
            if context:
                state['work_context'] = context
        source.comment_read_state = json.dumps(state, ensure_ascii=False)


@dataclass(frozen=True)
class SourcedComment:
    comment_ref: CommentRef
    author_user_ref: UserRef
    source_type: str
    source_record_id: int
    record_id: int
    collection_account_id: int | None
    collected_at: datetime
    completeness: str
    identity_source: str
    identity_status: str
    nickname: str
    text: str


@dataclass(frozen=True)
class CommentPage:
    items: tuple[SourcedComment, ...]
    has_more: bool                 # local DB query pagination, not platform coverage
    platform_complete: bool | None
    transport: str
    error: str
    status: str                    # failed / partial / complete / unknown


def normalize_record(row, source_type, source_record_id):
    author = user_ref(row)
    observed = bool(author.uid or author.sec_uid)
    return SourcedComment(
        CommentRef(row.platform, row.aweme_id, row.comment_id,
                   row.reply_to or '', row.root_comment_id or ''),
        author, source_type, source_record_id, row.id, row.collection_account_id,
        row.created_at, 'author_observed' if observed else 'author_pending',
        row.identity_source or ('legacy.user_sec_uid' if author.sec_uid else 'legacy.missing'),
        row.identity_status or ('observed' if observed else 'pending'),
        row.user_nickname, row.text)


def query_comments(session, *, platform: str, source_type: str,
                   source_record_id: int, work_id: str | None = None,
                   offset: int = 0, limit: int = 100,
                   record_id: int | None = None) -> CommentPage:
    """Source IDs are AccountWork/CommentWatch/KeywordCollectionContent IDs.

    Collectors are capture-time snapshots, never the sender of a future task.
    Missing historical collector IDs remain NULL even if a watch changed account.
    """
    source_models = {'own_work': AccountWork, 'watch': CommentWatch,
                     'keyword': KeywordCollectionContent}
    if source_type not in source_models:
        raise ValueError('unknown comment source')
    source = session.get(source_models[source_type], source_record_id)
    if source is None or source.platform != platform:
        raise ValueError('source_platform_mismatch_or_missing')
    model = KeywordCollectionComment if source_type == 'keyword' else CommentRecord
    stmt = select(model).where(model.platform == platform)
    if source_type == 'own_work':
        stmt = stmt.where(model.watch_id == 0, model.aweme_id == source.item_id)
    elif source_type == 'watch':
        stmt = stmt.where(model.watch_id == source.id)
    else:
        stmt = stmt.where(model.content_id == source.id, model.job_id == source.job_id,
                          model.aweme_id == source.aweme_id)
    if record_id is not None:
        stmt = stmt.where(model.id == record_id)
    if work_id is not None:
        stmt = stmt.where(model.aweme_id == work_id)
    limit, offset = max(1, min(500, int(limit))), max(0, int(offset))
    rows = session.exec(stmt.order_by(model.id).offset(offset).limit(limit + 1)).all()
    state = json.loads(source.comment_read_state or '{}')
    # A multi-work watch's latest attempt cannot prove coverage for another work.
    scoped = work_id is None or state.get('work_id') == work_id
    error = str(state.get('error') or '') if scoped else ''
    if source_type == 'watch' and source.last_error:
        error = source.last_error
    complete = state.get('complete') if scoped else None
    if source_type == 'watch' and source.kind == 'user' and work_id is None:
        complete = None  # one work cannot prove an entire creator's coverage
    transport = state.get('transport', 'unknown') if scoped else 'unknown'
    status = 'partial' if error and rows else 'failed' if error else (
        'complete' if complete is True else 'partial' if complete is False else 'unknown')
    return CommentPage(tuple(normalize_record(r, source_type, source_record_id) for r in rows[:limit]),
                       len(rows) > limit, False if error else complete, transport, error, status)


async def read_comments(adapter, request, *, source_type='live', source_record_id=0) -> CommentBatch:
    """Opt-in live reads reuse PR1 verification and existing pagination unchanged."""
    if request.operation != 'comments.read':
        raise ValueError('comments.read required')
    try:
        result = await adapter.read(request)
    except Exception as exc:
        return CommentBatch(transport=request.transport, error=f'{type(exc).__name__}: {exc}')
    error, complete = '', getattr(result, 'complete', None)
    if isinstance(result, tuple):
        result, error = result
    elif isinstance(result, dict):
        complete = not result['has_more'] if isinstance(result.get('has_more'), bool) else None
        result = result.get('comments')
    if not isinstance(result, list) or any(not isinstance(r, dict) for r in result):
        return CommentBatch(transport=request.transport, error='invalid_comment_response')
    error = error or getattr(result, 'error', '')
    if request.platform == 'douyin':
        from .platforms.douyin.extract import parse_comment
    elif request.platform == 'xhs':
        from .platforms.xhs.extract import parse_comment, flatten_comments
        result = flatten_comments(result)
    else:
        return CommentBatch(transport=request.transport, error='normalizer_not_implemented')
    records = []
    for raw in result:
        try:
            parsed = parse_comment(raw)
            if not parsed:
                raise ValueError('missing_comment_id')
            row = CommentRecord(id=0, platform=request.platform,
                                aweme_id=request.comment.work_id,
                                collection_account_id=request.account_id, **parsed)
            records.append(normalize_record(row, source_type, source_record_id))
        except (ValueError, TypeError, AttributeError):
            error = error or 'invalid_comment_record'
    return CommentBatch(records, transport=request.transport, error=error, complete=complete)


def _key(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def reply_target_key(sender_account_id: int, target: CommentRef) -> str:
    if sender_account_id <= 0 or not all((target.platform, target.work_id, target.comment_id)):
        raise ValueError('sender and exact comment identity required')
    return _key([sender_account_id, target.platform, target.work_id, target.comment_id, 'comments.reply_exact'])


def first_dm_target_key(sender_account_id: int, user: UserRef, *, identity_confirmed=False) -> str:
    # The caller must resolve a canonical UID AND use PR1 account permission gates.
    # An observed comment UID alone never authorizes first contact.
    if not identity_confirmed or sender_account_id <= 0 or not user.platform or not user.uid:
        raise ValueError('confirmed canonical user identity required')
    return first_dm_draft_key(sender_account_id, user)


def first_dm_draft_key(sender_account_id: int, user: UserRef) -> str:
    """Reserve a canonical UID's business key without claiming IM permission.

    Draft grouping accepts observed typed UIDs. Execution still requires the
    stricter first_dm_target_key contract plus account capability verification.
    """
    if sender_account_id <= 0 or not user.platform or not user.uid:
        raise ValueError('sender and observed canonical UID required')
    return _key([sender_account_id, user.platform, 'uid', user.uid, 'dm.send_first'])
