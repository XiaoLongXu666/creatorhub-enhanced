"""Opt-in execution of existing tasks; no scheduler, endpoint, or new queue."""
from dataclasses import asdict, replace
from datetime import datetime

from ..db import get_session
from ..models import AccountActionTask, CommentTask, TaskSubmission
from ..platforms.interaction import WriteOutcome, WriteState
from ..risk import OperationKind
from ..submissions import (claim_platform_write, finish_platform_write,
                           saved_write_outcome, write_receipt_key, write_payload_hash)


async def execute_interaction_task(engine, task_id, request, adapter, *, validate=None):
    from ..mall.platforms import require_platform, require_account
    require_platform(request.platform)
    require_account(request.account_id)
    comment = request.operation == 'comments.reply_exact'
    if not comment and request.operation not in {'dm.ensure_conversation', 'dm.send_existing', 'dm.send_first'}:
        raise ValueError('not a task write operation')
    model = CommentTask if comment else AccountActionTask
    kind = OperationKind.COMMENT if comment else OperationKind.DM
    def blocked(reason, *, category=""):
        return WriteOutcome(WriteState.NOT_SUBMITTED, request.platform,
                            request.operation, request.transport, reason=reason, error_category=category)
    def defer(session, task, reason, decision=None):
        # Only before a durable claim: waiting is not a retry of a platform write.
        if validate is None:
            return blocked(reason)
        engine._defer_row(task, reason, getattr(decision, 'next_allowed_at', None),
                          signal=getattr(decision, 'signal', ''))
        session.add(task); session.commit()
        return blocked(reason, category='deferred')
    # Reuse the engine's global/network/account locks and risk budgets.
    async with engine.operation_guard(request.account_id, kind):
        with get_session() as session:
            task = session.get(model, task_id)
            if task is None:
                return blocked('task_missing')
            if (task.account_id, task.platform) != (request.account_id, request.platform):
                return blocked('task_account_mismatch')
            payload = asdict(request)
            for key in ('ticket', 'xsec_token', 'transport'):
                payload.pop(key, None)
            receipt = session.get(TaskSubmission, write_receipt_key(task))
            if receipt:
                if receipt.payload_hash != write_payload_hash(payload):
                    return blocked("task_payload_conflict")
                return saved_write_outcome(receipt)  # even if caller changed channel/status
            if validate is not None:
                try:
                    validate(session, task)
                except ValueError as exc:
                    return blocked(str(exc))
            if task.status != 'pending':
                return blocked(f'task_{task.status}')
            deferred = engine._task_deferral(task)
            if deferred:
                return blocked(deferred['error'], category='deferred')
            if task.scheduled_at and task.scheduled_at > datetime.utcnow():
                return blocked('task_scheduled', category='deferred')
            if comment:
                if not request.comment or (task.aweme_id, task.target_comment_id, task.content) != (
                        request.comment.work_id, request.comment.comment_id, request.text):
                    return blocked('task_comment_mismatch')
            elif (task.action != 'send_dm' or not request.user
                  or (task.target_uid, task.target_sec_uid) != (request.user.uid, request.user.sec_uid)
                  or task.content != request.text or task.conv_id != request.conversation_id):
                return blocked('task_user_or_conversation_mismatch')
            account = engine._load_account(request.account_id)
            if account is None or account.platform != request.platform or account.status != 'active':
                return blocked('account_unavailable')
            if (adapter.account_id, adapter.platform) != (account.id, account.platform):
                return blocked('adapter_account_mismatch')
            gate = engine._comment_gate_error(account.id) if comment else engine._action_gate_error(
                account.id, task.min_gap_seconds, task.action)
            if gate:
                return defer(session, task, gate, engine.risk.preflight(account.id, kind, read_only=True))
            if comment:
                cap = engine.cfg.engine.comment_daily_cap_per_account
                if cap > 0 and engine._acct_today_count(session, account.id) >= cap:
                    return defer(session, task, 'daily_comment_limit')
            error = engine._native_write_environment_error(account, headed=True,
                browser_mode=request.transport == 'browser')
            if error or engine._proxy_bad(account):
                return defer(session, task, error or 'proxy_unavailable')
            decision = engine.risk.preflight(account.id, kind)
            if not decision.allowed:
                return defer(session, task, decision.reason, decision)
            # Adapter rechecks capability and current identity before dispatch too.
            try:
                adapter._guard(request)
            except ValueError as exc:
                return blocked(str(exc))
            claimed, previous = claim_platform_write(session, task, request.operation,
                                                       request.transport, payload=payload)
            if not claimed:
                return previous
        def before_submit():
            from ..mall.guard import require
            require("interactions")
            require_platform(request.platform)
            require_account(request.account_id)
            with get_session() as check:
                current = check.get(model, task_id)
                if current is None or current.status != 'doing' or current.account_id != request.account_id or current.platform != request.platform:
                    raise ValueError('task_canceled_or_binding_changed')
                if getattr(current, 'rule_id', None) or getattr(current, 'source_rule_id', None):
                    require('automation')
                if validate is not None:
                    validate(check, current)
                if engine._task_deferral(current):
                    raise ValueError('task_deferred_before_submit')
                if current.content != request.text:
                    raise ValueError('task_content_changed')
                if comment and (current.aweme_id, current.target_comment_id) != (request.comment.work_id, request.comment.comment_id):
                    raise ValueError('task_target_changed')
                if not comment and (current.target_uid, current.target_sec_uid) != (request.user.uid, request.user.sec_uid):
                    raise ValueError('task_target_changed')
                latest = engine._load_account(request.account_id)
                if (latest is None or latest.platform != request.platform or latest.status != 'active'
                        or (latest.uid, latest.sec_uid) != (adapter.account.uid, adapter.account.sec_uid)):
                    raise ValueError('account_binding_changed')
                if validate is not None:
                    gate = (engine._comment_gate_error(latest.id, read_only=True) if comment else
                            engine._action_gate_error(latest.id, current.min_gap_seconds, current.action, read_only=True))
                    if gate:
                        raise ValueError(gate)
                if not engine.risk.preflight(request.account_id, kind).allowed:
                    raise ValueError('risk_blocked_before_submit')
        def record_progress(outcome):
            with get_session() as check:
                current = check.get(model, task_id)
                if current is None or current.status != 'doing':
                    raise ValueError('task_canceled_during_browser_write')
                finish_platform_write(check, current, outcome)
                check.commit()
        if hasattr(adapter, 'record_progress'):
            adapter.record_progress = record_progress
        # No retry on cancellation, exceptions, or process death: durable claim remains uncertain.
        try:
            result = await adapter.execute(request, before_submit=before_submit)
        except Exception as exc:
            result = WriteOutcome(WriteState.UNCERTAIN, request.platform, request.operation,
                                  request.transport, reason=type(exc).__name__, error_category='executor')
        if result.requires_reconciliation:
            result = replace(result, related_ids=tuple(
                (k, v) for k, v in result.related_ids if k != 'attempt_finished_at') +
                (('attempt_finished_at', datetime.utcnow().isoformat()),))
        with get_session() as session:
            task = session.get(model, task_id)
            if task is not None:
                if validate is not None and task.status in {'done', 'canceled'}:
                    existing = session.get(TaskSubmission, write_receipt_key(task))
                    if existing:
                        return saved_write_outcome(existing)
                finish_platform_write(session, task, result)
                # Do not start sending after a confirmed conversation creation.
                canceled = task.status == 'canceled'
                task.status = ('canceled' if canceled and result.state == WriteState.NOT_SUBMITTED else
                               'draft' if request.operation == 'dm.ensure_conversation' and result.ok else
                               'done' if result.ok else 'uncertain' if result.requires_reconciliation else 'failed')
                task.result, task.error, task.method = result.result_id, result.reason, result.transport
                task.scheduled_at = None
                task.done_at = datetime.utcnow() if result.ok else None
                if request.operation == 'dm.ensure_conversation' and result.result_id:
                    task.conv_id = result.result_id
                elif not comment and dict(result.related_ids).get('conversation_id'):
                    task.conv_id = dict(result.related_ids)['conversation_id']
                session.add(task)
                session.commit()
        if result.ok:
            engine.risk.record_success(request.account_id, kind)
        elif result.state == WriteState.REJECTED:
            engine.risk.record_failure(request.account_id, kind, result.reason)
        return result
