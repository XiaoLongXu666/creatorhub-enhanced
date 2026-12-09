"""Explicit browser-only adapter for explicitly released interaction intents."""
from dataclasses import replace

from .interaction_adapters import LegacyInteractionAdapter
from .interaction import WriteOutcome, WriteState, CapabilityStatus, capability
from ..browser.interaction_identity import PageIdentityGuard


def execution_route(platform, operation, account):
    """Allow an implemented strict executor to CHECK the live webpage.

    This is not a CapabilityVerification and never enables the legacy/API path.
    Unknown, restricted and unimplemented operations remain disabled. Permission
    to write is established by live identity/target/entry/request guards later.
    """
    cap = capability(platform, operation, 'browser')
    reason = ''
    if platform not in {'douyin', 'xhs'} or operation not in {'comments.reply_exact', 'dm.send_first'}:
        reason = 'browser_operation_not_implemented'
    elif cap.status not in {CapabilityStatus.IMPLEMENTED, CapabilityStatus.VERIFIED}:
        reason = cap.reason or 'browser_operation_not_implemented'
    elif account is None or account.platform != platform or not account.id or account.status != 'active':
        reason = 'sender_unavailable_or_changed'
    return {'enabled': not reason, 'effective_mode': 'browser' if not reason else 'unavailable',
            'fallback': 'none', 'reason': reason, 'runtime_check_required': True}


class BrowserInteractionAdapter(LegacyInteractionAdapter):
    explicit_transport = 'browser'
    record_progress = None

    def __init__(self, account, *args, xhs_note_source='pc_feed', **kwargs):
        self.platform = account.platform
        self.xhs_note_source = xhs_note_source
        if self.platform not in {'douyin', 'xhs'}:
            raise ValueError('browser_platform_not_supported')
        super().__init__(account, *args, **kwargs)

    def _check_transport(self, r):
        route = execution_route(r.platform, r.operation, self.account)
        if r.transport != 'browser' or not route['enabled']:
            raise ValueError(route['reason'] or 'explicit_browser_transport_required')

    async def execute(self, r, *, before_submit=None):
        self._guard(r)
        guard = PageIdentityGuard(self.account, exact_reply=r.operation == 'comments.reply_exact')
        attempted = False
        outcomes = []
        def finish(outcome):
            return replace(outcome, evidence=outcome.evidence + guard.diagnostic_evidence())

        async def submit():
            nonlocal attempted
            await guard.validate()
            if r.operation == 'dm.send_first':
                await guard.check_contact_restrictions()
            if before_submit:
                before_submit()
            attempted = True
        try:
            if r.operation == 'dm.send_first':
                from ..browser.interaction_dm import send_browser_dm
                return finish(await send_browser_dm(self.manager, self.identity, self.account, r,
                    guard=guard, before_submit=submit, record_progress=self.record_progress))
            if r.operation != 'comments.reply_exact':
                raise ValueError('browser_operation_not_supported')
            if self.platform == 'douyin':
                from ..browser.fetcher import post_comment_browser
                ok, error = await post_comment_browser(self.manager, self.identity,
                    r.comment.work_id, r.text, target_comment_id=r.comment.comment_id,
                    require_reply=True, on_submit=submit, on_outcome=outcomes.append,
                    prepare_page=guard.prepare)
            else:
                from .xhs.browser_writes import comment_xhs_browser
                value = await comment_xhs_browser(self.manager, self.identity,
                    r.comment.work_id, r.xsec_token, r.text, target_comment_id=r.comment.comment_id,
                    root_comment_id=r.comment.root_comment_id or r.comment.parent_comment_id,
                    xsec_source=self.xhs_note_source,
                    on_submit=submit, on_outcome=outcomes.append, prepare_page=guard.prepare, strict=True)
                ok, error = value.status == 'success', value.error
            if outcomes:
                return finish(outcomes[-1])
            return finish(WriteOutcome(WriteState.UNCERTAIN if attempted or ok else WriteState.NOT_SUBMITTED,
                                r.platform, r.operation, 'browser', reason=error or 'missing_reply_evidence'))
        except Exception as exc:
            return finish(WriteOutcome(WriteState.UNCERTAIN if attempted else WriteState.NOT_SUBMITTED,
                r.platform, r.operation, 'browser', reason=str(exc) if isinstance(exc, ValueError) else type(exc).__name__))
        finally:
            await guard.close()
