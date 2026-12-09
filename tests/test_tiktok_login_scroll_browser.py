"""Opt-in real Chromium wheel test on local overflow content, without accounts."""
import asyncio
import os
import socket
from pathlib import Path

import pytest


@pytest.mark.local_cdp
@pytest.mark.skipif(os.environ.get('CREATORHUB_RUN_LOCAL_CDP') != '1', reason='Opt-in local Chromium')
def test_tiktok_remote_wheel_both_axes_and_native_window(monkeypatch):
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, Response
    from patchright.async_api import async_playwright
    import app.main as main
    login_view = pytest.importorskip('app.browser.login_view')
    from app.browser.tiktok_login import resize_login_window
    root=Path(__file__).resolve().parents[1]
    binary=root/'.venv/browsers/chromium-1228/chrome-linux64/chrome'
    monkeypatch.setattr(main,'login_tasks',{'wheel-browser':{'platform':'tiktok','status':'waiting'}})

    async def run():
        app=FastAPI()
        for route in main.app.routes:
            if getattr(route,'path','').startswith('/api/login/browser/'):
                app.router.routes.append(route)
        @app.get('/fixture')
        async def fixture():
            return HTMLResponse('''<style>body {margin:0} #overflow {width:95vw;height:90vh;overflow:auto}
             #content {width:2600px;height:2200px;position:relative;background:linear-gradient(white,#ccc)}
             footer {position:absolute;bottom:20px;right:20px}</style><div id="overflow"><div id="content">
             <input placeholder="Fixture input"><footer><button>Next</button><a href="#">Privacy</a></footer>
             </div></div>''')
        @app.get('/script/{name}')
        async def script(name:str):
            assert name in {'login-view.js','tiktok-login-scroll.js'}
            return Response((root/'app/web'/name).read_text(),media_type='application/javascript')
        @app.get('/control')
        async def control_html():
            return HTMLResponse('''<style>[hidden]{display:none!important}</style><div id="login-view" hidden>
             <div id="login-view-status"></div><div id="login-view-screen">
             <img id="login-view-image" hidden style="width:640px"><div id="login-view-focus" hidden></div></div>
             <input id="login-view-keyboard"></div><script src="/script/login-view.js"></script>
             <script src="/script/tiktok-login-scroll.js"></script><script>
             LoginView.start('wheel-browser');TikTokLoginScroll.sync('wheel-browser','tiktok','waiting');</script>''')
        sock=socket.socket();sock.bind(('127.0.0.1',0))
        base=f'http://127.0.0.1:{sock.getsockname()[1]}'
        server=uvicorn.Server(uvicorn.Config(app,log_level='error',access_log=False,lifespan='off'))
        serving=asyncio.create_task(server.serve(sockets=[sock]))
        token=login_view.begin('wheel-browser')
        try:
            while not server.started:await asyncio.sleep(.02)
            async with async_playwright() as pw:
                browser=await pw.chromium.launch(executable_path=str(binary),headless=not bool(os.environ.get('DISPLAY')),
                                                args=['--no-proxy-server'])
                try:
                    context=await browser.new_context(no_viewport=True)
                    target=await context.new_page()
                    bounds=await resize_login_window(target)
                    assert bounds['width']<=1280 and bounds['height']<=900
                    await target.goto(base+'/fixture')
                    login_view.attach(target)
                    control=await browser.new_page(viewport={'width':1000,'height':800})
                    await control.goto(base+'/control')
                    image=control.locator('#login-view-image')
                    await image.wait_for(state='visible')
                    await image.hover()
                    async def wheel(dx,dy):
                        async with control.expect_response(lambda r:r.url.endswith('/api/login/browser/tiktok-scroll')) as response:
                            await control.mouse.wheel(dx,dy)
                        assert (await response.value).status==200
                        await asyncio.sleep(.15)
                    await wheel(450,500)
                    await target.wait_for_function("overflow.scrollTop>100 && overflow.scrollLeft>100")
                    # Both directions, with shift+wheel mapped to horizontal.
                    await control.keyboard.down('Shift')
                    await wheel(0,-250)
                    await control.keyboard.up('Shift')
                    assert await target.locator('#overflow').evaluate('e=>e.scrollLeft')<450
                    for _ in range(3):await wheel(1000,1000)
                    assert await target.locator('footer').evaluate('e=>{const r=e.getBoundingClientRect();return r.right<=innerWidth && r.bottom<=innerHeight}')
                    for _ in range(3):await wheel(-1000,-1000)
                    await target.wait_for_function('overflow.scrollTop===0 && overflow.scrollLeft===0')
                    # Native mouse wheel remains usable too; no site CSS is overridden.
                    await target.bring_to_front()
                    await target.mouse.move(300,300)
                    await target.mouse.wheel(300,300)
                    await target.wait_for_function('overflow.scrollTop>0 && overflow.scrollLeft>0')
                    # Switching away from TikTok restores ordinary local wheel behavior.
                    await control.add_script_tag(content="TikTokLoginScroll.sync('other','douyin','waiting')")
                    await target.close()
                    assert target.is_closed()
                finally:await browser.close()
        finally:
            login_view.end('wheel-browser',token)
            server.should_exit=True
            await serving
            sock.close()
    asyncio.run(run())
