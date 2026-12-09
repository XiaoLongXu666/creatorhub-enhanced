"""Comment ID binding with synthetic DOM/props and mocked Playwright only."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.browser.douyin_comment_target import CHECK, ROWS, SCAN, DouyinCommentTarget


# No browser, network, DOM library or logged-in profile. Execute the actual
# binding JS against small explicit fixtures, including hostile/ambiguous rows.
NODE = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
global.getComputedStyle = el => ({visibility: el.hidden ? 'hidden' : 'visible', display: 'block'});
const rows = input.rows.map(spec => {
  const el = {nodeType: 1, isConnected: true, hidden: !!spec.hidden,
    getClientRects: () => spec.hidden ? [] : [{}],
    getAttribute: name => (spec.attrs || {})[name] || null};
  if (spec.props) el.__reactProps$fixture = spec.props;
  if (spec.fibers) {
    let next = null;
    for (let i = spec.fibers.length - 1; i >= 0; i--) {
      const fiber = spec.fibers[i];
      next = {memoizedProps: fiber.props, return: next,
        stateNode: fiber.parentDOM ? {nodeType: 1} : i === 0 ? el : null,
        alternate: fiber.alternate};
    }
    el.__reactFiber$fixture = next;
  }
  return el;
});
global.document = {querySelectorAll: () => rows};
const scan = require('vm').runInThisContext(input.scan);
const check = require('vm').runInThisContext(input.check);
console.log(JSON.stringify({scan: scan(input.args), checks: rows.map(row => check(row, input.args))}));
"""


def scan(rows, comment_id='target'):
    result = subprocess.run(['node', '-e', NODE], input=json.dumps({
        'rows': rows, 'scan': SCAN, 'check': CHECK,
        'args': {'work_id': 'work', 'comment_id': comment_id}}),
        capture_output=True, text=True, check=True, timeout=5)
    return json.loads(result.stdout)


@pytest.mark.parametrize('row', [
    {'attrs': {'data-comment-id': 'target', 'data-aweme-id': 'work'}},
    {'props': {'comment': {'cid': 'target', 'aweme_id': 'work'}}},
    {'props': {'commentInfo': {'comment_id': 'target', 'text': 'same text'}}},
    {'props': {'commentData': {'cid': 'target'}}},
    {'fibers': [{'props': {}}, {'props': {'comment': {'cid': 'target', 'aweme_id': 'work'}}}]},
])
def test_explicit_binding_from_current_row(row):
    result = scan([row])
    assert result['scan']['matches'][0]['index'] == 0
    assert result['checks'] == [True]


@pytest.mark.parametrize('row', [
    {'props': {'children': [{'comment': {'cid': 'target'}}]}},
    {'props': {'comments': [{'cid': 'target'}]}},
    {'props': {'user': {'uid': 'target'}, 'nickname': 'target', 'text': 'target'}},
    {'props': {'id': 'target', 'text': 'same text'}},
    {'fibers': [{'props': {}, 'alternate': {'memoizedProps': {'comment': {'cid': 'target'}}}}]},
    {'fibers': [{'props': {}}, {'parentDOM': True, 'props': {'comment': {'cid': 'target'}}}]},
])
def test_list_parent_cached_or_text_identity_never_identifies_row(row):
    result = scan([row])
    assert result['scan']['matches'] == []
    assert result['checks'] == [False]


@pytest.mark.parametrize('row', [
    {'props': {'comment': {'cid': 'target', 'aweme_id': 'other-work'}}},
    {'attrs': {'data-comment-id': 'target'}, 'props': {'comment': {'cid': 'other-comment'}}},
])
def test_conflicting_bound_id_or_work_fails_closed(row):
    result = scan([row])
    assert result['scan']['conflicts'] == 1 and result['scan']['matches'] == []


def test_same_text_distinct_ids_and_child_identity_do_not_collide():
    rows = [
        {'props': {'comment': {'cid': 'parent', 'text': 'same', 'reply_comment': [{'cid': 'target'}]}}},
        {'props': {'comment': {'cid': 'target', 'text': 'same', 'reply_id': 'parent'}}},
        {'props': {'comment': {'cid': 'other', 'text': 'same'}}},
    ]
    result = scan(rows)
    assert result['scan']['matches'] == [{'index': 1, 'mode': 'row_props'}]
    assert result['checks'] == [False, True, False]


