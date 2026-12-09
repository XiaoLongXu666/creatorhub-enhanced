"""TikTok-only window bounds and remote wheel dispatch; no live authentication."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest

from app.browser.tiktok_login import login_window_bounds
import app.main as main


@pytest.mark.parametrize('screen', [
    {'width':1920,'height':1080}, {'width':1366,'height':768},
    {'width':320,'height':240}, {'width':1920,'height':1080,'left':-1920,'top':40},
])
@pytest.mark.parametrize('popup', [False, True])
def test_bounds_stay_inside_work_area_with_native_decoration_margin(screen,popup):
    bounds=login_window_bounds(screen,popup=popup)
    x,y=screen.get('left',0),screen.get('top',0)
    assert x < bounds['left'] < bounds['left']+bounds['width'] < x+screen['width']
    assert y < bounds['top'] < bounds['top']+bounds['height'] < y+screen['height']
    assert bounds['width'] <= (1100 if popup else 1280)
    assert bounds['height'] <= 900


@pytest.mark.parametrize('platform,status,http_status',[
    ('tiktok','waiting',200), ('tiktok','verification',200),
    ('tiktok','expired',404), ('douyin','waiting',404), ('xhs','waiting',404),
])
def test_scroll_scoped_to_live_tiktok_task(monkeypatch,platform,status,http_status):
    login_view = pytest.importorskip('app.browser.login_view')
    async def run():
        monkeypatch.setattr(main,'login_tasks',{'wheel':{'platform':platform,'status':status}})
        token=login_view.begin('wheel')
        page=NS(is_closed=lambda:False, evaluate=AsyncMock(return_value={'width':1000,'height':800}),
                mouse=NS(move=AsyncMock(),wheel=AsyncMock()))
        login_view.attach(page)
        view=login_view.get('wheel');view.frames['stale']=(1000,800,'url',0)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url='http://localhost') as c:
                response=await c.post('/api/login/browser/tiktok-scroll',json={
                    'task_id':'wheel','x':.5,'y':.25,'delta_x':200,'delta_y':-300})
            assert response.status_code==http_status
            if http_status==200:
                page.mouse.move.assert_awaited_once_with(500,200)
                page.mouse.wheel.assert_awaited_once_with(200,-300)
                assert not view.frames
            else:
                page.mouse.wheel.assert_not_awaited()
        finally:login_view.end('wheel',token)
    asyncio.run(run())


@pytest.mark.parametrize('changes',[{'x':2},{'delta_x':1201},{'delta_y':-1201}])
def test_invalid_scroll_rejected(changes):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url='http://localhost') as c:
            response=await c.post('/api/login/browser/tiktok-scroll',json={
                'task_id':'missing','x':.5,'y':.5,'delta_x':0,'delta_y':10,**changes})
        assert response.status_code==422
    asyncio.run(run())
