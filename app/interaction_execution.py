"""Explicit reviewed releases into existing queues; live checks run in the browser.

Historical manual verification receipts are retained for audit only. Release and
write receipts remain durable across batch retries, cancellation and restart.
"""
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json

from fastapi import HTTPException
from sqlmodel import select

from . import interaction_service as drafts
from .db import get_session
from .models import InteractionBatch, InteractionIntent, TaskSubmission, RiskAdminAudit
from .platforms.interaction import (CapabilityVerification, CommentRef, UserRef,
                                   InteractionRequest, WriteOutcome, WriteState, capability)
from .submissions import (submit_once, write_receipt_key, saved_write_outcome,
                          finish_platform_write, write_payload_hash)


def managed_intent(session, task):
    if task is None:
        return None
    return session.exec(select(InteractionIntent).where(
        InteractionIntent.task_table == task.__tablename__,
        InteractionIntent.task_id == task.id,
        InteractionIntent.task_created_at == task.created_at)).first()


def receipt_key(intent, kind):
    return write_payload_hash(['interaction', kind, intent.id, intent.task_created_at.isoformat()])


def verification(session, intent, task, account):
    """Legacy audit reader; not used to approve, release or execute tasks."""
    receipt = session.get(TaskSubmission, receipt_key(intent, 'qualification'))
    if not receipt or account is None:
        return ()
    data = json.loads(receipt.response_json)
    if data['binding'] != drafts.binding_hash(intent, task, account):
        return ()
    expires = datetime.fromisoformat(data['expires_at'])
    if expires <= datetime.now(timezone.utc):
        return ()
    return (CapabilityVerification(task.platform, account.id,
        json.loads(intent.snapshot_json)['operation'], 'browser', data['evidence'], expires),)


def execution_detail(session, intent, task, account):
    receipt = session.get(TaskSubmission, write_receipt_key(task))
    return {'browser_verified_until': None, 'browser_check': 'automatic_at_execution',
            'editable': bool(task.interaction_hold and task.status == 'draft' and not receipt),
            'write_outcome': asdict(saved_write_outcome(receipt)) if receipt else None,
            'single_release_only': False}


def qualify(iid, body, request, engine, actor):
    """Record the operator's observed webpage entry, never infer permission."""
    with drafts.transaction() as session:
        def apply():
            intent = drafts.required(session, InteractionIntent, iid)
            task, account = drafts.editable(session, intent, body['version'])
            snapshot = json.loads(intent.snapshot_json)
            op = snapshot['operation']
            cap = capability(task.platform, op, 'browser')
            if task.platform not in {'douyin', 'xhs'} or cap.status.value != 'implemented':
                raise HTTPException(409, 'browser_operation_not_implemented')
            expected = (snapshot['comment_ref']['comment_id'] if op == 'comments.reply_exact'
                        else snapshot['author_user_ref']['uid'])
            if (body['account_id'] != account.id or not expected
                    or body['target_id'].strip() != expected or not body['observed_entry']
                    or not body['authorized_target'] or len(body['evidence'].strip()) < 5):
                raise HTTPException(409, 'manual_account_target_entry_verification_required')
            if op == 'dm.send_first' and task.platform == 'douyin' and not task.target_sec_uid:
                raise HTTPException(409, 'recipient_identity_missing')
            data = {'binding': drafts.binding_hash(intent, task, account),
                    'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
                    'evidence': body['evidence'].strip(), 'actor': actor,
                    'target_id': expected, 'account_id': account.id}
            key = receipt_key(intent, 'qualification')
            row = session.get(TaskSubmission, key) or TaskSubmission(
                digest=key, scope='interaction-qualification', payload_hash=data['binding'])
            row.payload_hash = data['binding']; row.response_json = drafts.packed(data)
            session.add(row)
            session.add(RiskAdminAudit(action='interaction_browser_verified', account_id=account.id,
                actor=actor, detail=drafts.packed({'intent_id': iid, **data})))
            session.flush()
            return drafts.detail(session, intent, engine)
        return submit_once(session, request=request, scope=f'interaction-qualify:{iid}',
                           body=body, create=apply)[0]


