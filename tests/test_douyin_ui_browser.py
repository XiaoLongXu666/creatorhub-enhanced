"""Douyin interaction regression under the full-site brand: isolated static API fixtures, no live service or accounts."""
import os
import json
from pathlib import Path

import pytest
from test_web_appearance_browser import ui, navigate, assert_no_overflow
from test_interactions_browser import prepare, create, edit

pytestmark = [pytest.mark.local_cdp, pytest.mark.skipif(
    os.environ.get('CREATORHUB_RUN_LOCAL_CDP') != '1', reason='isolated Chromium opt-in')]


def capture(page, name):
    if directory := os.environ.get('CREATORHUB_UI_ARTIFACTS'):
        page.screenshot(path=str(Path(directory) / f'douyin-ui-{name}.png'), full_page=False)


@pytest.mark.parametrize('width,height', [(1440, 960), (1100, 960), (860, 960), (600, 812), (375, 812), (320, 812), (812, 375)])
def test_douyin_pilot_layout_and_editor(ui, width, height):
    page, errors = ui
    page.set_viewport_size({'width': width, 'height': height})
    prepare(page)
    assert page.locator('#page-context').is_visible()
    assert page.locator('.cs-summary-grid strong').inner_text() == page.locator('#comment-filter-count').inner_text()
    assert_no_overflow(page, f'douyin-pilot-{width}')
    page.evaluate('window.scrollTo(0, 0)')
    capture(page, f'comments-{width}')
    create(page)
    edit(page)
    page.locator('#interaction-content').fill('仅在隔离测试中编辑，不连接真实账号。')
    bounds = page.locator('#interaction-modal .rp-box').bounding_box()
    assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width + 1
    for button in page.locator('#interaction-actions button').all():
        box = button.bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
        assert box['y'] >= 0 and box['y'] + box['height'] <= height + 1
    page.locator('#interaction-body').evaluate('el => el.scrollTop = el.scrollHeight')
    assert page.locator('#interaction-content').input_value().startswith('仅在隔离测试')
    capture(page, f'editor-{width}')
    assert errors == []


def styles(page, selectors):
    return page.evaluate('''selectors => selectors.map(selector => {
      const el = document.querySelector(selector), c = getComputedStyle(el);
      return [c.backgroundColor, c.color, c.fontSize, c.borderColor, c.borderRadius,
        c.padding, c.width, c.height];
    })''', selectors)


@pytest.mark.parametrize('theme,density', [('light', 'comfortable'), ('dark', 'comfortable'), ('light', 'compact'), ('dark', 'compact')])
def test_douyin_pilot_other_platforms_and_login_unchanged(ui, theme, density):
    page, errors = ui
    page.locator(f'[data-theme-choice="{theme}"]').click()
    navigate(page, 'settings')
    page.locator(f'input[name="appearance-density"][value="{density}"]').check()
    prepare(page)
    # The rollout intentionally makes all owned surfaces consistent. Login
    # image geometry stays under its original explicit rules, never recolored.
    image_style = page.locator('#login-view-image').evaluate("el => {const c=getComputedStyle(el);return [c.maxWidth,c.maxHeight,c.objectFit,c.transform]}")
    page.evaluate("document.querySelector('link[href*=\"chaoshu.css\"]').disabled = true")
    assert page.locator('#login-view-image').evaluate("el => {const c=getComputedStyle(el);return [c.maxWidth,c.maxHeight,c.objectFit,c.transform]}") == image_style
    page.evaluate("document.querySelector('link[href*=\"chaoshu.css\"]').disabled = false")
    palette = None
    for platform in ['xhs', 'tiktok', 'kuaishou', 'shipinhao', 'douyin']:
        page.locator(f'[data-pf="{platform}"]').first.click()
        navigate(page, 'accounts')
        current = page.locator('body').evaluate("el => {const c=getComputedStyle(el);return [c.backgroundColor,c.color,c.getPropertyValue('--acc')]} ")
        if palette is not None:
            assert current == palette, platform
        palette = current
        assert page.locator('html').get_attribute('data-theme') == theme
        assert page.locator('html').get_attribute('data-density') == density
    navigate(page, 'comments')
    assert page.locator('.cs-comment-summary').count() == 1
    assert errors == []


@pytest.mark.parametrize('width', [1440, 375])
def test_douyin_pilot_review_batch_confirmation_and_errors(ui, width):
    page, errors = ui
    page.set_viewport_size({'width': width, 'height': 960})
    prepare(page)
    # PR5's fixture predates review_eligible/editable. Extend only this offline
    # test's response to today's contract; production handlers stay untouched.
    page.add_script_tag(content=r'''(() => {
      const original = window.fetch;
      window.fetch = async (input, init = {}) => {
        const path = new URL(String(input), location.href).pathname;
        if (/\/batches\/\d+\/release$/.test(path)) {
          document.documentElement.dataset.pilotRelease = init.body;
          return new Response(JSON.stringify({detail:'stale_draft_version'}), {status:409});
        }
        const response = await original(input, init);
        if (!path.startsWith('/api/interactions/')) return response;
        const body = await response.clone().json();
        const extend = item => {
          if (item.source) {
            item.review_eligible = item.eligible;
            item.editable = true;
          }
          return item;
        };
        if (body.items) body.items.forEach(extend);
        extend(body);
        return new Response(JSON.stringify(body), {status:response.status});
      };
    })();''')
    page.evaluate("document.documentElement.dataset.fixtureInteractionVerified = 'true'")
    create(page, indices=(0, 1))
    page.locator('#interaction-batch-all').check()
    page.get_by_role('button', name='AI 批量生成', exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-body').textContent.includes('AI 文案 1')")
    page.locator('#interaction-batch-all').check()
    page.get_by_role('button', name='审核选中草稿', exact=True).click()
    page.locator('#ui-ok').click()
    page.get_by_role('button', name='提交已审核批次', exact=True).click()
    page.get_by_role('button', name='确认提交已审核批次', exact=True).click()
    assert page.locator('#ui-title').inner_text() == '确认授权批次执行'
    button = page.locator('#ui-ok').bounding_box()
    assert button['x'] >= 0 and button['x'] + button['width'] <= width + 1
    assert button['y'] + button['height'] <= 961
    capture(page, f'batch-confirmation-{width}')
    page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('版本冲突')")
    payload = json.loads(page.locator('html').get_attribute('data-pilot-release'))
    assert payload['authorized_target'] is True
    assert len(payload['items']) == 2
    assert all(item['version'] >= 1 for item in payload['items'])
    assert errors == []