def test_duplicated_visible_rows_remain_ambiguous_hidden_copy_is_ignored():
    row = {'props': {'comment': {'cid': 'target'}}}
    assert len(scan([row, row])['scan']['matches']) == 2
    assert len(scan([row, dict(row, hidden=True)])['scan']['matches']) == 1


def test_unsafe_javascript_integer_is_not_coerced_to_a_comment_id():
    result = scan([{'props': {'comment': {'cid': 9999999999999999999}}}], '10000000000000000000')
    assert result['scan']['matches'] == []


def empty_scan(rows=0, identified=0):
    return dict(rows=rows, identified=identified, matches=[], conflicts=0, truncated=False, keys=[])


class Page:
    def __init__(self, scans, *, valid=True, panel=0, motion=None):
        self.url = 'https://www.douyin.com/video/work'
        self.scans = list(scans)
        self.row = SimpleNamespace(count=AsyncMock(return_value=1),
                                   evaluate=AsyncMock(return_value=valid))
        self.panel = SimpleNamespace(count=AsyncMock(return_value=panel),
            is_visible=AsyncMock(return_value=bool(panel)), click=AsyncMock())
        self.scrolls = 0
        self.motion = motion
        self.wait_for_timeout = AsyncMock()

    def locator(self, selector):
        if selector == ROWS:
            return SimpleNamespace(nth=lambda index: self.row)
        assert selector == '[data-e2e="comment-icon"]'
        return self.panel

    async def evaluate(self, script, args, *, isolated_context=True):
        if script == SCAN:
            # Match Patchright's real default: isolated DOM wrappers do not
            # carry the page's __reactProps / __reactFiber properties.
            if isolated_context:
                return empty_scan(rows=118)
            return self.scans.pop(0) if len(self.scans) > 1 else self.scans[0]
        assert isolated_context is True  # scrolling keeps the default world
        assert args is True  # advance a viewport, not to bottom
        self.scrolls += 1
        return self.motion or {'before': self.scrolls * 600, 'after': (self.scrolls + 1) * 600,
                               'at_end': False, 'container': 'comments'}


def test_existing_attribute_locator_is_retained_and_rechecked():
    async def scenario():
        lookup = DouyinCommentTarget('work', 'target')
        page = Page([dict(empty_scan(), matches=[{'index': 0, 'mode': 'attribute'}])])
        assert await lookup.find(page, 'scroll') is page.row
        page.row.count.return_value = 2
        assert not await lookup.validate(page)
    asyncio.run(scenario())


def test_delayed_rows_load_with_bounded_wait_and_current_binding_recheck():
    async def scenario():
        lookup = DouyinCommentTarget('work', 'target')
        found = dict(empty_scan(rows=3, identified=3), matches=[{'index': 1, 'mode': 'row_props'}])
        page = Page([empty_scan(), found], panel=1)
        assert await lookup.find(page, 'scroll') is page.row
        page.panel.click.assert_awaited_once()
        page.wait_for_timeout.assert_awaited_with(1200)
        page.row.evaluate.assert_awaited_with(
            CHECK, {'work_id': 'work', 'comment_id': 'target'}, isolated_context=False)
        page.row.evaluate.return_value = False
        assert not await lookup.validate(page)
        page.row.evaluate.return_value = True
        page.url = 'https://www.douyin.com/video/other-work'
        assert not await lookup.validate(page)
        assert 'target' not in json.dumps(lookup.info)
    asyncio.run(scenario())