def release_one(session, iid, body, engine, actor, *, batch_id=None):
    """No browser I/O here. The existing executor checks the actual webpage."""
    from .mall.guard import require
    require("interactions")
    intent = drafts.required(session, InteractionIntent, iid)
    task, account = drafts.editable(session, intent, body['version'])
    from .mall.platforms import require_row
    require_row(task, session)
    binding = drafts.binding_hash(intent, task, account)
    if not body['authorized_target'] or intent.approved_version != intent.version or intent.approved_hash != binding:
        raise HTTPException(409, 'current_version_approval_and_explicit_authorization_required')
    check = drafts.eligibility(session, intent, task, engine)
    if not check['eligible']:
        raise HTTPException(409, {'reasons': check['reasons']})
    key = receipt_key(intent, 'release')
    if session.get(TaskSubmission, key):
        raise HTTPException(409, 'already_released_no_automatic_retry')
    data = {'binding': binding, 'version': intent.version, 'actor': actor,
            'conversation_id': getattr(task, 'conv_id', ''), 'intent_id': iid,
            'batch_id': batch_id or intent.batch_id, 'authorized_target': True,
            'browser_check': 'automatic_at_execution'}
    session.add(TaskSubmission(digest=key, scope='interaction-release',
        payload_hash=binding, response_json=drafts.packed(data)))
    task.status = 'pending'; task.interaction_hold = False
    task.method = 'browser'; task.error = ''; task.scheduled_at = None
    session.add(task)
    session.add(RiskAdminAudit(action='interaction_batch_release' if batch_id else 'interaction_single_release',
        account_id=account.id, actor=actor, detail=drafts.packed(data)))
    session.flush()
    return {'id': iid, 'task_id': task.id, 'task_status': task.status,
            'transport': 'browser', 'released': True}


def release(iid, body, request, engine, actor):
    with drafts.transaction() as session:
        return submit_once(session, request=request, scope=f'interaction-release:{iid}',
            body=body, create=lambda: release_one(session, iid, body, engine, actor))[0]


def retry_not_submitted(iid, body, request, engine, actor):
    """Explicitly requeue the SAME reviewed task only after proven non-submission.

    Preserve each prior receipt under an audit key. No automatic retry, new
    target, content change, or uncertain/accepted/successful replay is allowed.
    """
    with drafts.transaction() as session:
        def apply():
            intent = drafts.required(session, InteractionIntent, iid)
            task = drafts.task_for(session, intent)
            account = drafts.sender(session, task.account_id, task.platform)
            if not body['authorized_target'] or intent.version != body['version']:
                raise HTTPException(409, 'current_version_approval_and_explicit_authorization_required')
            try:
                validate_release(session, intent, task, account)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            receipt = session.get(TaskSubmission, write_receipt_key(task))
            result = saved_write_outcome(receipt) if receipt else None
            if (task.status != 'failed' or task.interaction_hold or result is None
                    or result.state != WriteState.NOT_SUBMITTED
                    or result.submission_state != 'not_submitted' or result.result_id):
                raise HTTPException(409, 'only_proven_not_submitted_can_retry')
            check = drafts.eligibility(session, intent, task, engine)
            reasons = [r for r in check['reasons'] if r not in {
                'existing_task_not_editable', 'write_receipt_exists_reconcile_first'}]
            if reasons:
                raise HTTPException(409, {'reasons': reasons})
            # The request's idempotency receipt and archive move share this
            # transaction. A retry of this HTTP request cannot rearm twice.
            from .submissions import _identity
            identity = _identity(request, f'interaction-retry:{iid}', body)
            if identity is None:
                raise HTTPException(422, 'Idempotency-Key required')
            archived = write_payload_hash(['platform-write-history', receipt.digest, identity[0]])
            receipt.digest = archived
            receipt.scope = 'platform-write-history'
            session.add(receipt)
            task.status = 'pending'; task.error = ''; task.scheduled_at = None
            session.add(task)
            session.add(RiskAdminAudit(action='interaction_explicit_not_submitted_retry',
                account_id=account.id, actor=actor, detail=drafts.packed({
                    'intent_id': iid, 'task_id': task.id, 'version': intent.version,
                    'previous_receipt': archived, 'previous_reason': result.reason})))
            session.flush()
            return {'id': iid, 'task_id': task.id, 'task_status': task.status,
                    'transport': 'browser', 'released': True, 'previous_receipt': archived}
        return submit_once(session, request=request, scope=f'interaction-retry:{iid}',
                           body=body, create=apply)[0]


