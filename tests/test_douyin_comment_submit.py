"""Synthetic DOM + handle doubles only; never a platform browser or sender."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.browser.douyin_comment_submit import CHECK, FIND, DouyinCommentSubmit


NODE = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8')), byId = new Map();
class Node {
  constructor(spec, parent = null) {
    this.spec = spec; this.parentElement = parent; this.id = spec.id;
    this.tag = spec.tag || 'div'; this.attrs = spec.attrs || {};
    this.disabled = !!spec.disabled; this.isConnected = true;
    this.children = (spec.children || []).map(c => new Node(c, this));
    if (this.id) byId.set(this.id, this);
  }
  get innerText() { return this.spec.text ?? this.children.filter(c => !c.spec.hidden).map(c => c.innerText).join(''); }
  get value() { return this.spec.value; }
  getAttribute(name) { return this.attrs[name] ?? null; }
  getClientRects() { return this.spec.hidden ? [] : [{}]; }
  contains(node) { return this === node || this.children.some(c => c.contains(node)); }
  matches(selector) {
    return selector.split(',').some(part => {
      if (part.startsWith('.')) return (this.attrs.class || '').split(' ').includes(part.slice(1));
      const prefix = part.match(/^(\w+)\[([^\]]+)\^="([^"]*)"\]$/);
      if (prefix) return this.tag === prefix[1] && (this.attrs[prefix[2]] || '').startsWith(prefix[3]);
      if (part === 'input:not([type])') return this.tag === 'input' && !('type' in this.attrs);
      const m = part.match(/^(\w+)?\[([^=\]]+)(?:="([^"]*)")?\]$/);
      if (m) return (!m[1] || m[1] === this.tag) && (m[3] == null ? m[2] in this.attrs : this.attrs[m[2]] === m[3]);
      return part === this.tag;
    });
  }
  querySelectorAll(sel) { return this.children.flatMap(c => [...(c.matches(sel) ? [c] : []), ...c.querySelectorAll(sel)]); }
  querySelector(sel) {
    if (sel.startsWith('svg ')) return this.querySelectorAll('svg').flatMap(s => s.querySelectorAll(sel.slice(4)))[0] || null;
    return this.querySelectorAll(sel)[0] || null;
  }
  closest(sel) { for (let n = this; n; n = n.parentElement) if (n.matches(sel)) return n; return null; }
}
const body = new Node(input.tree);
global.document = {body, documentElement: {}};
global.getComputedStyle = el => ({visibility: 'visible', display: el.spec.hidden ? 'none' : 'block',
  pointerEvents: el.spec.pointerNone ? 'none' : 'auto'});
const find = require('vm').runInThisContext(input.find), check = require('vm').runInThisContext(input.check);
const result = find(byId.get('editor'));
console.log(JSON.stringify({info: result.info, button: result.button?.id,
  valid: check(byId.get('editor'), result.button)}));
"""


def editor(**extra):
    return dict(id='editor', tag='div', attrs={'contenteditable': 'true'}, text='draft', **extra)


def button(id='send', text='发送', **extra):
    return dict(id=id, tag='button', text=text, **extra)


def inspect_dom(children, *, outside=()):
    tree = {'tag': 'body', 'children': [{'tag': 'section', 'children': children}, *outside]}
    result = subprocess.run(['node', '-e', NODE], input=json.dumps({'tree': tree, 'find': FIND, 'check': CHECK}),
                            capture_output=True, text=True, check=True, timeout=5)
    return json.loads(result.stdout)


@pytest.mark.parametrize('submit', [button(), button(text='发布'),
    {'id': 'send', 'tag': 'div', 'attrs': {'role': 'button'}, 'text': '发送'},
    {'id': 'send', 'tag': 'div', 'text': '发布'},
    {'id': 'send', 'tag': 'span', 'text': '发送'},
    {'id': 'send', 'tag': 'div', 'attrs': {'data-e2e': 'comment-publish'}, 'text': ''},
])
def test_visible_submit_is_scoped_to_filled_editor(submit):
    result = inspect_dom([editor(), submit], outside=[button('chat'), button('other', '发布')])
    assert result['button'] == 'send' and result['valid']
    assert result['info']['visible_candidates'] == 1


def test_hidden_duplicate_does_not_disable_unique_visible_control():
    result = inspect_dom([editor(), button(), button('responsive-copy', hidden=True)])
    assert result['button'] == 'send'


def arrow(id='send', path='M17.5 30C23.851 30 29 24.851 29 18.5S23.851 7 17.5 7 remainder'):
    return {'tag': 'span', 'id': id, 'children': [{'tag': 'svg', 'children': [
        {'tag': 'path', 'attrs': {'d': path}}]}]}


def test_native_arrow_at_sixth_ancestor_excludes_mention_and_emoji():
    nested = editor()
    for _ in range(5):
        nested = {'children': [nested]}
    result = inspect_dom([nested, {'attrs': {'class': 'commentInput-right-ct'},
        'children': [arrow('mention', 'mention'), arrow('emoji', 'emoji'), arrow()]}])
    assert result['button'] == 'send' and result['valid']
    assert result['info']['scope_depth'] == 6
    assert result['info']['label'] == 'comment-send-arrow'