def test_patchright_page_world_required_for_both_lookup_and_pre_reply_check():
    async def scenario():
        lookup = DouyinCommentTarget('work', 'target')
        found = dict(empty_scan(rows=118, identified=118),
                     matches=[{'index': 17, 'mode': 'row_props'}])
        page = Page([found])
        async def check(_script, _args, *, isolated_context=True):
            return not isolated_context
        page.row.evaluate.side_effect = check
        # Reproduce the old failure without any browser/platform access.
        assert (await page.evaluate(SCAN, lookup.args))['identified'] == 0
        assert not await page.row.evaluate(CHECK, lookup.args)
        assert await lookup.find(page, 'scroll') is page.row
        assert await lookup.validate(page)
        assert lookup.info['identified'] == 118 and lookup.info['execution_world'] == 'page'
        assert page.scrolls == 0
        page.panel.click.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize('sample,reason', [
    (empty_scan(), 'comment_target_not_loaded'),
    (empty_scan(rows=3), 'comment_target_id_unavailable'),
    (empty_scan(rows=3, identified=3), 'comment_target_search_limit'),
    (dict(empty_scan(), matches=[{'index': 0}, {'index': 1}]), 'comment_target_binding_ambiguous'),
    (dict(empty_scan(), conflicts=1), 'comment_target_binding_ambiguous'),
    (dict(empty_scan(), truncated=True), 'comment_target_search_limit'),
])
def test_failure_diagnostics_distinguish_loading_identity_and_ambiguity(sample, reason):
    async def scenario():
        lookup, page = DouyinCommentTarget('work', 'target'), Page([sample])
        assert await lookup.find(page, 'scroll', max_scrolls=2) is None
        assert lookup.info['reason'] == reason
        assert page.scrolls <= 2
        assert all(call.args == (1200,) for call in page.wait_for_timeout.await_args_list)
        page.panel.click.assert_not_awaited()
    asyncio.run(scenario())


def test_recycled_row_is_rejected_before_returning_target():
    async def scenario():
        lookup = DouyinCommentTarget('work', 'target')
        page = Page([dict(empty_scan(), matches=[{'index': 0, 'mode': 'row_props'}])], valid=False)
        assert await lookup.find(page, 'scroll') is None
        assert lookup.info['reason'] == 'comment_target_changed_before_reply'
    asyncio.run(scenario())


def test_default_search_continues_past_twelve_scrolls_to_later_comments():
    async def scenario():
        lookup = DouyinCommentTarget('work', 'target')
        first = dict(empty_scan(rows=118, identified=118), keys=[f'cid-{i}' for i in range(118)])
        later = dict(empty_scan(rows=613, identified=613), keys=[f'cid-{i}' for i in range(612)] + ['target'],
                     matches=[{'index': 612, 'mode': 'row_props'}])
        # The list can contain many off-screen rows; unchanged IDs alone must
        # not stop scrolling while the container is still moving.
        page = Page([first] * 18 + [later])
        assert await lookup.find(page, 'scroll') is page.row
        assert page.scrolls == 18
        assert lookup.info['unique_seen'] == 613
        assert lookup.info['stop_reason'] == 'matched'
        assert 'cid-' not in lookup.evidence()[0]  # counts only in persistent evidence
    asyncio.run(scenario())


def test_stationary_bottom_is_bounded_and_not_reported_as_deleted():
    async def scenario():
        sample = dict(empty_scan(rows=118, identified=118), keys=['other'])
        page = Page([sample], motion={'before': 4000, 'after': 4000, 'at_end': True})
        lookup = DouyinCommentTarget('work', 'target')
        assert await lookup.find(page, 'scroll') is None
        assert page.scrolls == 4
        assert lookup.info['stop_reason'] == 'no_progress'
        assert lookup.info['reason'] == 'comment_target_loading_stalled'
    asyncio.run(scenario())


def test_virtualized_new_ids_reset_bottom_wait_even_with_same_row_count():
    async def scenario():
        samples = [dict(empty_scan(rows=10, identified=10), keys=[f'cid-{i}']) for i in range(9)]
        samples[-1]['matches'] = [{'index': 2, 'mode': 'row_props'}]
        page = Page(samples, motion={'before': 4000, 'after': 4000, 'at_end': True})
        lookup = DouyinCommentTarget('work', 'target')
        assert await lookup.find(page, 'scroll') is page.row
        assert page.scrolls == 8
        assert lookup.info['unique_seen'] == 9
    asyncio.run(scenario())