def release_batch(batch_id, body, request, engine, actor):
    from .mall.guard import require
    require("interactions", len(body["items"]))
    # One short transaction contains per-row savepoints and the retry receipt.
    # A rejected row cannot undo independent releases; a crash rolls back all.
    with drafts.transaction() as session:
        def apply():
            batch = drafts.required(session, InteractionBatch, batch_id)
            members = {x['intent_id'] for x in json.loads(batch.selections_json)}
            if not body['authorized_target']:
                raise HTTPException(409, 'explicit_target_authorization_required')
            if any(x['id'] not in members for x in body['items']):
                raise HTTPException(409, 'intent_outside_batch')
            items = []
            for selected in body['items']:
                try:
                    with session.begin_nested():
                        intent = drafts.required(session, InteractionIntent, selected['id'])
                        snapshot = json.loads(intent.snapshot_json)
                        if (snapshot['sender']['id'], snapshot['sender']['platform'], snapshot['operation']) != (
                                batch.account_id, batch.platform, batch.operation):
                            raise HTTPException(409, 'batch_sender_or_operation_mismatch')
                        result = release_one(session, intent.id,
                            {'version': selected['version'], 'authorized_target': True},
                            engine, actor, batch_id=batch.id)
                    items.append(result)
                except HTTPException as exc:
                    items.append({'id': selected['id'], 'released': False, 'error': exc.detail})
            return {'id': batch.id, 'items': items,
                    'released': sum(x['released'] for x in items),
                    'blocked': sum(not x['released'] for x in items)}
        return submit_once(session, request=request, scope=f'interaction-batch-release:{batch_id}',
                           body=body, create=apply)[0]


def validate_release(session, intent, task, account):
    receipt = session.get(TaskSubmission, receipt_key(intent, 'release'))
    if not receipt or account is None:
        raise ValueError('interaction_not_released')
    data = json.loads(receipt.response_json)
    binding = drafts.binding_hash(intent, task, account)
    if (data['binding'] != binding or intent.approved_hash != binding
            or intent.approved_version != intent.version
            or data['conversation_id'] != getattr(task, 'conv_id', '')):
        raise ValueError('released_approval_binding_changed')
    # Old release receipts already required explicit authorization. Their manual
    # verification expiry no longer invalidates otherwise unchanged approvals.
    if data.get('authorized_target', True) is not True:
        raise ValueError('explicit_target_authorization_required')


