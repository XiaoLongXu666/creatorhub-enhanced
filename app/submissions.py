"""Durable task creation and single-attempt platform execution receipts."""
from __future__ import annotations

import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from .models import (TaskSubmission, PublishTask, AccountActionTask, CommentRule,
                     DmAutoReplyRule, KeywordCollectionJob, InteractionBatch)

_MODELS = {"publish": PublishTask, "repost": PublishTask,
           "account-action": AccountActionTask, "comment-rule": CommentRule,
           "dm-rule": DmAutoReplyRule, "collection": KeywordCollectionJob,
           "interaction-batch": InteractionBatch}


def _identity(request, scope, body):
    key = request.headers.get("idempotency-key", "") if request else ""
    if not key:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{15,127}", key):
        raise HTTPException(422, "Idempotency-Key 须为 16–128 位字母、数字或 . _ : -")
    digest = hashlib.sha256(f"{scope}\0{key}".encode()).hexdigest()
    values = body.model_dump(mode="json") if hasattr(body, "model_dump") else body
    payload_hash = hashlib.sha256(json.dumps(
        values, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        allow_nan=False).encode()).hexdigest()
    return digest, payload_hash


def _replay(session, row, payload_hash):
    if row.payload_hash != payload_hash:
        raise HTTPException(409, "该提交编号已用于其他内容，请核对原任务后新建提交")
    if row.resource_table:
        model = next((model for model in _MODELS.values()
                      if model.__tablename__ == row.resource_table), None)
        resource = session.get(model, row.resource_id) if model else None
        if resource is None or resource.created_at != row.resource_created_at:
            raise HTTPException(410, "原提交对应的记录已删除，请核对列表；再次点击提交将新建任务")
    return {**json.loads(row.response_json), "replayed": True}


def replay_if_exists(session, *, request, scope, body):
    identity = _identity(request, scope, body)
    if identity:
        digest, payload_hash = identity
        existing = session.get(TaskSubmission, digest)
        if existing:
            return _replay(session, existing, payload_hash)
    return None


def submit_once(session, *, request, scope: str, body, create):
    """Return (receipt, created). The callback must not commit or call a platform.

    Existing API clients may omit the key. UI clients reuse one key until a
    submission has a confirmed result. Different intentional submissions use
    new keys, even when the content is identical. Receipts are not auto-expired.
    """
    identity = _identity(request, scope, body)
    if identity is None:
        payload = create()
        session.commit()
        return payload, True
    digest, payload_hash = identity
    existing = session.get(TaskSubmission, digest)
    if existing:
        return _replay(session, existing, payload_hash), False
    receipt = TaskSubmission(digest=digest, scope=scope, payload_hash=payload_hash)
    session.add(receipt)
    try:
        # UNIQUE arbitration occurs before creating the task. A loser waits for
        # the winner's entire transaction and then reads its durable receipt.
        session.flush()
    except IntegrityError:
        session.rollback()
        existing = session.get(TaskSubmission, digest)
        if existing is None:
            raise
        return _replay(session, existing, payload_hash), False
    payload = create()
    model = _MODELS.get(scope.split(":", 1)[0])
    if model is not None:
        resource = session.get(model, payload.get("id", payload.get("task_id")))
        if resource is not None:
            receipt.resource_table = model.__tablename__
            receipt.resource_id = resource.id
            receipt.resource_created_at = resource.created_at
    receipt.response_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    session.add(receipt)
    session.commit()
    return payload, True


# Execution receipts reuse TaskSubmission, with a namespace separate from queue
# creation. They survive status edits/restarts and are never auto-expired.
def write_receipt_key(row):
    return hashlib.sha256(
        f'platform-write:{row.__tablename__}:{row.id}:{row.created_at.isoformat()}'.encode()).hexdigest()


def saved_write_outcome(receipt):
    from .platforms.interaction import WriteOutcome, WriteState
    payload = json.loads(receipt.response_json)
    payload['state'] = WriteState(payload['state'])
    payload['evidence'] = tuple(payload.get('evidence', ()))
    payload['related_ids'] = tuple(tuple(v) for v in payload.get('related_ids', ()))
    return WriteOutcome(**payload)


def write_payload_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def claim_platform_write(session, row, operation, transport, *, payload=None):
    """Atomically claim an existing approved task, before any external operation.

    Return (claimed, outcome). A receipt, even uncertain or rejected, never grants
    another attempt. Review/reconciliation must precede a new intentional task.
    """
    from dataclasses import asdict
    from sqlalchemy import update
    from .platforms.interaction import WriteOutcome, WriteState
    key = write_receipt_key(row)
    # Includes sender/target/content, never credentials or transient task status.
    body = payload or {k: getattr(row, k, '') for k in (
        'platform', 'account_id', 'aweme_id', 'target_comment_id',
        'target_uid', 'target_sec_uid', 'conv_id', 'content')}
    digest = write_payload_hash(body)
    existing = session.get(TaskSubmission, key)
    if existing:
        if existing.payload_hash != digest:
            return False, WriteOutcome(WriteState.NOT_SUBMITTED, row.platform, operation,
                                       transport, reason='task_payload_conflict')
        return False, saved_write_outcome(existing)
    if getattr(row, 'interaction_hold', False):
        return False, WriteOutcome(WriteState.NOT_SUBMITTED, row.platform, operation,
                                   transport, reason='interaction_draft_hold')
    if row.status != 'pending':
        return False, WriteOutcome(WriteState.NOT_SUBMITTED, row.platform, operation,
                                   transport, reason=f'task_{row.status}')
    initial = WriteOutcome(WriteState.UNCERTAIN, row.platform, operation, transport,
                           reason='execution_in_progress_or_interrupted',
                           evidence=('durable_task_claim',))
    receipt = TaskSubmission(digest=key, scope='platform-write', payload_hash=digest,
        resource_table=row.__tablename__, resource_id=row.id, resource_created_at=row.created_at,
        response_json=json.dumps(asdict(initial), ensure_ascii=False))
    try:
        session.add(receipt)
        session.flush()  # unique arbitration before external work
        claimed = session.exec(update(type(row)).where(
            type(row).id == row.id, type(row).status == 'pending',
            type(row).account_id == row.account_id,
            type(row).platform == row.platform).values(status='doing'))
        if claimed.rowcount != 1:
            session.rollback()
            return False, WriteOutcome(WriteState.NOT_SUBMITTED, row.platform, operation,
                                       transport, reason='task_claim_lost')
        session.commit()
        return True, initial
    except IntegrityError:
        session.rollback()
        existing = session.get(TaskSubmission, key)
        if existing is None:
            raise
        if existing.payload_hash != digest:
            return False, WriteOutcome(WriteState.NOT_SUBMITTED, row.platform, operation,
                                       transport, reason='task_payload_conflict')
        return False, saved_write_outcome(existing)


def finish_platform_write(session, row, outcome):
    from dataclasses import asdict
    receipt = session.get(TaskSubmission, write_receipt_key(row))
    if receipt:
        receipt.response_json = json.dumps(asdict(outcome), ensure_ascii=False)
        session.add(receipt)