def test_scroll_limit_is_hard_capped_even_for_a_continuously_moving_page():
    async def scenario():
        page = Page([dict(empty_scan(rows=10, identified=10), keys=['other'])])
        lookup = DouyinCommentTarget('work', 'target')
        assert await lookup.find(page, 'scroll', max_scrolls=10000) is None
        assert page.scrolls == 100
        assert lookup.info['stop_reason'] == 'scroll_limit'
        assert lookup.info['reason'] == 'comment_target_search_limit'
    asyncio.run(scenario())


def test_hung_read_has_a_deadline_before_any_reply_or_submit():
    async def scenario():
        page, lookup = Page([]), DouyinCommentTarget('work', 'target')
        async def hung(*_args, **_kwargs):
            await asyncio.sleep(10)
        page.evaluate = hung
        assert await lookup.find(page, 'scroll', timeout_seconds=0.01) is None
        assert lookup.info['stop_reason'] == 'timeout'
        assert lookup.info['reason'] == 'comment_target_search_limit'
        assert lookup.target is None
        page.panel.click.assert_not_awaited()
    asyncio.run(scenario())


def test_cold_comment_page_can_hydrate_after_four_stationary_checks():
    async def scenario():
        found = dict(empty_scan(rows=1, identified=1),
                     matches=[{'index': 0, 'mode': 'row_props'}], keys=['target'])
        page = Page([empty_scan()] * 7 + [found],
                    motion={'before': 0, 'after': 0, 'at_end': True})
        lookup = DouyinCommentTarget('work', 'target')
        assert await lookup.find(page, 'scroll') is page.row
        assert lookup.info['stop_reason'] == 'matched'
    asyncio.run(scenario())


def test_scroll_script_retains_collector_behavior_and_reports_lookup_progress():
    from app.browser.fetcher import _SCROLL_COMMENTS
    script = r"""
const scroll = require('vm').runInThisContext(JSON.parse(require('fs').readFileSync(0, 'utf8')));
const make = () => {
  let top = 0;
  return {scrollHeight: 5000, clientHeight: 1000,
    get scrollTop() { return top; }, set scrollTop(v) { top = Math.min(4000, v); }};
};
const root = make(), item = make(), body = {};
item.parentElement = body;
global.getComputedStyle = () => ({overflowY: 'auto'});
global.document = {body, scrollingElement: root, querySelector: () => item};
global.window = {scrollBy: (x, y) => { root.scrollTop += y; }};
const step = scroll(true);
const legacy = scroll();
const end = scroll(true);
document.querySelector = () => null;
const documentLegacy = scroll();
const documentStep = scroll(true);
console.log(JSON.stringify({step, legacy, end, documentLegacy, documentStep}));
"""
    result = json.loads(subprocess.run(['node', '-e', script], input=json.dumps(_SCROLL_COMMENTS),
        text=True, capture_output=True, check=True, timeout=5).stdout)
    assert result['step'] == {'before': 0, 'after': 800, 'at_end': False, 'container': 'comments'}
    assert result['legacy'] is True
    assert result['end'] == {'before': 4000, 'after': 4000, 'at_end': True, 'container': 'comments'}
    assert result['documentLegacy'] is False
    assert result['documentStep']['container'] == 'document'


def test_reply_entry_excludes_other_child_rows_and_hidden_duplicates():
    async def scenario():
        from app.browser.douyin_comment_target import REPLY_CHECK
        def entry(owned, visible=True):
            return SimpleNamespace(is_visible=AsyncMock(return_value=visible),
                is_enabled=AsyncMock(return_value=True), evaluate=AsyncMock(return_value=owned))
        own, child, hidden = entry(True), entry(False), entry(True, False)
        rows = [child, own, hidden]
        lookup = DouyinCommentTarget('work', 'target')
        lookup.target = SimpleNamespace(get_by_text=lambda *a, **k: SimpleNamespace(
            count=AsyncMock(return_value=len(rows)), nth=lambda i: rows[i]))
        assert await lookup.reply_entry() is own
        own.evaluate.assert_awaited_with(REPLY_CHECK, lookup.args, isolated_context=False)
        rows.append(entry(True))
        assert await lookup.reply_entry() is None
    asyncio.run(scenario())
