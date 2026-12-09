"""PR0 baseline capture only. Never runs the application/backend.

Run with the repository venv Python, --repo pointing at an isolated source copy,
--output pointing at a NEW directory, and PLAYWRIGHT_BROWSERS_PATH fixed.
Existing PNGs are never overwritten. fixture.js lives beside this script.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import platform as host_platform
import threading
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from patchright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
FIXED_TIME = datetime(2026, 9, 9, 2, 0, tzinfo=timezone.utc)
PROPS = ['font-family','font-size','font-weight','line-height','color','background-color',
         'border-top-color','border-top-width','border-top-style','border-radius','box-shadow',
         'padding','margin','gap','row-gap','column-gap','width','height','min-width','min-height',
         'max-width','display','position','grid-template-columns','flex-wrap','flex-direction',
         'align-items','justify-content','opacity','cursor','overflow','outline','outline-offset']
SELECTORS = ['body','.shell','main','.sidebar','.toolbar-actions','#comment-selall-btn',
             '#comment-batchbtn','#comment-query','#comment-type','.comment-record-table',
             '#comment-table tr:first-child td','#comment-table-wrap th',
             '#comment-table .watch-record-selection','#comment-table input',
             '#comment-table button','#comment-pager','#comment-next','#comment-prev','#comment-selall',
             '#ac-task-table .pill','#ac-draft-bar button','#uimodal .rp-box',
             '#ui-inp','#ui-ok','#ui-actions .ghost','#wcmodal .rp-box','#wcmodal .ghost.sm',
             '#dm-input','#dm-thread','.dm-bubble','.wb-menu','.cs-trg']

def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')

def navigate(page, tab, subtab=''):
    if page.viewport_size['width'] <= 860:
        page.locator('#nav-toggle').click()
    page.locator(f'.navitem[data-tab="{tab}"]').click()
    if subtab:
        page.get_by_role('tab', name=subtab, exact=True).click()

def settle(page):
    page.mouse.move(0, 0)
    page.evaluate('''async () => {
      await document.fonts.ready;
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    }''')

def page_metadata(page):
    return page.evaluate('''({selectors, props}) => {
      const styles = {}, tokens = {}, bodyStyle = getComputedStyle(document.body);
      for (const name of bodyStyle) if (name.startsWith('--')) tokens[name] = bodyStyle.getPropertyValue(name).trim();
      for (const selector of selectors) {
        const el = [...document.querySelectorAll(selector)].find(e => e.getBoundingClientRect().width && e.getBoundingClientRect().height);
        if (!el) continue;
        const cs = getComputedStyle(el), r = el.getBoundingClientRect();
        styles[selector] = {tag:el.tagName, id:el.id, class:el.className,
          text:el.tagName==='BODY'||el.tagName==='MAIN'?'':el.textContent.trim().slice(0,90),
          disabled:!!el.disabled, checked:!!el.checked, rect:{x:r.x,y:r.y,width:r.width,height:r.height},
          computed:Object.fromEntries(props.map(p=>[p,cs.getPropertyValue(p)]))};
      }
      const visible = [...document.querySelectorAll('main *,#uimodal *,#wcmodal *')].filter(el=>{
        const r=el.getBoundingClientRect();return r.width&&r.height&&(r.right>innerWidth+2||r.left < -2)&&!el.closest('.table-wrap,.cs-panel,.dt-panel,.tabbar');
      }).slice(0,20).map(el=>({id:el.id,class:el.className}));
      return {tokens,styles,theme:document.documentElement.dataset.theme,density:document.documentElement.dataset.density,
        bodyClass:document.body.className,scroll:{x:scrollX,y:scrollY},
        documentWidth:document.documentElement.scrollWidth,viewportWidth:innerWidth,
        horizontalOverflow:document.documentElement.scrollWidth>innerWidth+2,offscreenCandidates:visible,
        activeElement:document.activeElement?.id,fontsStatus:document.fonts.status,
        loadedStyles:[...document.styleSheets].map(s=>s.href||'inline:index.html')};
    }''', {'selectors': SELECTORS, 'props': PROPS})

def css_evidence(cdp, sheets):
    doc = cdp.send('DOM.getDocument', {'depth':0})['root']['nodeId']
    result = {}
    for selector in SELECTORS:
        node = cdp.send('DOM.querySelector', {'nodeId':doc, 'selector':selector}).get('nodeId')
        if not node:
            continue
        matched = cdp.send('CSS.getMatchedStylesForNode', {'nodeId':node})
        def rule_info(match):
            rule = match['rule']; sid = rule.get('styleSheetId', '')
            return {'source':sheets.get(sid,{}).get('sourceURL','user-agent'),
                    'origin':rule.get('origin'), 'selector':rule.get('selectorList',{}).get('text'),
                    'range':rule.get('style',{}).get('range'),
                    'media':rule.get('media',[]),
                    'declarations':rule.get('style',{}).get('cssText',''),
                    'properties':[{k:p[k] for k in ('name','value','important','implicit','disabled') if k in p}
                                  for p in rule.get('style',{}).get('cssProperties',[])]}
        result[selector]={'fonts':cdp.send('CSS.getPlatformFontsForNode',{'nodeId':node}), 'inline':matched.get('inlineStyle'),
            'matched':[rule_info(r) for r in matched.get('matchedCSSRules',[])],
            'inherited':[[rule_info(r) for r in entry.get('matchedCSSRules',[])] for entry in matched.get('inherited',[])]}
    return result

def selection(page):
    page.evaluate("document.dispatchEvent(new Event('pr0-export'))")
    return json.loads(page.locator('html').get_attribute('data-pr0-selection'))

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--repo',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True); parser.add_argument('--smoke',action='store_true')
    parser.add_argument('--neutral-desktop',action='store_true',help='Additional desktop scenes after dismissing existing toast notifications through their close buttons')
    args=parser.parse_args(); repo=args.repo.resolve(); out=args.output.resolve()
    if (out/'index.json').exists(): raise RuntimeError('Refusing to overwrite an existing baseline')
    for name in ['screenshots','styles']: (out/name).mkdir(parents=True,exist_ok=True)
    spec=importlib.util.spec_from_file_location('pr0_preview_builder',repo/'preview/build_preview.py')
    builder=importlib.util.module_from_spec(spec); spec.loader.exec_module(builder)
    site=repo/'_pr0_site'; builder.build(site)
    with (site/'demo-api.js').open('a') as stream:
        stream.write('\n'+(repo/'tests/fixtures/workbench-api.js').read_text())
        stream.write('\n'+(HERE/'fixture.js').read_text())
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            if urlsplit(self.path).path.startswith('/api/'):
                self.send_error(403,'PR0 never serves business APIs'); return
            super().do_GET()
    server=ThreadingHTTPServer(('127.0.0.1',0),partial(Handler,directory=str(site)))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    origin=f'http://127.0.0.1:{server.server_port}'
    manifest=[]; contexts=[]; checks=[]
    try:
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(headless=True, executable_path=playwright.chromium.executable_path)
            dump(out/'capture-environment.json', {'browser':browser.version,'browser_executable':playwright.chromium.executable_path,
                'browser_sha256':hashlib.sha256(Path(playwright.chromium.executable_path).read_bytes()).hexdigest(),
                'fixed_time':FIXED_TIME.isoformat(),'timezone':'Asia/Shanghai','locale':'zh-CN','device_scale_factor':1,
                'height':960,'widths':[1440,1101,1099,861,859,601,599],'themes':['light','dark'],
                'densities':['comfortable','compact'],'platforms':['douyin','xhs'],'motion':'reduced',
                'host':host_platform.platform(),'fixture_sha256':hashlib.sha256((HERE/'fixture.js').read_bytes()).hexdigest(),
                'note':'Original app/web assets; existing preview builder retained including known login-view.js 404. No UI CSS/DOM patches.'})
            combinations=[(p,t,d,w) for p in ('douyin','xhs') for t in ('light','dark')
                          for d in ('comfortable','compact') for w in (1440,1101,1099,861,859,601,599)]
            if args.smoke: combinations=[('douyin','light','comfortable',1440),('xhs','dark','compact',1440),('xhs','dark','compact',599)]
            if args.neutral_desktop: combinations=[(p,t,d,1440) for p in ('douyin','xhs') for t in ('light','dark') for d in ('comfortable','compact')]
            for pf,theme,density,width in combinations:
                key=f'{pf}-{theme}-{density}-{width}x960'
                context=browser.new_context(viewport={'width':width,'height':960},device_scale_factor=1,
                    color_scheme=theme,reduced_motion='reduce',locale='zh-CN',timezone_id='Asia/Shanghai',
                    service_workers='block',has_touch=False)
                errors=[];blocked=[];http_errors=[];sheets={}
                def guard(route):
                    u=urlsplit(route.request.url)
                    if u.netloc==urlsplit(origin).netloc and not u.path.startswith('/api/'):
                        route.continue_()
                    else: blocked.append(route.request.url);route.abort()
                context.route('**/*',guard)
                if hasattr(context,'route_web_socket'): context.route_web_socket('**/*',lambda ws:ws.close())
                context.add_init_script("localStorage.setItem('dym-pf',"+json.dumps(pf)+");localStorage.setItem('creatorhub-appearance',"+
                    json.dumps(json.dumps({'theme':theme,'density':density,'motion':'reduced'}))+");")
                page=context.new_page();page.set_default_timeout(10000)
                page.on('pageerror',lambda e:errors.append(str(e)))
                page.on('response',lambda r:http_errors.append({'status':r.status,'url':r.url}) if r.status>=400 else None)
                cdp=context.new_cdp_session(page);cdp.send('DOM.enable');cdp.send('CSS.enable')
                cdp.on('CSS.styleSheetAdded',lambda e:sheets.update({e['header']['styleSheetId']:e['header']}))
                def shot(scene, scroll=None, full=False):
                    if args.neutral_desktop and scene not in ('task-review','draft-editor','work-comments','dm','dm-draft-editor'): return
                    if scroll: page.locator(scroll).first.scroll_into_view_if_needed()
                    settle(page);name=f'{key}-{scene}';path=out/'screenshots'/f'{name}.png'
                    if path.exists(): raise RuntimeError(f'Refusing overwrite: {path}')
                    meta=page_metadata(page)
                    assert meta['theme']==theme and meta['density']==density
                    assert 'pf-'+pf in meta['bodyClass']
                    page.screenshot(path=str(path),full_page=full,animations='disabled')
                    dump(out/'styles'/f'{name}.json',meta)
                    if width==1440 and scene in ('comments-selected','draft-editor'):
                        dump(out/'styles'/f'{name}-sources.json',css_evidence(cdp,sheets))
                    manifest.append({'id':name,'platform':pf,'theme':theme,'density':density,'width':width,'height':960,
                        'scene':scene,'image':f'screenshots/{name}.png','styles':f'styles/{name}.json',
                        'full_page':full,'horizontal_overflow':meta['horizontalOverflow'],
                        'scroll':meta['scroll'],'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
                    dump(out/'index.json',manifest)
                    print(name,flush=True)
                try:
                    page.clock.set_fixed_time(FIXED_TIME)
                    page.goto(origin,wait_until='networkidle')
                    page.get_by_role('button',name='关闭新手向导',exact=True).click()
                    page.evaluate("document.documentElement.dataset.fixtureEditors='true'")
                    navigate(page,'comments','评论记录')
                    page.locator('#comment-table input[data-id]').first.wait_for()
                    if width==1440: shot('comments',full=True)
                    page.locator('#comment-table input[data-id]').first.check()
                    assert len(selection(page))==1
                    page.locator('.manage-toolbar:has(#comment-query) .wb-filter-details > summary').click()
                    shot('comments-selected','.toolbar-actions:has(#comment-selcount)')
                    if width==1440:
                        page.locator('#comment-batchbtn').click()
                        page.locator('#uimodal').wait_for(state='visible');shot('delete-confirm')
                        page.locator('#ui-actions .ghost').click()
                        assert not page.locator('html').get_attribute('data-pr0-delete-body')
                        page.locator('#comment-next').click()
                        page.wait_for_function("document.querySelector('#comment-page-input').value==='2'")
                        assert len(selection(page))==1
                        page.locator('#comment-table input[data-id]').first.check()
                        assert len(selection(page))==2
                        shot('comments-page2','#comment-pager')
                        page.locator('#comment-query').fill('固定评论 12')
                        page.wait_for_function("document.querySelectorAll('#comment-table input[data-id]').length===1")
                        assert selection(page)==[]
                        shot('comments-filtered','#comment-query')
                        page.locator('#comment-query').fill('')
                        page.wait_for_function("document.querySelectorAll('#comment-table input[data-id]').length===10")
                        page.locator('#comment-selall-btn').click()
                        assert len(selection(page))==10
                        page.evaluate("document.documentElement.dataset.pr0DeleteFail='true'")
                        page.locator('#comment-batchbtn').click();page.locator('#ui-ok').click()
                        page.get_by_text('批量删除失败:固定模拟删除失败',exact=True).wait_for()
                        assert len(selection(page))==10
                        page.evaluate("delete document.documentElement.dataset.pr0DeleteFail")
                        page.locator('#comment-batchbtn').click();page.locator('#ui-ok').click()
                        page.wait_for_function("!!document.documentElement.dataset.pr0DeleteBody")
                        page.wait_for_function("document.querySelector('#comment-selcount').textContent==='已选 0'")
                        assert selection(page)==[]
                        body=json.loads(page.locator('html').get_attribute('data-pr0-delete-body'))
                        assert body=={'ids':list(range(101,111))}
                        checks.append({'context':key,'checks':['single selection','cancel causes no mock delete',
                            'page change retains selection','cross-page union','search clears selection',
                            'select all is page-local','failure retains selection','confirmed delete sends exact ids','success clears selection'],
                            'delete_payload':body})
                    if args.neutral_desktop:
                        while page.locator('.toast:not(.hide) .toast-close').count():
                            page.locator('.toast:not(.hide) .toast-close').first.click()
                        page.wait_for_function("document.querySelectorAll('.toast').length===0")
                    navigate(page,'autocomment','任务与审核')
                    page.locator('#ac-task-table .pill').first.wait_for()
                    if width==1440:shot('task-review',full=True)
                    page.locator('#ac-task-table button').filter(has_text='编辑').first.click()
                    page.locator('#uimodal').wait_for(state='visible');shot('draft-editor')
                    page.locator('#ui-actions .ghost').click()
                    if width==1440:
                        navigate(page,'hub')
                        page.locator('.ncard-actions button').filter(has_text='评论').first.click()
                        page.locator('#wc-list .wc-item').first.wait_for();shot('work-comments')
                        page.locator('#wcmodal .pv-close').click()
                        page.locator('[data-hubtab="dm"]').click()
                        page.locator('#dm-convs [data-conv="DEMO_CONVERSATION"]').click()
                        page.locator('#dm-thread .dm-bubble').first.wait_for();shot('dm',full=True)
                        if pf=='xhs':
                            page.locator('#dm-auto-panel > summary').click()
                            page.locator('#dm-auto-tasks button').filter(has_text='编辑').first.click()
                            page.locator('#uimodal').wait_for(state='visible');shot('dm-draft-editor')
                            page.locator('#ui-actions .ghost').click()
                    page.evaluate("document.dispatchEvent(new Event('pr0-export'))")
                    assert not page.locator('html').get_attribute('data-pr0-forbidden-write')
                    assert blocked==[],blocked
                    assert errors==[],errors
                except Exception as e:
                    page.screenshot(path=str(out/'screenshots'/f'{key}-capture-error.png'),animations='disabled')
                    dump(out/'capture-error.json',{'context':key,'error':repr(e),'errors':errors,'blocked':blocked})
                    raise
                finally:
                    contexts.append({'id':key,'page_errors':errors,'blocked':blocked,'http_errors':http_errors,
                        'mock_api_journal':page.locator('html').get_attribute('data-pr0-journal')})
                    dump(out/'contexts.json',contexts);dump(out/'interaction-checks.json',checks)
                    context.close()
            browser.close()
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)
    print(f'Captured {len(manifest)} immutable baseline images.',flush=True)

if __name__=='__main__': main()
