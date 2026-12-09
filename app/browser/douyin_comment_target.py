"""Bounded, read-only comment lookup. Never bind by text, nickname or list order."""
import asyncio
import json
import time
from urllib.parse import urlsplit

from ..platforms.write_evidence import exact_comment_selector


ROWS = '[data-e2e="comment-item"],[data-comment-id]'

# Some page variants keep cid in the row's React props rather than in HTML.
# Read only the current row's committed props and its owning components. Do not
# search descendants, children arrays, sibling fibers, alternate trees or stores:
# finding an ID somewhere in a list is not evidence that this row owns that ID.
_BINDING = r"""
const rowSelector = '[data-e2e="comment-item"],[data-comment-id]';
const scalar = v => typeof v === 'string' ? v : Number.isSafeInteger(v) ? String(v) : '';
const visible = el => !!el.getClientRects().length &&
  getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
function binding(el) {
  const ids = new Set(), works = new Set();
  let fromProps = false;
  const attr = el.getAttribute('data-comment-id');
  if (attr) ids.add(attr);
  const work = el.getAttribute('data-aweme-id');
  if (work) works.add(work);
  function read(props) {
    if (!props || typeof props !== 'object') return;
    for (const obj of [props, props.comment, props.commentInfo, props.commentData, props.item]) {
      if (!obj || typeof obj !== 'object' || Array.isArray(obj)) continue;
      const cid = scalar(obj.cid || obj.comment_id);
      if (!cid) continue;
      ids.add(cid); fromProps = true;
      const wid = scalar(obj.aweme_id);
      if (wid) works.add(wid);
    }
  }
  for (const key of Object.keys(el)) {
    if (key.startsWith('__reactProps$')) read(el[key]);
    if (key.startsWith('__reactFiber$')) {
      let fiber = el[key];
      for (let depth = 0; fiber && depth < 8; depth++, fiber = fiber.return) {
        // Crossing another DOM element would borrow a parent/list's identity.
        if (fiber.stateNode && fiber.stateNode.nodeType === 1 && fiber.stateNode !== el) break;
        read(fiber.memoizedProps);
      }
    }
  }
  return {ids: [...ids], works: [...works], fromProps};
}
function matches(b, args) {
  return b.ids.length === 1 && b.ids[0] === args.comment_id &&
    b.works.every(id => id === args.work_id);
}
"""

SCAN = '(args) => {' + _BINDING + r"""
  const rows = [...document.querySelectorAll(rowSelector)];
  const result = {rows: rows.length, identified: 0, matches: [], conflicts: 0, keys: [],
                  truncated: rows.length > 2000};
  for (let index = 0; index < Math.min(rows.length, 2000); index++) {
    const el = rows[index];
    if (!visible(el)) continue;
    const b = binding(el);
    if (b.ids.length) result.identified++;
    if (b.ids.length === 1 && b.works.every(id => id === args.work_id)) result.keys.push(b.ids[0]);
    if (b.ids.includes(args.comment_id) && !matches(b, args)) result.conflicts++;
    if (matches(b, args)) result.matches.push({index, mode: b.fromProps ? 'row_props' : 'attribute'});
  }
  return result;
}"""

CHECK = '(el, args) => {' + _BINDING + r"""
  return el.isConnected && visible(el) && matches(binding(el), args);
}"""

REPLY_CHECK = '(el, args) => {' + _BINDING + r"""
  const owner = el.closest(rowSelector);
  return el.isConnected && visible(el) && !!owner && matches(binding(owner), args);
}"""


