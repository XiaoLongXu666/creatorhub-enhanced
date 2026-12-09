"""Navigation and interaction projections, isolated preview/fixtures only."""
import os
from pathlib import Path
import pytest
from test_web_appearance_browser import ui, navigate, assert_no_overflow
from interaction_workspace_helpers import prepare, create

pytestmark = [pytest.mark.local_cdp, pytest.mark.skipif(os.environ.get('CREATORHUB_RUN_LOCAL_CDP') != '1', reason='isolated Chromium opt-in')]

ROUTES = ['interaction-replies', 'interaction-messages', 'interaction-drafts', 'interaction-records']

@pytest.mark.parametrize('width', [1500, 1024, 390])
def test_business_navigation_and_direct_drafts(ui, width):
    page, errors = ui
    page.set_viewport_size({'width': width, 'height': 900})
    assert page.locator('.cs-primary button').count() == 6
    assert page.locator('#cs-platform option').count() == 5
    assert not page.locator('.pswitch').is_visible()
    for route in ['accounts', 'collections', 'comments', 'hub', *ROUTES, 'queue', 'settings']:
        navigate(page, route, mobile=width <= 860)
        assert page.locator(f'[data-panel="{route}"]').is_visible()
        assert_no_overflow(page, route)
    page.goto(page.url.split('#')[0] + '#interaction-drafts')
    assert page.locator('#page-title').inner_text() == '互动草稿'
    assert page.locator('.cs-interaction-workspace').is_visible()
    assert page.locator('.cs-sidebar-footer a[href="https://github.com/3441293738/creatorhub"]').count() == 1
    assert not errors

