"""Local interaction drafts and review. Browser release lives in interaction_execution.

SQLite's short IMMEDIATE transactions serialize business-key arbitration even
across processes. AI runs outside them. TaskSubmission arbitrates request retries.
An approval is a content review, never a release of interaction_hold.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
import json

from fastapi import HTTPException
from sqlmodel import select

from .db import get_session
from .comment_reads import query_comments, reply_target_key, first_dm_draft_key
from .models import (AccountActionTask, AccountWork, CommentTask, CommentWatch,
                     DouyinAccount, InteractionBatch, InteractionIntent,
                     KeywordCollectionContent, KeywordCollectionJob, TaskSubmission)
from .platforms.interaction import capability
from .submissions import submit_once, write_payload_hash, write_receipt_key, _identity
from .engine import compose

TASK_MODELS = {CommentTask.__tablename__: CommentTask,
               AccountActionTask.__tablename__: AccountActionTask}
SOURCE_MODELS = {'own_work': AccountWork, 'watch': CommentWatch,
                 'keyword': KeywordCollectionContent}


def packed(value):
    return json.dumps(value, ensure_ascii=False, default=lambda x: x.isoformat())


@contextmanager
def transaction():
    with get_session() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        try:
            yield session
        except BaseException:
            session.rollback()
            raise


def required(session, model, identifier):
    row = session.get(model, identifier)
    if row is None:
        raise HTTPException(404, f'{model.__tablename__}_missing')
    return row


def sender(session, account_id, platform):
    account = required(session, DouyinAccount, account_id)
    if account.platform != platform:
        raise HTTPException(409, 'account_platform_mismatch')
    return account


def sender_binding(account):
    # Account IDs are non-reusable; also detect in-place relogin/identity changes.
    return {'id': account.id, 'platform': account.platform,
            'uid': account.uid, 'sec_uid': account.sec_uid,
            'created_at': account.created_at.isoformat()}


def source_page(session, platform, selection, **pagination):
    source = required(session, SOURCE_MODELS[selection['source_type']], selection['source_record_id'])
    owner = source
    if selection['source_type'] == 'keyword':
        owner = required(session, KeywordCollectionJob, source.job_id)
    if source.platform != platform or owner.platform != platform:
        raise HTTPException(409, 'source_platform_mismatch')
    # This is a local single-user application. Shared public comments may be
    # collected by another account, but every extant collector must match platform.
    if owner.account_id:
        sender(session, owner.account_id, platform)
    page = query_comments(session, platform=platform,
        source_type=selection['source_type'], source_record_id=source.id, **pagination)
    for item in page.items:
        if item.collection_account_id:
            sender(session, item.collection_account_id, platform)
    return source, page


def selected_source(session, platform, selection):
    source, page = source_page(session, platform, selection, record_id=selection['record_id'])
    if len(page.items) != 1:
        raise HTTPException(409, 'selected_comment_missing_or_out_of_scope')
    item = page.items[0]
    snapshot = asdict(item)
    snapshot['work_text'] = getattr(source, 'desc', '')
    snapshot['source_label'] = getattr(source, 'title', '')
    snapshot['read_state'] = {k: v for k, v in asdict(page).items() if k != 'items'}
    if platform == 'xhs':
        from .platforms.xhs.note_context import note_context
        context = note_context(source, item.comment_ref.work_id)
        # Access tokens stay in the task, not the API-visible source snapshot.
        snapshot['note_context'] = {k: v for k, v in context.items() if k != 'xsec_token'}
    return item, snapshot


def draft_key(account_id, operation, item):
    if operation == 'comments.reply_exact' and item.comment_ref.comment_id and item.comment_ref.work_id:
        return reply_target_key(account_id, item.comment_ref)
    if operation == 'dm.send_first' and item.author_user_ref.uid:
        # Reserve the future canonical business-key namespace, NOT a permission
        # claim. An observed UID reserves a draft only; eligibility below still
        # requires independent recipient resolution. No ID is inferred here.
        return first_dm_draft_key(account_id, item.author_user_ref)
    if operation == 'dm.send_first' and item.author_user_ref.sec_uid:
        identity = ['sec_uid', item.author_user_ref.sec_uid]
    else:
        identity = [item.source_type, item.source_record_id, item.record_id]
    return write_payload_hash(['unresolved-draft', account_id, item.comment_ref.platform, operation, identity])


def legacy_task(session, account_id, operation, item):
    if operation == 'comments.reply_exact':
        if not item.comment_ref.comment_id:
            return None
        q = select(CommentTask).where(CommentTask.account_id == account_id,
            CommentTask.platform == item.comment_ref.platform,
            CommentTask.aweme_id == item.comment_ref.work_id,
            CommentTask.target_comment_id == item.comment_ref.comment_id)
    else:
        user = item.author_user_ref
        if not (user.uid or user.sec_uid):
            return None
        q = select(AccountActionTask).where(AccountActionTask.account_id == account_id,
            AccountActionTask.platform == user.platform, AccountActionTask.action == 'send_dm')
        # Either typed identifier can reveal an older receipt/task. Never nickname.
        from sqlalchemy import or_, and_
        conditions = []
        if user.uid:
            conditions.append(AccountActionTask.target_uid == user.uid)
        if user.sec_uid:
            conditions.append(and_(AccountActionTask.target_sec_uid == user.sec_uid,
                or_(AccountActionTask.target_uid == '', AccountActionTask.target_uid == user.uid))
                if user.uid else AccountActionTask.target_sec_uid == user.sec_uid)
        q = q.where(or_(*conditions))
    model = CommentTask if operation == 'comments.reply_exact' else AccountActionTask
    return session.exec(q.order_by(model.id)).first()


def create_batch(body, request):
    from .mall.guard import require
    require("interactions", len(body["targets"]))
    from .mall.platforms import require_platform
    require_platform(body['platform'])
    def create(session):
        if body['operation'] == 'comments.reply_exact' and len(body['content'].strip()) > 200:
            raise HTTPException(422, 'content_exceeds_200')
        account = sender(session, body['account_id'], body['platform'])
        require_platform(account.platform)
        batch = InteractionBatch(account_id=account.id, platform=account.platform,
            operation=body['operation'], request_key=_identity(request, 'interaction-batch', body)[0])
        session.add(batch); session.flush()
        selections = []
        for selection in body['targets']:
            item, snapshot = selected_source(session, account.platform, selection)
            key = draft_key(account.id, body['operation'], item)
            intent = session.exec(select(InteractionIntent).where(InteractionIntent.business_key == key)).first()
            duplicate = intent is not None
            if intent is None:
                task = legacy_task(session, account.id, body['operation'], item)
                duplicate = task is not None
                if task is None:
                    common = dict(account_id=account.id, platform=account.platform,
                                  content=body['content'].strip(), status='draft', interaction_hold=True)
                    if body['operation'] == 'comments.reply_exact':
                        source = session.get(SOURCE_MODELS[item.source_type], item.source_record_id)
                        token = getattr(source, 'xsec_token', '')
                        if account.platform == 'xhs':
                            from .platforms.xhs.note_context import note_context
                            token = note_context(source, item.comment_ref.work_id).get('xsec_token', '')
                        task = CommentTask(**common, aweme_id=item.comment_ref.work_id,
                            xsec_token=token,
                            target_comment_id=item.comment_ref.comment_id,
                            target_nick=item.nickname, target_text=item.text)
                    else:
                        task = AccountActionTask(**common, action='send_dm',
                            target_uid=item.author_user_ref.uid, target_sec_uid=item.author_user_ref.sec_uid,
                            target_nick=item.nickname)
                    session.add(task); session.flush()
                # Newly enriched UID/sec_uid aliases must share the SAME review
                # version, not create two editable intents pointing at one task.
                intent = session.exec(select(InteractionIntent).where(
                    InteractionIntent.task_table == task.__tablename__,
                    InteractionIntent.task_id == task.id,
                    InteractionIntent.task_created_at == task.created_at)).first()
                if intent is None:
                    snapshot.update(sender=sender_binding(account), operation=body['operation'])
                    intent = InteractionIntent(batch_id=batch.id, business_key=key,
                        task_table=task.__tablename__, task_id=task.id, task_created_at=task.created_at,
                        snapshot_json=packed(snapshot))
                    session.add(intent); session.flush()
            selections.append({'intent_id': intent.id, 'duplicate': duplicate,
                               'source': snapshot})
        batch.selections_json = packed(selections)
        session.add(batch)
        return {'id': batch.id, 'intent_ids': list(dict.fromkeys(x['intent_id'] for x in selections)),
                'selected': len(selections), 'created': sum(not x['duplicate'] for x in selections),
                'deduplicated': sum(x['duplicate'] for x in selections)}
    with transaction() as session:
        result, _ = submit_once(session, request=request, scope='interaction-batch', body=body,
                                create=lambda: create(session))
        return result


def task_for(session, intent):
    task = session.get(TASK_MODELS[intent.task_table], intent.task_id)
    # A deleted historical task's SQLite ID may subsequently be reused.
    if task is None or task.created_at != intent.task_created_at:
        raise HTTPException(410, 'interaction_task_deleted')
    return task


def binding_hash(intent, task, account):
    return write_payload_hash({'version': intent.version, 'sender': sender_binding(account),
        'snapshot': json.loads(intent.snapshot_json), 'task': {k: getattr(task, k, '') for k in (
            'platform', 'account_id', 'aweme_id', 'target_comment_id', 'target_uid',
            'target_sec_uid', 'action', 'content')}, 'task_created_at': task.created_at.isoformat()})


def eligibility(session, intent, task, engine=None):
    snapshot = json.loads(intent.snapshot_json)
    operation = snapshot['operation']
    account = session.get(DouyinAccount, task.account_id)
    from .platforms.browser_interaction import execution_route
    checks = [capability(task.platform, operation, transport).for_account(account)
              for transport in ('api', 'browser')]
    route = execution_route(task.platform, operation, account)
    reasons = []
    if account is None or account.status != 'active' or sender_binding(account) != snapshot['sender']:
        reasons.append('sender_unavailable_or_changed')
    ref, user = snapshot['comment_ref'], snapshot['author_user_ref']
    if task.platform != ref['platform'] or task.account_id != snapshot['sender']['id']:
        reasons.append('task_binding_changed')
    if operation == 'comments.reply_exact':
        if not ref['work_id'] or not ref['comment_id']:
            reasons.append('exact_comment_identity_missing')
        if (task.aweme_id, task.target_comment_id) != (ref['work_id'], ref['comment_id']):
            reasons.append('task_target_changed')
    else:
        if (task.target_uid, task.target_sec_uid, task.action) != (user['uid'], user['sec_uid'], 'send_dm'):
            reasons.append('task_target_changed')
        if not user['uid']:
            reasons.append('recipient_identity_missing')
        if task.platform == 'douyin' and (not user['sec_uid'] or not user['uid'].isascii()
                or not user['uid'].isdecimal()):
            reasons.append('recipient_identity_missing')
        sender_uid = (account.sec_uid or account.uid) if account and task.platform == 'xhs' else (account.uid if account else '')
        if account and user['uid'] and user['uid'] == sender_uid:
            reasons.append('recipient_is_sender')
    if user['platform'] != task.platform or snapshot['sender']['platform'] != task.platform:
        reasons.append('task_binding_changed')
    if not task.content.strip():
        reasons.append('content_required')
    if not task.interaction_hold or task.status != 'draft':
        reasons.append('existing_task_not_editable')
    if session.get(TaskSubmission, write_receipt_key(task)):
        reasons.append('write_receipt_exists_reconcile_first')
    if intent.generation_error == 'generation_in_progress_or_interrupted':
        reasons.append(intent.generation_error)
    # Content review does not certify live webpage permissions or current risk budgets.
    review_reasons = list(dict.fromkeys(reasons))
    if not route['enabled']:
        reasons.append(route['reason'] or 'transport_unavailable')
    if task.next_allowed_at and task.next_allowed_at > datetime.utcnow():
        reasons.append('task_deferred')
    if engine is None:
        reasons.append('execution_preflight_unavailable')
    elif account and account.status == 'active':
        from .risk import OperationKind
        kind = OperationKind.COMMENT if operation == 'comments.reply_exact' else OperationKind.DM
        gate = (engine._comment_gate_error(account.id, read_only=True) if kind == OperationKind.COMMENT else
                engine._action_gate_error(account.id, task.min_gap_seconds, task.action, read_only=True))
        if gate:
            reasons.append(gate)
        if route['enabled']:
            error = engine._native_write_environment_error(account, headed=True, browser_mode=True)
            if error:
                reasons.append(error)
        if engine._proxy_bad(account):
            reasons.append('proxy_unavailable')
        if kind == OperationKind.COMMENT:
            cap = engine.cfg.engine.comment_daily_cap_per_account
            if cap > 0 and engine._acct_today_count(session, account.id) >= cap:
                reasons.append('daily_comment_limit')
        decision = engine.risk.preflight(account.id, kind, read_only=True)
        if not decision.allowed:
            reasons.append(decision.reason or 'risk_blocked')
    return {'eligible': not reasons, 'reasons': list(dict.fromkeys(reasons)),
            'review_eligible': not review_reasons, 'review_reasons': review_reasons,
            'capabilities': [asdict(c) for c in checks], 'transport': route, 'dispatch_enabled': False}


def detail(session, intent, engine=None):
    task = task_for(session, intent)
    account = session.get(DouyinAccount, task.account_id)
    valid = bool(account and intent.approved_version == intent.version and
                 intent.approved_hash == binding_hash(intent, task, account))
    from .interaction_execution import execution_detail
    execution = execution_detail(session, intent, task, account)
    return {'id': intent.id, 'batch_id': intent.batch_id, 'version': intent.version,
            'content': task.content, 'content_origin': intent.content_origin,
            'review': 'approved' if valid else 'rejected' if intent.review_decision == 'rejected' else 'draft',
            'approved_version': intent.approved_version if valid else None,
            'review_note': intent.review_note, 'reviewed_at': intent.reviewed_at.isoformat() if intent.reviewed_at else None,
            'generation_error': intent.generation_error,
            'generated_model': intent.generated_model, 'source': json.loads(intent.snapshot_json),
            'task_table': intent.task_table, 'task_id': intent.task_id, 'task_status': task.status,
            'task_error': task.error, 'task_result': task.result,
            'blocked_reason': task.blocked_reason, 'next_allowed_at': task.next_allowed_at,
            **eligibility(session, intent, task, engine), **execution}


def batch_detail(session, batch_id, engine=None):
    batch = required(session, InteractionBatch, batch_id)
    selections = json.loads(batch.selections_json)
    items = []
    for iid in dict.fromkeys(x['intent_id'] for x in selections):
        try:
            items.append(detail(session, required(session, InteractionIntent, iid), engine))
        except HTTPException as exc:
            items.append({'id': iid, 'error': exc.detail, 'review': 'unavailable', 'task_status': 'missing'})
    return {'id': batch.id, 'account_id': batch.account_id, 'platform': batch.platform,
            'operation': batch.operation, 'created_at': batch.created_at.isoformat(),
            'selections': selections, 'items': items,
            'counts': {'selected': len(selections), 'unique': len(items),
                'deduplicated': sum(x['duplicate'] for x in selections),
                'blocked': sum(bool(x.get('error')) or
                    (x.get('task_status') == 'draft' and not x.get('eligible', False)) or
                    (x.get('task_status') == 'pending' and bool(x.get('blocked_reason'))) for x in items),
                'generation_failed': sum(bool(x.get('generation_error')) and x.get('generation_error') != 'generation_in_progress_or_interrupted' for x in items),
                'review': dict(Counter(x['review'] for x in items)),
                'execution': dict(Counter(x['task_status'] for x in items))}}


def editable(session, intent, expected_version):
    if intent.version != expected_version:
        raise HTTPException(409, 'stale_draft_version')
    task = task_for(session, intent)
    if not task.interaction_hold or task.status != 'draft' or session.get(TaskSubmission, write_receipt_key(task)):
        raise HTTPException(409, 'task_not_editable_or_requires_reconciliation')
    snapshot = json.loads(intent.snapshot_json)
    account = sender(session, snapshot['sender']['id'], snapshot['sender']['platform'])
    if sender_binding(account) != snapshot['sender']:
        raise HTTPException(409, 'sender_binding_changed')
    # Also reject direct modifications through other code before editing/review.
    check = eligibility(session, intent, task)
    if any(x in check['reasons'] for x in ('task_binding_changed', 'task_target_changed')):
        raise HTTPException(409, 'task_binding_changed')
    return task, account


def invalidate(intent):
    intent.approved_version = None
    intent.approved_hash = ''
    intent.review_decision = ''
    intent.review_note = ''
    intent.reviewed_at = None


def edit_draft(iid, body, request, engine=None):
    with transaction() as session:
        def apply():
            intent = required(session, InteractionIntent, iid)
            task, _ = editable(session, intent, body['version'])
            limit = 200 if intent.task_table == CommentTask.__tablename__ else 500
            if len(body['content'].strip()) > limit:
                raise HTTPException(422, f'content_exceeds_{limit}')
            task.content = body['content'].strip()
            intent.version += 1
            invalidate(intent)
            intent.content_origin = 'manual'
            intent.generation_error = ''; intent.generation_receipt = ''; intent.generated_model = ''
            session.add(task); session.add(intent); session.flush()
            return detail(session, intent, engine)
        return submit_once(session, request=request, scope=f'interaction-edit:{iid}', body=body, create=apply)[0]


def review(body, request, engine=None):
    with transaction() as session:
        def apply():
            items = []
            for selected in body['items']:
                intent = required(session, InteractionIntent, selected['id'])
                task, account = editable(session, intent, selected['version'])
                if body['decision'] == 'approved':
                    check = eligibility(session, intent, task, engine)
                    if not check['review_eligible']:
                        raise HTTPException(409, {'intent_id': intent.id, 'reasons': check['review_reasons']})
                    intent.approved_version = intent.version
                    intent.approved_hash = binding_hash(intent, task, account)
                else:
                    invalidate(intent)
                intent.review_decision = body['decision']
                intent.review_note = body['note']
                intent.reviewed_at = datetime.utcnow()
                session.add(intent)
                # Deliberately never transition the associated task to pending.
                items.append(detail(session, intent, engine))
            return {'items': items, 'dispatch_enabled': False}
        return submit_once(session, request=request, scope='interaction-review', body=body, create=apply)[0]


async def generate(body, request, engine=None):
    """Reserve once, generate independently, CAS each item, cache the response.

    A process death leaves a durable in-progress receipt, never an implicit retry.
    A user may edit or explicitly regenerate using a new key and current version.
    """
    from .mall.guard import require
    require('ai_copy')
    scope = 'interaction-generate'
    identity = _identity(request, scope, body)
    digest = identity[0]
    with transaction() as session:
        def reserve():
            jobs = []
            for selected in body['items']:
                intent = required(session, InteractionIntent, selected['id'])
                task, _ = editable(session, intent, selected['version'])
                from .mall.platforms import require_row
                require_row(task, session)
                invalidate(intent)
                intent.version += 1
                intent.generation_error = 'generation_in_progress_or_interrupted'
                intent.generation_receipt = digest
                session.add(intent)
                jobs.append({'id': intent.id, 'version': intent.version,
                             'source': json.loads(intent.snapshot_json)})
            return {'status': 'generating', 'items': jobs}
        reservation, created = submit_once(session, request=request, scope=scope, body=body, create=reserve)
    if not created:
        return reservation
    results = []
    for job in reservation['items']:
        text, error, model = '', '', ''
        try:
            ai = compose.interaction_ai_settings()
            model = ai.get('model', '')
            snapshot = job['source']
            text = await compose.generate_interaction(snapshot, ai, instructions=body['instructions'])
            if not isinstance(text, str) or not text.strip() or len(text.strip()) > 200:
                raise ValueError('invalid_ai_draft')
            text = text.strip()
        except Exception as exc:
            # Provider exceptions can contain credentials/URLs; store category only.
            error = f'ai_generation_failed:{type(exc).__name__}'
        with transaction() as session:
            try:
                intent = required(session, InteractionIntent, job['id'])
                task, _ = editable(session, intent, job['version'])
                if intent.generation_receipt != digest:
                    raise HTTPException(409, 'generation_superseded')
            except HTTPException as exc:
                results.append({'id': job['id'], 'error': exc.detail})
                continue
            intent.generation_error = error
            if not error:
                task.content = text
                intent.version += 1
                intent.content_origin = 'ai'
                intent.generated_model = model
                session.add(task)
            session.add(intent); session.commit()
            results.append({'id': job['id'], 'version': intent.version, 'error': error})
    response = {'status': 'completed', 'items': results}
    with transaction() as session:
        receipt = required(session, TaskSubmission, digest)
        receipt.response_json = packed(response)
        session.add(receipt); session.commit()
    return response
