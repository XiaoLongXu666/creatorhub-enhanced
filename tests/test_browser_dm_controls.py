"""Offline native DM control selection: hidden copies are not extra targets."""
import asyncio
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.browser.interaction_dm import unique


def locator(*visible):
    nodes = [SimpleNamespace(is_visible=AsyncMock(return_value=v)) for v in visible]
    return SimpleNamespace(count=AsyncMock(return_value=len(nodes)), nth=lambda i: nodes[i]), nodes


def test_dm_control_ignores_hidden_responsive_copy():
    loc, nodes = locator(False, True)
    page = SimpleNamespace(locator=lambda _: loc)
    assert asyncio.run(unique(page, ['control'])) is nodes[1]


def test_multiple_visible_dm_controls_never_pick_first_or_fallback():
    loc, _ = locator(True, True)
    visited = []
    def lookup(selector):
        visited.append(selector)
        return loc
    assert asyncio.run(unique(SimpleNamespace(locator=lookup), ['first', 'fallback'])) is None
    assert visited == ['first']


def test_hidden_dm_selector_can_fall_through_to_unique_visible_control():
    hidden, _ = locator(False)
    visible, nodes = locator(True)
    page = SimpleNamespace(locator=lambda s: hidden if s == 'hidden' else visible)
    assert asyncio.run(unique(page, ['hidden', 'visible'])) is nodes[0]


def test_native_dm_read_bootstrap_can_precede_identity_but_does_not_authorize_write():
    from contextlib import asynccontextmanager
    from app.browser.interaction_dm import send_browser_dm
    from app.browser import douyin_im_pb as pb
    async def scenario():
        routed = {}
        page = SimpleNamespace(url='about:blank', route_web_socket=AsyncMock(),
            on=lambda *a: None, remove_listener=lambda *a: None,
            unroute=AsyncMock(), close=AsyncMock(), wait_for_timeout=AsyncMock())
        async def route(pattern, handler): routed['handler'] = handler
        async def goto(url, **kwargs): page.url = url
        page.route, page.goto = route, goto
        page.get_by_text = lambda *a, **k: SimpleNamespace(count=AsyncMock(return_value=0))
        page.context = SimpleNamespace(new_page=AsyncMock(return_value=page))
        @asynccontextmanager
        async def visible(identity): yield page
        guard = SimpleNamespace(ready=False, check_contact_restrictions=AsyncMock())
        async def validate(): assert guard.ready, 'read wrongly required completed identity'
        guard.validate = validate
        async def prepare(p):
            request = SimpleNamespace(method='POST', url='https://imapi.douyin.com/v1/message/get_message_by_init',
                post_data_buffer=pb._enc_v(1, 2043))
            read = SimpleNamespace(request=request, continue_=AsyncMock(), abort=AsyncMock())
            await routed['handler'](read)
            read.continue_.assert_awaited_once()
            read.abort.assert_not_awaited()
            guard.ready = True
        guard.prepare = prepare
        before = AsyncMock()
        result = await send_browser_dm(SimpleNamespace(visible_page=visible), object(),
            SimpleNamespace(uid='100'), SimpleNamespace(platform='douyin', operation='dm.send_first',
                user=SimpleNamespace(uid='200', sec_uid='peer'), conversation_id='', text='text'),
            guard=guard, before_submit=before)
        assert result.reason == 'web_dm_entry_unavailable'
        before.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize('initialize', [False, True])
def test_profile_entry_waits_for_native_sdk_before_single_click(initialize):
    from contextlib import asynccontextmanager
    from app.browser.interaction_dm import send_browser_dm
    from app.browser import douyin_im_pb as pb
    async def scenario():
        events, waits = {}, []
        entry = SimpleNamespace(is_visible=AsyncMock(return_value=True), is_enabled=AsyncMock(return_value=True))
        async def click(**kwargs):
            assert len(waits) >= 3
        entry.click = AsyncMock(side_effect=click)
        empty = SimpleNamespace(count=AsyncMock(return_value=0))
        one = SimpleNamespace(count=AsyncMock(return_value=1), nth=lambda i: entry)
        page = SimpleNamespace(url='about:blank', route_web_socket=AsyncMock(), route=AsyncMock(),
            on=lambda name, fn: events.update({name: fn}), remove_listener=lambda *a: None,
            unroute=AsyncMock(), close=AsyncMock(), locator=lambda _: empty,
            get_by_text=lambda text, **kwargs: one if text == '私信' else empty)
        async def goto(url, **kwargs): page.url = url
        async def wait(ms):
            waits.append(ms)
            if initialize and len(waits) == 3:
                events['response'](SimpleNamespace(request=object(), status=200,
                    url='https://imapi.douyin.com/v1/message/get_message_by_init',
                    body=AsyncMock(return_value=pb._enc_v(1, 2043) + pb._enc_ld(4, b'OK'))))
            await asyncio.sleep(0)
        page.goto, page.wait_for_timeout = goto, wait
        page.context = SimpleNamespace(new_page=AsyncMock(return_value=page))
        @asynccontextmanager
        async def visible(identity): yield page
        before = AsyncMock()
        result = await send_browser_dm(SimpleNamespace(visible_page=visible), object(),
            SimpleNamespace(uid='100'), SimpleNamespace(platform='douyin', operation='dm.send_first',
                user=SimpleNamespace(uid='200', sec_uid='peer'), conversation_id='', text='text'),
            guard=SimpleNamespace(prepare=AsyncMock(), validate=AsyncMock(), check_contact_restrictions=AsyncMock()),
            before_submit=before)
        assert result.reason == ('web_dm_editor_unavailable' if initialize else 'web_dm_bootstrap_unavailable')
        assert entry.click.await_count == int(initialize)
        before.assert_not_awaited()
    asyncio.run(scenario())
