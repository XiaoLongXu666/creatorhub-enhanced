import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.browser.xhs_dm_target import (
    chat_url, target_url_matches, verify_active_recipient, open_profile_chat)


@pytest.mark.parametrize('url,valid', [
    ('https://www.xiaohongshu.com/chat?openUid=peer', True),
    ('https://www.xiaohongshu.com/chat?openUid=other', False),
    ('https://www.xiaohongshu.com/chat?openUid=peer&openUid=other', False),
    ('https://www.xiaohongshu.com/chat?openUid=peer&openUid=', False),
    ('https://www.xiaohongshu.com/chat', False),
    ('https://www.xiaohongshu.com.evil.test/chat?openUid=peer', False),
])
def test_native_target_url(url, valid):
    assert target_url_matches(url, 'peer') is valid


@pytest.mark.parametrize('uid,kind,count,valid', [
    ('peer', 'c2c', 1, True), ('other', 'c2c', 1, False),
    ('peer', 'group', 1, False), ('peer', 'c2c', 2, False),
])
def test_selected_conversation_must_match_even_when_sidebar_hidden(uid, kind, count, valid):
    row = NS(count=AsyncMock(return_value=count), get_attribute=AsyncMock(
        side_effect=lambda name: {'data-conv-id': uid, 'data-conv-kind': kind}[name]))
    page = NS(url=chat_url('peer'), locator=lambda _: row)
    if valid:
        asyncio.run(verify_active_recipient(page, 'peer'))
    else:
        with pytest.raises(ValueError, match='identity_unverified'):
            asyncio.run(verify_active_recipient(page, 'peer'))


@pytest.mark.parametrize('profile_uid,enabled,valid', [
    ('peer', True, True), ('other', True, False), ('peer', False, False),
])
def test_native_profile_entry_stays_in_guarded_tab(profile_uid, enabled, valid):
    page = NS(url='https://www.xiaohongshu.com/user/profile/' + profile_uid, goto=AsyncMock())
    entry = NS(is_visible=AsyncMock(return_value=True), is_enabled=AsyncMock(return_value=enabled))
    policy = NS(click_visible=AsyncMock())
    if valid:
        asyncio.run(open_profile_chat(page, entry, policy, 'peer'))
        page.goto.assert_awaited_once_with(chat_url('peer'), wait_until='domcontentloaded', timeout=30000)
    else:
        with pytest.raises(ValueError):
            asyncio.run(open_profile_chat(page, entry, policy, 'peer'))
        page.goto.assert_not_awaited()
    policy.click_visible.assert_not_awaited()


@pytest.mark.parametrize('loads_target', [True, False])
def test_child_lookup_expands_only_known_root_and_stops_on_no_progress(monkeypatch, loads_target):
    from app.platforms.xhs import browser_writes as writes
    from app.browser import xhs_selectors
    state = {'expanded': False}
    target, more = object(), object()
    rows = NS(evaluate_all=AsyncMock(side_effect=lambda _: ['root', 'child']
        if state['expanded'] and loads_target else ['root']))
    thread = NS(locator=lambda sel: more if sel == '.show-more' else rows)
    selectors = []
    def locate(sel): selectors.append(sel); return thread
    page = NS(locator=locate)
    async def find(scope, cid, text):
        # A misleading row in a different thread must not be selected.
        if scope is page: return target
        return target if state['expanded'] and loads_target else None
    async def click(_): state['expanded'] = True
    policy = NS(click_visible=AsyncMock(side_effect=click), pause=AsyncMock())
    monkeypatch.setattr(writes, '_find_reply_target', find)
    monkeypatch.setattr(xhs_selectors, 'unique_visible_locator', AsyncMock(side_effect=lambda x: x))
    result = asyncio.run(writes._locate_reply_target(page, 'child', 'root', policy))
    assert (result is target) is loads_target
    assert selectors == ['.parent-comment:has(> .comment-item[id="comment-root"])']
    policy.click_visible.assert_awaited_once_with(more)
