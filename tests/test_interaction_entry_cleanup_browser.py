"""Entry cleanup and stored-comment source selection; isolated mock data only."""
import json,os
import pytest
from test_web_appearance_browser import ui,navigate,assert_no_overflow,capture
from interaction_workspace_helpers import prepare,create
pytestmark=[pytest.mark.local_cdp,pytest.mark.skipif(os.environ.get('CREATORHUB_RUN_LOCAL_CDP')!='1',reason='isolated Chromium opt-in')]

@pytest.mark.parametrize('platform',['douyin','xhs','kuaishou','shipinhao','tiktok'])
def test_old_interaction_entries_removed_on_every_platform(ui,platform):
    page,errors=ui
    page.locator('#cs-platform').select_option(platform)
    assert page.locator('[data-interaction-menu],[data-interaction-actions],[data-interaction-create]').count()==0
    assert page.locator('#interaction-watch-hint,#interaction-own-all,#interaction-keyword-all').count()==0
    assert page.locator('[onclick*="CreatorHubInteractions.start"],[onclick*="CreatorHubInteractions.batches"]').count()==0
    if platform!='shipinhao':
        navigate(page,'comments')
        page.get_by_role('tab',name='评论记录',exact=True).click()
        assert page.get_by_label('搜索评论内容',exact=True).is_visible()
        assert page.locator('#comment-table-wrap').is_visible()
        assert page.locator('[aria-label="导出评论数据当前结果"]').count()==1
    navigate(page,'interaction-replies')
    assert page.get_by_label('选择已采集评论',exact=True).is_visible()
    if platform not in ['douyin','xhs']:
        assert page.get_by_role('button',name='创建公开回复草稿',exact=True).is_disabled()
    assert not errors

@pytest.mark.parametrize('scope',['watch','own','keyword'])
def test_all_collected_sources_keep_original_target_contract(ui,scope):
    page,errors=ui;prepare(page)
    page.add_script_tag(content="""(() => {
      const original=window.fetch;
      window.fetch=async(input,options)=>{
        const url=new URL(String(input),location.href);
        const data=url.pathname==='/api/account-works'?[{id:301,platform:'douyin',desc:'本人作品'}]:
          url.pathname==='/api/collections'?[{id:9,platform:'douyin',keywords:['本地测试']}]:
          url.pathname==='/api/collections/9/contents'?{items:[{id:501,platform:'douyin',desc:'采集作品'}],pages:1}:null;
        return data?new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}}):original(input,options);
      };
    })();""")
    create(page,indices=(0,1),scope=scope)
    calls=json.loads(page.locator('html').get_attribute('data-fixture-interaction-calls'))
    payload=next(c['body'] for c in calls if c['path'].endswith('/batches'))
    expected={'watch':('watch',21),'own':('own_work',301),'keyword':('keyword',501)}[scope]
    assert len(payload['targets'])==2
    assert all((t['source_type'],t['source_record_id'])==expected for t in payload['targets'])
    assert payload['account_id']==1 and payload['platform']=='douyin'
    assert not any('/release' in c['path'] for c in calls)
    assert not errors

@pytest.mark.parametrize('width',[1440,390])
def test_comment_selection_filters_paging_and_no_monitor_dependency(ui,width):
    page,errors=ui;prepare(page)
    navigate(page,'interaction-drafts')
    page.set_viewport_size({'width':width,'height':900})
    page.add_script_tag(content="""(() => {
      const original=window.fetch;
      window.fetch=async(input,options)=>{
        const url=new URL(String(input),location.href);
        if(url.pathname!='/api/comments')return original(input,options);
        const page=Number(url.searchParams.get('page')||1),q=url.searchParams.get('q');
        return new Response(JSON.stringify({items:q?[]:[{id:page,watch_id:21,text:'分页评论 '+page,user_nickname:'用户',comment_id:'cid-'+page}],pages:q?1:2,total:q?0:2}),{headers:{'Content-Type':'application/json'}});
      };
    })();""")
    navigate(page,'interaction-replies',mobile=width<=860)
    page.get_by_label('选择评论 1',exact=True).check()
    page.get_by_role('button',name='下一页评论',exact=True).click()
    page.get_by_label('选择评论 2',exact=True).check()
    assert '已选 2 条' in page.get_by_label('选择已采集评论',exact=True).inner_text()
    capture(page,f'cleanup-comment-picker-{width}')
    page.get_by_label('搜索待互动评论',exact=True).fill('不存在')
    page.get_by_text('当前条件没有已采集评论。',exact=True).wait_for()
    assert page.get_by_role('button',name='创建公开回复草稿',exact=True).is_disabled()
    assert '已选 0 条' in page.get_by_label('选择已采集评论',exact=True).inner_text()
    assert_no_overflow(page,'source-picker')
    assert not errors


def test_late_comment_response_cannot_restore_other_platform_selection(ui):
    page,errors=ui;prepare(page)
    page.add_script_tag(content="""(() => {
      const original=window.fetch;
      window.fetch=async(input,options)=>{
        const url=new URL(String(input),location.href);
        if(url.pathname!='/api/comments')return original(input,options);
        const platform=url.searchParams.get('platform');
        if(platform==='douyin')await new Promise(resolve=>setTimeout(resolve,500));
        return new Response(JSON.stringify({items:[{id:platform==='douyin'?701:702,watch_id:21,text:platform,comment_id:platform}],pages:1,total:1}),{headers:{'Content-Type':'application/json'}});
      };
    })();""")
    page.get_by_label('搜索待互动评论',exact=True).fill('new-query')
    page.locator('#cs-platform').select_option('xhs')
    page.get_by_label('选择评论 702',exact=True).wait_for()
    page.wait_for_timeout(700)
    assert page.get_by_label('选择评论 701',exact=True).count()==0
    assert page.get_by_role('button',name='创建公开回复草稿',exact=True).is_disabled()
    assert not errors