async def dispatch(engine, model, task_id):
    """None means legacy task. A managed task can NEVER fall back to legacy."""
    from .platforms.browser_interaction import BrowserInteractionAdapter
    from .engine.interaction import execute_interaction_task
    with get_session() as session:
        task = session.get(model, task_id)
        intent = managed_intent(session, task)
        if intent is None:
            return None
        receipt = session.get(TaskSubmission, write_receipt_key(task))
        if receipt:
            result = saved_write_outcome(receipt)
            return {'ok': result.ok, 'error': result.reason, 'outcome': asdict(result)}
        account = engine._load_account(task.account_id)
        try:
            validate_release(session, intent, task, account)
        except ValueError as exc:
            if task.status == 'pending':
                task.status = 'failed'; task.error = str(exc)
                session.add(task); session.commit()
            return {'ok': False, 'error': str(exc)}
        snapshot = json.loads(intent.snapshot_json)
        token = getattr(task, 'xsec_token', '')
        adapter_options = {}
        if task.platform == 'xhs':
            context = snapshot.get('note_context') or {}
            if 'note_context' not in snapshot:
                # Older creator-watch drafts copied the profile token. Resolve
                # note context without rewriting approval, target or content.
                from .platforms.xhs.note_context import note_context
                source = session.get(drafts.SOURCE_MODELS[snapshot['source_type']], snapshot['source_record_id'])
                context = note_context(source, snapshot['comment_ref']['work_id'])
                token = context.get('xsec_token', '')
            adapter_options['xhs_note_source'] = context.get('xsec_source') or 'pc_feed'
        r = InteractionRequest(platform=task.platform, account_id=task.account_id,
            operation=snapshot['operation'], transport='browser',
            comment=CommentRef(**snapshot['comment_ref']),
            user=UserRef(**snapshot['author_user_ref']), text=task.content,
            conversation_id=getattr(task, 'conv_id', ''), xsec_token=token)
        adapter = BrowserInteractionAdapter(account, engine.cfg, manager=engine.browser,
            identity=engine.browser.identity_for(account), **adapter_options)
    def validate(session, task):
        current = managed_intent(session, task)
        if current is None:
            raise ValueError('interaction_binding_missing')
        validate_release(session, current, task, engine._load_account(task.account_id))
    result = await execute_interaction_task(engine, task_id, r, adapter, validate=validate)
    # A deterministic preflight failure must not be polled as an automatic retry.
    if result.state == WriteState.NOT_SUBMITTED and result.error_category != 'deferred':
        with get_session() as session:
            task = session.get(model, task_id)
            if task and task.status == 'pending':
                task.status = 'failed'; task.error = result.reason
                session.add(task); session.commit()
    return {'ok': result.ok, 'error': result.reason, 'outcome': asdict(result)}


def reconcile(iid, body, request, engine, actor):
    with drafts.transaction() as session:
        def apply():
            intent = drafts.required(session, InteractionIntent, iid)
            task = drafts.task_for(session, intent)
            if not body['note'].strip():
                raise HTTPException(422, 'platform_check_note_required')
            if intent.version != body['version'] or task.status != 'uncertain':
                raise HTTPException(409, 'only_current_uncertain_result_can_be_resolved')
            receipt = session.get(TaskSubmission, write_receipt_key(task))
            if not receipt:
                raise HTTPException(409, 'write_receipt_missing')
            result = saved_write_outcome(receipt)
            if body['outcome'] == 'done':
                if dict(result.related_ids).get('stage') == 'conversation':
                    raise HTTPException(409, 'conversation_creation_is_not_a_sent_message')
                obj = body['platform_object_id'].strip()
                snapshot = json.loads(intent.snapshot_json)
                if obj in {snapshot['comment_ref']['comment_id'], dict(result.related_ids).get('conversation_id')} and obj:
                    raise HTTPException(422, 'new_reply_or_message_id_required')
                if not obj:
                    raise HTTPException(422, 'platform_reply_or_message_id_required')
                result = replace(result, state=WriteState.CONFIRMED,
                    result_id=body['platform_object_id'].strip(), reason='manually_reconciled',
                    submission_state='submitted', evidence=result.evidence + ('manual_platform_object_check:' + body['note'],))
                finish_platform_write(session, task, result)
            # Canceling uncertainty never asserts "not sent" and never removes its receipt.
            task.status = body['outcome']; task.error = '已人工核对：' + body['note']
            task.done_at = datetime.utcnow() if body['outcome'] == 'done' else None
            task.result = result.result_id; task.scheduled_at = None
            session.add(task)
            session.add(RiskAdminAudit(action='task_result_resolved', account_id=task.account_id,
                actor=actor, detail=drafts.packed({'intent_id': iid, **body})))
            session.flush()
            return drafts.detail(session, intent, engine)
        return submit_once(session, request=request, scope=f'interaction-reconcile:{iid}',
                           body=body, create=apply)[0]