class DouyinCommentTarget:
    def __init__(self, work_id, comment_id):
        exact_comment_selector(comment_id)  # retain the existing ID validation
        self.args = {'work_id': work_id, 'comment_id': comment_id}
        self.target = None
        self.mode = ''
        self.info = {'rows': 0, 'identified': 0, 'matches': 0, 'conflicts': 0,
                     'scrolls': 0, 'panel_opened': False, 'binding_mode': '', 'reason': '',
                     'execution_world': 'page', 'unique_seen': 0, 'stop_reason': '',
                     'elapsed_seconds': 0, 'max_scrolls': 100, 'timeout_seconds': 150,
                     'scroll_container': '', 'at_end': None}

    def evidence(self):
        # Counts and strategy only, never raw DOM, comment text or user details.
        return ('comment_target_check:' + json.dumps(self.info, ensure_ascii=False, sort_keys=True),)

    def _work_matches(self, page):
        url = urlsplit(page.url)
        return (url.scheme == 'https' and url.hostname == 'www.douyin.com'
                and url.path.rstrip('/') == '/video/' + self.args['work_id'])

    async def find(self, page, scroll_script, *, max_scrolls=100, settle_ms=1200,
                   timeout_seconds=150):
        # This is still one pre-submit read, not a retry of a platform write.
        # A hard deadline also covers a hung DOM evaluation or panel click.
        max_scrolls = max(0, min(int(max_scrolls), 100))
        timeout_seconds = max(0.01, min(float(timeout_seconds), 150))
        self.info.update(max_scrolls=max_scrolls, timeout_seconds=timeout_seconds)
        started = time.monotonic()
        try:
            return await asyncio.wait_for(self._find(page, scroll_script, max_scrolls,
                                                     settle_ms), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            self.info.update(reason='comment_target_search_limit', stop_reason='timeout')
            return None
        finally:
            self.info['elapsed_seconds'] = round(time.monotonic() - started, 1)

    async def _find(self, page, scroll_script, max_scrolls, settle_ms):
        panel_checked = False
        seen = set()
        previous = motion = None
        idle = 0
        for attempt in range(max_scrolls + 1):
            if not self._work_matches(page):
                self.info['reason'] = 'comment_target_work_page_mismatch'
                return None
            # Patchright defaults to an isolated world: DOM is shared, but
            # React's node properties are not. These two read-only expressions
            # must use the page world; keep all other browser defaults intact.
            scan = await page.evaluate(SCAN, self.args, isolated_context=False)
            if not isinstance(scan, dict):
                self.info['reason'] = 'comment_target_dom_unavailable'
                return None
            found = scan['matches']
            keys = scan.get('keys', [])
            seen.update(keys)
            self.info.update(rows=scan['rows'], identified=scan['identified'],
                             matches=len(found), conflicts=scan['conflicts'], unique_seen=len(seen))
            if scan['truncated']:
                self.info.update(reason='comment_target_search_limit', stop_reason='row_limit')
                return None
            if scan['conflicts'] or len(found) > 1:
                self.info['reason'] = 'comment_target_binding_ambiguous'
                return None
            if len(found) == 1:
                match = found[0]
                self.target = page.locator(ROWS).nth(match['index'])
                self.mode = match['mode']
                self.info['binding_mode'] = match['mode']
                if await self.validate(page):
                    self.info['stop_reason'] = 'matched'
                    return self.target
                self.info['reason'] = 'comment_target_changed_before_reply'
                return None
            progress = (scan['rows'], scan['identified'], tuple(keys))
            # Unchanged DOM while moving within a loaded page is normal. Stop
            # only after repeated stationary bottom checks with no new IDs.
            if (isinstance(motion, dict) and motion.get('at_end')
                    and motion.get('before') == motion.get('after') and progress == previous):
                idle += 1
            else:
                idle = 0
            # A cold document can be stationary before the comment SPA mounts.
            # Give initial hydration up to twelve bounded read waits; loaded
            # lists retain the existing four stationary-bottom checks.
            if idle >= 4 and (scan['rows'] or attempt >= 12):
                self.info['stop_reason'] = 'no_progress'
                break
            if not scan['rows'] and not panel_checked:
                # One explicit comment-panel control only; no arbitrary button.
                entry = page.locator('[data-e2e="comment-icon"]')
                if await entry.count() == 1 and await entry.is_visible():
                    panel_checked = True
                    await entry.click(timeout=4000)
                    self.info['panel_opened'] = True
                    await page.wait_for_timeout(settle_ms)
                    continue
            if attempt == max_scrolls:
                self.info['stop_reason'] = 'scroll_limit'
                break
            # Reuse the collector's scroll container, but advance a viewport
            # rather than skipping straight to the bottom of a virtual list.
            previous = progress
            motion = await page.evaluate(scroll_script, True)
            if isinstance(motion, dict):
                self.info.update(scroll_container=motion.get('container', ''), at_end=motion.get('at_end'))
            self.info['scrolls'] += 1
            await page.wait_for_timeout(settle_ms)
        self.info['reason'] = ('comment_target_not_loaded' if not self.info['rows'] else
                               'comment_target_id_unavailable' if not self.info['identified'] else
                               'comment_target_loading_stalled' if self.info['stop_reason'] == 'no_progress' else
                               'comment_target_search_limit')
        return None

    async def validate(self, page):
        if not self._work_matches(page) or self.target is None:
            return False
        return await self.target.count() == 1 and bool(await self.target.evaluate(
            CHECK, self.args, isolated_context=False))

    async def reply_entry(self):
        """Nested child rows may also say 回复; only the exact row owns its control."""
        if self.target is None:
            return None
        entries = self.target.get_by_text('回复', exact=True)
        count = await entries.count()
        if count > 32:
            return None
        owned = []
        for index in range(count):
            entry = entries.nth(index)
            if (await entry.is_visible() and await entry.is_enabled()
                    and await entry.evaluate(REPLY_CHECK, self.args, isolated_context=False)):
                owned.append(entry)
        return owned[0] if len(owned) == 1 else None
