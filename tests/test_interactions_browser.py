"""PR5 offline preview acceptance, fixed fixtures and pinned temporary Chromium."""
import json
import os
from pathlib import Path

import pytest
from test_web_appearance_browser import ui, navigate

pytestmark = [pytest.mark.local_cdp, pytest.mark.skipif(os.environ.get('CREATORHUB_RUN_LOCAL_CDP') != '1', reason='isolated Chromium opt-in')]


def capture(page, name):
    directory=os.environ.get('CREATORHUB_UI_ARTIFACTS')
    if not directory:return
    target=Path(directory);target.mkdir(parents=True,exist_ok=True)
    page.screenshot(path=str(target/f'{name}.png'),full_page=False)
    metadata=page.evaluate("""() => ({theme:document.documentElement.dataset.theme,
      density:document.documentElement.dataset.density,platform:document.querySelector('.pswitch .active').dataset.pf,
      timestamp:new Date().toISOString(),timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,
      locale:navigator.language,deviceScaleFactor:devicePixelRatio})""")
    metadata.update(viewport=page.viewport_size,browser=page.context.browser.version,fixture='tests/fixtures/interactions-api.js')
    (target/f'{name}.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2))


from interaction_workspace_helpers import prepare, create


def menu(page, label='公开回复草稿', scope='watch'):
    page.get_by_role('button',name='创建首次私信草稿' if label=='私信草稿' else '创建公开回复草稿',exact=True).click()


def edit(page,index=0):
    page.get_by_role('button',name='编辑草稿与查看来源').nth(index).click()
    page.locator('#interaction-content').wait_for()



def test_interaction_missing_routes_show_read_error(ui):
    page,errors=ui;prepare(page)
    page.add_script_tag(content="""(() => {
      const previous=window.fetch;
      window.fetch=(url,options)=>String(url).startsWith('/api/interactions/')
        ? Promise.resolve(new Response(JSON.stringify({detail:'Not Found'}),{status:404})) : previous(url,options);
    })();""")
    navigate(page,'interaction-drafts')
    page.get_by_role('alert').filter(has_text='加载失败').wait_for()
    assert not errors


@pytest.mark.parametrize('platform',['douyin','xhs'])
@pytest.mark.parametrize('operation',['公开回复草稿','私信草稿'])
def test_interaction_create_edit_sources_and_blocked_identity(ui,platform,operation):
    page,errors=ui;prepare(page,platform)
    create(page,operation,(0,2))
    assert '阻塞 2' in page.locator('#interaction-body').inner_text()
    edit(page,1)
    body=page.locator('#interaction-body').inner_text()
    assert 'UID: 缺失' in body and '展示号: display-name' in body
    assert '采集账号' in body and '发送账号' in body
    if operation=='公开回复草稿':assert '精准回复目标评论：cid-2' in body
    else:assert '私信收件人身份缺失' in body
    assert page.get_by_role('button',name='审核通过',exact=True).is_disabled()
    page.locator('#interaction-content').fill('逐条修改')
    page.get_by_role('button',name='保存草稿',exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('已保存')")
    assert page.locator('#interaction-content').input_value()=='逐条修改'
    assert errors==[]


@pytest.mark.parametrize('scope,event',[('own','fixture-interaction-own'),('keyword','fixture-interaction-keyword')])
def test_interaction_own_and_keyword_selection(ui,scope,event):
    page,errors=ui;prepare(page)
    create(page,indices=(0,1),scope=scope)
    calls=json.loads(page.locator('html').get_attribute('data-fixture-interaction-calls'))
    assert calls[0]['body']['targets'][0]['source_type']==('own_work' if scope=='own' else 'keyword')
    assert errors==[]


def test_interaction_ai_partial_failure_manual_buffer_and_review(ui):
    page,errors=ui;prepare(page)
    page.evaluate("document.documentElement.dataset.fixtureInteractionVerified='true'")
    create(page,indices=(0,1))
    page.locator('#interaction-batch-all').check()
    page.evaluate("document.documentElement.dataset.fixtureInteractionFailure='partial'")
    page.get_by_role('button',name='AI 批量生成',exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('1 条生成失败')")
    assert 'AI 失败 1' in page.locator('#interaction-body').inner_text()
    page.locator('#interaction-batch-all').check()
    page.get_by_role('button',name='审核选中草稿',exact=True).click();page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-body').textContent.includes('通过 2')")
    edit(page)
    assert '审核通过' in page.locator('#interaction-body').inner_text()
    page.locator('#interaction-content').fill('不许覆盖的手工编辑')
    page.evaluate("document.documentElement.dataset.fixtureInteractionFailure='ai-disabled'")
    page.get_by_role('button',name='AI 重新生成',exact=True).click();page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('手工文案已保留')")
    assert page.locator('#interaction-content').input_value()=='不许覆盖的手工编辑'
    assert errors==[]


def test_interaction_uncertain_submission_idempotency_and_version_conflict(ui):
    page,errors=ui;prepare(page)
    page.evaluate("document.documentElement.dataset.fixtureInteractionFailure='lost'")
    page.locator('.cs-picker-comments input[type=checkbox]').first.check();menu(page)
    page.locator('#interaction-account').select_option('1')
    page.wait_for_function("!document.querySelector('[data-interaction-action=create]').disabled")
    page.locator('#interaction-content').fill('保留内容')
    page.get_by_role('button',name='确认创建草稿',exact=True).evaluate('(button)=>{button.click();button.click()}')
    page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('结果不确定')")
    assert page.locator('#interaction-content').input_value()=='保留内容'
    page.get_by_role('button',name='核对本次提交',exact=True).click()
    page.get_by_role('button',name='编辑草稿与查看来源').first.wait_for();edit(page)
    calls=json.loads(page.locator('html').get_attribute('data-fixture-interaction-calls'))
    assert calls[0]['key']==calls[1]['key'] and len(calls)==2
    assert page.locator('html').get_attribute('data-fixture-interaction-batch-count')=='1'
    page.locator('#interaction-content').fill('本地新文案')
    page.evaluate("document.documentElement.dataset.fixtureInteractionFailure='conflict'")
    page.get_by_role('button',name='保存草稿',exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('版本冲突')")
    assert page.locator('#interaction-content').input_value()=='本地新文案'
    page.get_by_role('button',name='读取服务器版本',exact=True).click();page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-content').value==='服务器较新文案'")
    assert errors==[]


def test_interaction_keyboard_focus_and_account_switch_preserve_edit(ui):
    page,errors=ui;prepare(page);create(page);edit(page)
    page.locator('#interaction-content').fill('关闭后保留')
    page.keyboard.press('Escape')
    page.wait_for_function("getComputedStyle(document.querySelector('#interaction-modal')).display==='none'")
    page.locator('.cs-batch-row').first.click()
    page.get_by_role('button',name='编辑、AI 生成与审核',exact=True).click();edit(page)
    assert page.locator('#interaction-content').input_value()=='关闭后保留'
    page.evaluate("document.dispatchEvent(new Event('fixture-interaction-account-change'))")
    assert '平台或账号已切换' in page.locator('#interaction-feedback').inner_text()
    assert page.get_by_role('button',name='保存草稿',exact=True).is_disabled()
    assert page.locator('#interaction-content').input_value()=='关闭后保留'
    assert errors==[]


@pytest.mark.parametrize('width',[1101,1100,1099,861,860,859,601,600,599])
def test_interaction_breakpoints_existing_styles(ui,width):
    page,errors=ui;page.set_viewport_size({'width':width,'height':960});prepare(page)
    create(page);edit(page)
    bounds=page.locator('#interaction-modal .rp-box').bounding_box()
    assert bounds['x']>=0 and bounds['x']+bounds['width']<=width+1
    for button in page.locator('#interaction-actions button').all():
        b=button.bounding_box();assert b['x']>=0 and b['x']+b['width']<=width+1
    # Compare sibling native ghost controls, not invented pixel/color expectations.
    style=page.evaluate("""() => {
      const props=['fontFamily','fontSize','borderRadius','backgroundColor','color','paddingTop','paddingLeft'];
      return ['#interaction-actions button','#comment-selall-btn'].map(s=>{
        const css=getComputedStyle(document.querySelector(s));return Object.fromEntries(props.map(p=>[p,css[p]]));});
    }""")
    assert style[0]==style[1]
    capture(page,f'interaction-editor-{width}')
    assert errors==[]


@pytest.mark.parametrize('platform',['douyin','xhs'])
@pytest.mark.parametrize('theme',['light','dark'])
@pytest.mark.parametrize('density',['comfortable','compact'])
def test_interaction_theme_density_compatibility(ui,platform,theme,density):
    page,errors=ui
    page.locator(f'[data-theme-choice="{theme}"]').click()
    navigate(page,'settings')
    page.locator(f'input[name="appearance-density"][value="{density}"]').check()
    prepare(page,platform);create(page);edit(page)
    assert page.locator('html').get_attribute('data-theme')==theme
    assert page.locator('html').get_attribute('data-density')==density
    assert page.locator('.pswitch .active').get_attribute('data-pf')==platform
    page.keyboard.press('Tab')
    assert page.evaluate("!!document.activeElement.closest('#interaction-modal')")
    # Same modal/editor styles as the existing reply editor, all theme variables inherited.
    styles=page.evaluate("""() => ['#interaction-modal .rp-box','#repost .rp-box'].map(s=>{
      const el=document.querySelector(s);if(!el)return null;
      const c=getComputedStyle(el);return [c.backgroundColor,c.borderRadius,c.fontFamily,c.color];
    })""")
    assert styles[0]==styles[1]
    capture(page,f'interaction-{platform}-{theme}-{density}')
    assert errors==[]


def test_interaction_network_edit_ai_success_reject_and_platform_clear(ui):
    page,errors=ui;prepare(page)
    page.evaluate("document.documentElement.dataset.fixtureInteractionVerified='true'")
    create(page);edit(page)
    page.locator('#interaction-content').fill('网络异常也不能丢失')
    page.evaluate("document.documentElement.dataset.fixtureInteractionFailure='network'")
    page.get_by_role('button',name='保存草稿',exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('结果不确定')")
    assert page.locator('#interaction-content').input_value()=='网络异常也不能丢失'
    page.evaluate("document.documentElement.dataset.fixtureInteractionFailure=''")
    page.get_by_role('button',name='核对本次提交',exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-feedback').textContent.includes('已保存')")
    page.evaluate("document.documentElement.dataset.fixtureInteractionSlow='true'")
    page.get_by_role('button',name='AI 重新生成',exact=True).click()
    assert page.get_by_role('button',name='AI 重新生成',exact=True).is_disabled()
    page.wait_for_function("document.querySelector('#interaction-content').value==='AI 文案 1'")
    page.get_by_role('button',name='审核通过',exact=True).click();page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-body').textContent.includes('审核通过')")
    page.locator('#interaction-content').fill('编辑使审核失效')
    page.get_by_role('button',name='保存草稿',exact=True).click()
    page.wait_for_function("document.querySelector('#interaction-body').textContent.includes('草稿待审')")
    page.get_by_role('button',name='驳回草稿',exact=True).click();page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#interaction-body').textContent.includes('审核驳回')")
    page.keyboard.press('Escape');page.locator('#cs-platform').select_option('xhs')
    assert '已选 0 条' in page.get_by_label('选择已采集评论',exact=True).inner_text()
    calls=json.loads(page.locator('html').get_attribute('data-fixture-interaction-calls'))
    assert calls[1]['key']==calls[2]['key']
    assert all(c['path'].startswith('/api/interactions/') for c in calls)
    assert errors==[]



def test_interaction_existing_delete_export_and_task_review_are_preserved(ui):
    page,errors=ui;prepare(page)
    navigate(page,'comments');page.get_by_role('tab',name='评论记录',exact=True).click()
    page.locator('.manage-toolbar').filter(has=page.locator('#comment-query')).locator('summary').first.click()
    page.evaluate("document.dispatchEvent(new Event('fixture-interaction-refresh'))")
    page.wait_for_function("document.documentElement.dataset.fixtureInteractionReady==='true'")
    page.locator('#comment-selall-btn').click()
    assert page.locator('#comment-table input:checked').count()==10
    page.locator('#comment-selall-btn').click()
    assert page.locator('#comment-table input:checked').count()==0
    page.locator('#comment-table input[type=checkbox]').first.check()
    page.locator('#comment-batchbtn').click();page.locator('#ui-ok').click()
    page.wait_for_function("document.querySelector('#comment-selcount').textContent==='已选 0'")
    assert json.loads(page.locator('html').get_attribute('data-fixture-interaction-deleted'))=={'ids':[101]}
    with page.expect_download():
        page.get_by_role('button',name='导出评论数据当前结果',exact=True).click()
    assert 'platform=douyin' in page.locator('html').get_attribute('data-fixture-interaction-export')
    navigate(page,'autocomment');page.get_by_role('tab',name='任务与审核',exact=True).click()
    row=page.locator('#ac-task-table tr').filter(has_text='互动草稿任务')
    row.wait_for()
    assert row.get_by_role('button',name='互动草稿审核',exact=True).count()==0
    assert row.get_by_role('button',name='通过',exact=True).count()==0
    assert row.get_by_role('button',name='立即发',exact=True).count()==0
    assert page.locator('#ac-task-table tr').filter(has_text='原有历史草稿').get_by_role('button',name='通过',exact=True).is_visible()
    assert '1 条草稿' in page.locator('#ac-draft-count').inner_text()
    assert errors==[]


def test_interaction_restricted_and_dm_same_author_dedup(ui):
    page,errors=ui;prepare(page)
    page.evaluate("document.documentElement.dataset.fixtureInteractionRestricted='true'")
    navigate(page,'interaction-messages')
    page.locator('.cs-picker-comments input[type=checkbox]').nth(0).check()
    page.locator('.cs-picker-comments input[type=checkbox]').nth(1).check();menu(page,'私信草稿')
    page.locator('#interaction-account').select_option('1')
    page.wait_for_function("document.querySelector('#interaction-validation').textContent.includes('暂不能执行 2')")
    page.get_by_role('button',name='确认创建草稿',exact=True).click();page.locator('#ui-ok').click()
    page.get_by_role('button',name='编辑草稿与查看来源').first.wait_for()
    assert page.get_by_role('button',name='编辑草稿与查看来源').count()==1
    assert '草稿 1' in page.locator('#interaction-body').inner_text()
    assert errors==[]
