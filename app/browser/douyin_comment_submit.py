"""Find the unique submit control belonging to the filled comment editor.

DOM reads only. The caller retains the sole click and exact-request write guard.
"""
import asyncio
import json
import time


FIND = r"""(editor) => {
  const info = {scope_depth: 0, visible_candidates: 0, enabled: false, label: '',
                reason: 'comment_submit_not_found'};
  const result = button => ({button, info});
  const visible = el => !!el.getClientRects().length &&
    getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
  if (!editor.isConnected || !visible(editor)) {
    info.reason = 'comment_editor_unavailable'; return result(null);
  }
  if (!(editor.value ?? editor.innerText ?? '').trim()) {
    info.reason = 'comment_content_not_ready'; return result(null);
  }
  const label = el => (el.value || el.innerText || el.getAttribute('aria-label') || '').trim();
  const explicit = el => el.matches('button,[role="button"],input[type="submit"],[data-e2e="comment-publish"],[data-e2e="comment-submit"]');
  // Observed native comment composer (2026-11-08): an unlabelled span with
  // the circular up-arrow SVG, alongside mention/emoji controls. Require both
  // the comment toolbar and this exact glyph; never choose an arbitrary SVG.
  const nativeArrow = el => el.matches('span') && !!el.closest('.commentInput-right-ct') &&
    !!el.querySelector('svg path[d^="M17.5 30C23.851 30 29 24.851 29 18.5S23.851 7 17.5 7"]');
  let scope = editor.parentElement;
  for (let depth = 1; scope && depth <= 8; depth++, scope = scope.parentElement) {
    if (scope === document.body || scope === document.documentElement) break;
    info.scope_depth = depth;
    const editors = [...scope.querySelectorAll('[contenteditable="true"],textarea,input:not([type]),input[type="text"]')].filter(visible);
    if (editors.length !== 1 || editors[0] !== editor) {
      info.reason = 'comment_submit_scope_ambiguous'; return result(null);
    }
    const nodes = [...scope.querySelectorAll('button,[role="button"],input[type="submit"],[data-e2e="comment-publish"],[data-e2e="comment-submit"],span,div')];
    if (nodes.length > 300) { info.reason = 'comment_submit_scope_ambiguous'; return result(null); }
    const raw = nodes.filter(el => visible(el) && !el.contains(editor) && !editor.contains(el) &&
      !el.closest('a[href]') && (/^(发送|发布)$/.test(label(el)) ||
        el.matches('[data-e2e="comment-publish"],[data-e2e="comment-submit"]') || nativeArrow(el)));
    // A button and its label span are one control, not two candidates. Prefer
    // the semantic control, otherwise its innermost exact label (normal click).
    const mapped = [...new Set(raw.map(el => {
      for (let parent = el; parent && parent !== scope; parent = parent.parentElement) {
        if (raw.includes(parent) && explicit(parent)) return parent;
      }
      return el;
    }))];
    const candidates = mapped.filter(el => explicit(el) || !mapped.some(other => other !== el && el.contains(other)));
    info.visible_candidates = candidates.length;
    if (!candidates.length) continue;
    if (candidates.length !== 1) { info.reason = 'comment_submit_ambiguous'; return result(null); }
    const button = candidates[0];
    info.label = /^(发送|发布)$/.test(label(button)) ? label(button) : nativeArrow(button) ? 'comment-send-arrow' : 'comment-control';
    for (let el = button; el; el = el.parentElement) {
      if (el.disabled || el.getAttribute('aria-disabled') === 'true' ||
          getComputedStyle(el).pointerEvents === 'none') {
        info.reason = 'comment_submit_disabled'; return result(null);
      }
      if (el === scope) break;
    }
    info.enabled = true; info.reason = '';
    return result(button);
  }
  return result(null);
}"""

CHECK = '(editor, button) => { const result = (' + FIND + ')(editor); return !!button && result.button === button && result.info.enabled; }'


class DouyinCommentSubmit:
    def __init__(self):
        self.button = None
        self.started = False
        self.info = {'reason': 'comment_submit_not_found', 'scope_depth': 0,
                     'visible_candidates': 0, 'enabled': False, 'label': '', 'waited_seconds': 0}

    def evidence(self):
        if not self.started:
            return ()
        return ('comment_submit_check:' + json.dumps(self.info, ensure_ascii=False, sort_keys=True),)

    async def find(self, editor, *, timeout_ms=8000):
        self.started = True
        started = time.monotonic()
        try:
            return await asyncio.wait_for(self._find(editor), timeout=max(0.01, min(timeout_ms, 8000) / 1000))
        except asyncio.TimeoutError:
            return None
        finally:
            self.info['waited_seconds'] = round(time.monotonic() - started, 1)

    async def _find(self, editor):
        while True:
            handle = await editor.evaluate_handle(FIND)
            candidate = None
            retained = False
            try:
                self.info.update(await handle.evaluate('(result) => result.info'))
                candidate = await handle.get_property('button')
                button = candidate.as_element()
                if button is not None and await button.is_visible() and await button.is_enabled():
                    self.button = button  # retain this exact node through the sole click
                    retained = True
                    return button
                if button is not None:
                    self.info.update(enabled=False, reason='comment_submit_not_ready')
            finally:
                if candidate is not None and not retained:
                    await candidate.dispose()
                await handle.dispose()
            if self.info['reason'] in {'comment_submit_scope_ambiguous', 'comment_submit_ambiguous',
                                       'comment_editor_unavailable'}:
                return None
            await asyncio.sleep(0.25)  # wait for rendering/enabling; never click or refill

    async def validate(self, editor):
        if self.button is None or not await editor.evaluate(CHECK, self.button):
            self.info['reason'] = 'comment_submit_changed'
            return False
        return True

    async def close(self):
        if self.button is not None:
            await self.button.dispose()