@pytest.mark.parametrize('platform,operation,route', [
    ('douyin', '公开回复草稿', 'interaction-replies'),
    ('xhs', '私信草稿', 'interaction-messages'),
])
def test_business_existing_editor_review_and_filters(ui, platform, operation, route):
    page, errors = ui
    prepare(page, platform)
    # The legacy fixture predates the separate review-eligibility response field.
    page.add_script_tag(content="""(() => {
      document.documentElement.dataset.fixtureInteractionVerified = 'true';
      const original = window.fetch;
      window.fetch = async (...args) => {
        const response = await original(...args);
        if (!String(args[0]).includes('/api/interactions/')) return response;
        const data = await response.clone().json();
        const annotate = item => { if (item?.source && 'eligible' in item) {
          item.review_eligible = item.eligible; item.review_reasons = item.reasons; item.editable = true;
        }};
        annotate(data); (data.items || []).forEach(annotate);
        return new Response(JSON.stringify(data), {status:response.status,headers:response.headers});
      };
    })();""")
    create(page, operation)
    page.get_by_role('button', name='关闭互动草稿', exact=True).click()
    navigate(page, route)
    page.locator('.cs-batch-row').first.click()
    page.get_by_role('button', name='编辑、AI 生成与审核', exact=True).click()
    page.get_by_role('button', name='编辑草稿与查看来源').first.click()
    page.get_by_role('button', name='AI 重新生成', exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-content').value.startsWith('AI 文案')")
    page.locator('#interaction-content').fill('工作区内编辑的文案')
    page.get_by_role('button', name='保存草稿', exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('已保存')")
    if platform == 'douyin':
        page.get_by_role('button', name='审核通过', exact=True).click()
        page.locator('#ui-ok').click()
        page.wait_for_function("document.querySelector('#interaction-body').textContent.includes('审核通过')")
    else:
        # Legacy mock marks this recipient unresolved: a new page must not bypass it.
        assert page.get_by_role('button', name='审核通过', exact=True).is_disabled()
    page.get_by_role('button', name='关闭互动草稿', exact=True).click()
    page.locator('.cs-batch-detail').get_by_text('工作区内编辑的文案', exact=True).wait_for()
    page.get_by_label('筛选互动状态', exact=True).select_option('approved' if platform == 'douyin' else 'draft')
    assert page.locator('.cs-intent-list article').count() == 1
    page.get_by_label('搜索互动批次', exact=True).fill('不存在的批次')
    assert page.locator('.cs-batch-row').count() == 0
    page.get_by_label('搜索互动批次', exact=True).fill('')
    page.get_by_label('筛选互动发送账号', exact=True).select_option('3' if platform == 'xhs' else '1')
    assert page.locator('.cs-batch-row').count() == 1
    assert not any('/release' in call['path'] for call in page.evaluate("JSON.parse(document.documentElement.dataset.fixtureInteractionCalls || '[]')"))
    assert not errors


def test_business_drafts_buffer_and_platform_scope(ui):
    page, errors = ui
    prepare(page)
    create(page)
    page.get_by_role('button', name='关闭互动草稿', exact=True).click()
    navigate(page, 'interaction-drafts')
    page.locator('.cs-batch-row').first.click()
    page.get_by_role('button', name='查看草稿与回执').first.click()
    page.locator('#interaction-content').fill('未保存的本地编辑')
    page.get_by_role('button', name='关闭互动草稿', exact=True).click()
    page.get_by_role('button', name='查看草稿与回执').first.click()
    assert page.locator('#interaction-content').input_value() == '未保存的本地编辑'
    page.get_by_role('button', name='关闭互动草稿', exact=True).click()
    page.locator('#cs-platform').select_option('tiktok')
    assert page.locator('#page-title').inner_text() == '互动草稿'
    page.get_by_text('当前平台的严格回复与首次私信尚未开放', exact=False).wait_for()
    assert page.locator('.cs-batch-row').count() == 0
    page.locator('#cs-platform').select_option('douyin')
    page.locator('.cs-batch-row').first.wait_for()
    assert not errors


def test_business_late_read_cannot_cross_platform(ui):
    page, errors = ui
    page.add_script_tag(content="""(() => {
      const original=window.fetch;
      window.fetch=async (input, options) => {
        const url=new URL(String(input),location.href);
        if(url.pathname !== '/api/interactions/batches') return original(input,options);
        const pf=url.searchParams.get('platform');
        if(pf==='douyin') await new Promise(resolve=>setTimeout(resolve,500));
        return new Response(JSON.stringify({items:[{id:pf==='douyin'?901:902,account_id:1,platform:pf,operation:'comments.reply_exact',created_at:'2026-12-01'}],has_more:false}),{headers:{'Content-Type':'application/json'}});
      };
    })();""")
    navigate(page, 'interaction-drafts')
    page.locator('#cs-platform').select_option('xhs')
    page.locator('.cs-batch-row').filter(has_text='批次 #902').wait_for()
    page.wait_for_timeout(700)
    assert page.locator('.cs-batch-row').count() == 1
    assert '901' not in page.locator('.cs-batch-list').inner_text()
    assert not errors


def test_business_operation_filter_can_load_older_batches(ui):
    page, errors = ui
    page.add_script_tag(content="""(() => {
      const original=window.fetch;
      window.fetch=async (input,options) => {
        const url=new URL(String(input),location.href);
        if(url.pathname !== '/api/interactions/batches') return original(input,options);
        const older=Number(url.searchParams.get('offset'))>0;
        return new Response(JSON.stringify({items:[{id:older?801:802,account_id:1,platform:'douyin',operation:older?'comments.reply_exact':'dm.send_first',created_at:'2026-12-01'}],has_more:!older}),{headers:{'Content-Type':'application/json'}});
      };
    })();""")
    navigate(page, 'interaction-replies')
    page.get_by_text('当前范围没有匹配批次',exact=True).wait_for()
    page.get_by_role('button',name='加载更多批次',exact=True).click()
    page.locator('.cs-batch-row').filter(has_text='批次 #801').wait_for()
    assert page.locator('.cs-batch-row').count() == 1
    assert not errors
