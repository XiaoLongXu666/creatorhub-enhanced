"""Isolated interactions fixture setup through the independent selection pages."""
from pathlib import Path
from test_web_appearance_browser import navigate

def prepare(page, platform='douyin'):
    page.add_script_tag(path=str(Path(__file__).resolve().parents[1]/'app/web/submissions.js'))
    page.add_script_tag(path=str(Path(__file__).parent/'fixtures/interactions-api.js'))
    page.evaluate('(pf)=>document.documentElement.dataset.fixtureInteractionPlatform=pf',platform)
    page.locator('#cs-platform').select_option(platform)
    page.add_script_tag(content="""(() => {
      const original=window.fetch;
      window.fetch=async(input,options)=>{
        const url=new URL(String(input),location.href),pf=document.documentElement.dataset.fixtureInteractionPlatform;
        const data=url.pathname==='/api/account-works'?[{id:301,platform:pf,desc:'本人作品'}]:
          url.pathname==='/api/collections'?[{id:9,platform:pf,keywords:['本地测试']}]:
          url.pathname==='/api/collections/9/contents'?{items:[{id:501,platform:pf,desc:'采集作品'}],pages:1}:null;
        if(data)return new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}});
        const response=await original(input,options);
        if(!url.pathname.startsWith('/api/interactions/'))return response;
        const body=await response.clone().json();
        const annotate=item=>{if(item?.source && 'eligible' in item){item.review_eligible=item.eligible;item.review_reasons=item.reasons;item.editable=true;}};
        annotate(body);(body.items||[]).forEach(annotate);
        return new Response(JSON.stringify(body),{status:response.status,headers:response.headers});
      };
    })();""")
    navigate(page,'interaction-replies',mobile=page.viewport_size['width']<=860)



def create(page, operation='公开回复草稿', indices=(0,), scope='watch'):
    navigate(page, 'interaction-messages' if operation == '私信草稿' else 'interaction-replies', mobile=page.viewport_size['width']<=860)
    page.get_by_label('互动评论来源',exact=True).select_option(scope)
    if scope == 'own':
        page.get_by_label('互动来源范围',exact=True).select_option('1')
        page.get_by_label('互动来源作品',exact=True).select_option('301')
    if scope == 'keyword':
        page.get_by_label('互动来源范围',exact=True).select_option('9')
        page.get_by_label('互动来源作品',exact=True).select_option('501')
    for i in indices:page.locator('.cs-picker-comments input[type=checkbox]').nth(i).check()
    page.get_by_role('button',name='创建首次私信草稿' if operation=='私信草稿' else '创建公开回复草稿',exact=True).click()
    platform=page.locator('#cs-platform').input_value()
    page.locator('#interaction-account').select_option('3' if platform=='xhs' else '1')
    page.wait_for_function("!document.querySelector('[data-interaction-action=create]').disabled")
    page.locator('#interaction-content').fill('手工草稿')
    page.get_by_role('button',name='确认创建草稿',exact=True).click()
    page.locator('#ui-ok').click()
    page.get_by_role('button',name='编辑草稿与查看来源').first.wait_for()