def test_unscoped_or_unknown_icon_is_not_a_send_control():
    result = inspect_dom([editor(), arrow(), {'attrs': {'class': 'commentInput-right-ct'},
        'children': [arrow('unknown', 'unknown')]}])
    assert not result['valid'] and result['info']['reason'] == 'comment_submit_not_found'


def test_duplicate_native_arrows_are_ambiguous():
    result = inspect_dom([editor(), {'attrs': {'class': 'commentInput-right-ct'},
        'children': [arrow(), arrow('duplicate')]}])
    assert not result['valid'] and result['info']['reason'] == 'comment_submit_ambiguous'


def test_button_and_nested_label_are_deduplicated_to_semantic_button():
    result = inspect_dom([editor(), {'tag': 'button', 'id': 'send',
        'children': [{'tag': 'span', 'id': 'label', 'text': '发送'}]}])
    assert result['button'] == 'send' and result['info']['visible_candidates'] == 1


def test_wrapper_containing_editor_is_never_a_submit_control():
    result = inspect_dom([{'attrs': {'data-e2e': 'comment-publish'}, 'children': [editor()]}],
                         outside=[button('unrelated')])
    assert 'button' not in result
    assert result['info']['reason'] == 'comment_submit_not_found'


@pytest.mark.parametrize('submit', [button(disabled=True), button(attrs={'aria-disabled': 'true'}),
                                    {'pointerNone': True, 'children': [button()]}])
def test_disabled_control_or_ancestor_remains_blocked(submit):
    result = inspect_dom([editor(), submit])
    assert not result['valid'] and result['info']['reason'] == 'comment_submit_disabled'


def test_two_visible_controls_do_not_pick_first_or_only_enabled_one():
    result = inspect_dom([editor(), button(), button('other', '发布', disabled=True)])
    assert result['info']['reason'] == 'comment_submit_ambiguous'
    assert result['info']['visible_candidates'] == 2 and not result['valid']


def test_another_editor_stops_scope_expansion():
    result = inspect_dom([editor(), {'tag': 'textarea', 'text': 'other'}, button()])
    assert result['info']['reason'] == 'comment_submit_scope_ambiguous'


def test_link_and_global_button_are_never_fallbacks():
    result = inspect_dom([editor(), {'tag': 'a', 'attrs': {'href': '/publish'},
                         'children': [{'tag': 'span', 'text': '发送'}]}], outside=[button('outside')])
    assert result['info']['reason'] == 'comment_submit_not_found' and not result['valid']


def test_empty_editor_cannot_enable_a_send_control():
    result = inspect_dom([dict(editor(), text=''), button()])
    assert result['info']['reason'] == 'comment_content_not_ready'


def handle(reason='', *, ready=False):
    candidate = SimpleNamespace(dispose=AsyncMock(), click=AsyncMock(),
                                is_visible=AsyncMock(return_value=True), is_enabled=AsyncMock(return_value=True))
    candidate.as_element = lambda: candidate if ready else None
    result = SimpleNamespace(dispose=AsyncMock(), get_property=AsyncMock(return_value=candidate),
        evaluate=AsyncMock(return_value={'scope_depth': 2, 'visible_candidates': 1,
            'label': '发送', 'enabled': ready, 'reason': reason}))
    return result, candidate


def test_delayed_enable_waits_without_click_or_fill_and_rechecks_pinned_node():
    async def scenario():
        waiting, null = handle('comment_submit_disabled')
        ready, target = handle(ready=True)
        control = DouyinCommentSubmit()
        editable = SimpleNamespace(evaluate_handle=AsyncMock(side_effect=[waiting, ready]),
                                   evaluate=AsyncMock(return_value=True))
        assert await control.find(editable) is target
        null.dispose.assert_awaited_once()
        target.dispose.assert_not_awaited()
        assert await control.validate(editable)
        editable.evaluate.assert_awaited_once_with(CHECK, target)
        editable.evaluate.return_value = False
        assert not await control.validate(editable)
        assert control.info['reason'] == 'comment_submit_changed'
        target.click.assert_not_awaited()
        await control.close()
        target.dispose.assert_awaited_once()
        waiting.dispose.assert_awaited_once(); ready.dispose.assert_awaited_once()
    asyncio.run(scenario())


def test_disabled_button_wait_has_a_deadline_and_diagnostic_evidence():
    async def scenario():
        waiting, null = handle('comment_submit_disabled')
        editable = SimpleNamespace(evaluate_handle=AsyncMock(return_value=waiting))
        control = DouyinCommentSubmit()
        assert control.evidence() == ()
        assert await control.find(editable, timeout_ms=10) is None
        evidence = json.loads(control.evidence()[0].split(':', 1)[1])
        assert evidence['reason'] == 'comment_submit_disabled'
        assert evidence['visible_candidates'] == 1 and not evidence['enabled']
        null.click.assert_not_awaited()
        waiting.dispose.assert_awaited_once()
    asyncio.run(scenario())


def test_ambiguous_controls_stop_without_waiting_for_another_button():
    async def scenario():
        ambiguous, null = handle('comment_submit_ambiguous')
        editable = SimpleNamespace(evaluate_handle=AsyncMock(return_value=ambiguous))
        assert await DouyinCommentSubmit().find(editable) is None
        editable.evaluate_handle.assert_awaited_once()
        null.click.assert_not_awaited()
    asyncio.run(scenario())
