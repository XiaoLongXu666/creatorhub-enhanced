"""Read a native conversation row's own identity; never select by nickname."""

ROWS = '[data-e2e="conversation-item"]'
BINDING = r"""
const scalar = v => typeof v === 'string' ? v : Number.isSafeInteger(v) ? String(v) : '';
function matches(el, args) {
  if (!el.isConnected || !el.getClientRects().length || getComputedStyle(el).visibility === 'hidden') return false;
  const seen = new Set();
  function read(props) {
    const c = props && props.conversation;
    if (!c || typeof c !== 'object') return;
    // Native getters are used by the rendered row. Do not enumerate stores,
    // children, alternate fibers, tickets, or unrelated participants.
    const id = scalar(c.id), uid = scalar(c.toParticipantUserId), sec = scalar(c.toParticipantSecUserId);
    if (id || uid || sec) seen.add(JSON.stringify([id, uid, sec]));
  }
  for (const key of Object.keys(el)) {
    if (key.startsWith('__reactProps$')) read(el[key]);
    if (key.startsWith('__reactFiber$')) {
      let f = el[key];
      for (let depth = 0; f && depth < 8; depth++, f = f.return) {
        if (f.stateNode && f.stateNode.nodeType === 1 && f.stateNode !== el) break;
        read(f.memoizedProps);
      }
    }
  }
  return seen.size === 1 && seen.has(JSON.stringify([args.conversation_id, args.uid, args.sec_uid]));
}
"""
CHECK = '(el, args) => {' + BINDING + 'return matches(el, args);}'
SCAN = '(args) => {' + BINDING + r"""
  const rows = [...document.querySelectorAll('[data-e2e="conversation-item"]')];
  if (rows.length > 200) return null;
  return rows.map((row, index) => matches(row, args) ? index : -1).filter(i => i >= 0);
}"""


async def open_existing_conversation(page, request):
    from .interaction_dm import unique
    panel = await unique(page, ['[data-e2e="im-dialog"]'])
    if panel is None:
        entry = None
        for _ in range(32):
            entry = await unique(page, ['[data-e2e="im-entry"]'])
            if entry is not None:
                break
            await page.wait_for_timeout(250)
        if entry is None:
            raise ValueError('web_dm_entry_unavailable')
        await entry.click(timeout=4000)
    args = dict(conversation_id=request.conversation_id, uid=request.user.uid,
                sec_uid=request.user.sec_uid)
    for _ in range(32):
        indexes = await page.evaluate(SCAN, args, isolated_context=False)
        if indexes is None or len(indexes) > 1:
            raise ValueError('existing_conversation_identity_conflict')
        if indexes:
            row = page.locator(ROWS).nth(indexes[0])
            if not await row.evaluate(CHECK, args, isolated_context=False):
                raise ValueError('existing_conversation_identity_conflict')
            await row.click(timeout=4000)
            return
        await page.wait_for_timeout(250)
    raise ValueError('existing_conversation_not_found')
