"""Account-scoped TikTok reads shared by collections and manual monitors.

Empty account proxy means the host route (including an existing TUN), never
ambient HTTP_PROXY. Explicit account proxies remain authoritative.
"""
import asyncio

from ...comment_reads import CommentBatch
from ...browser.tiktok_fetcher import fetch_tiktok_search, fetch_tiktok_comments
from .client import TikTokNativeClient
from .extract import parse_tiktok_aweme, parse_tiktok_comment


def client_for(account, identity, cfg):
    return TikTokNativeClient(
        storage_state=account.storage_state, user_agent=identity.ua,
        proxy=identity.proxy, locale=identity.locale, timezone=identity.timezone_id,
        viewport=(identity.viewport_w, identity.viewport_h),
        device_seed=identity.fp_seed or str(identity.account_id),
        timeout=max(10, cfg.engine.request_timeout_seconds))


async def search(browser, account, identity, cfg, keyword, job):
    if cfg.engine.tiktok_read_mode == 'browser':
        return await fetch_tiktok_search(browser, identity, keyword,
            max_results=job.max_contents_per_keyword,
            max_scrolls=job.max_pages_per_keyword, stagnant_limit=job.stagnant_pages,
            block_media=True)
    if cfg.engine.tiktok_read_mode != 'native':
        return [], 'tiktok_invalid_read_mode'
    client = client_for(account, identity, cfg)
    found, cursor, seen, stagnant = {}, 0, set(), 0
    for _ in range(job.max_pages_per_keyword):
        page = await client.search(keyword, count=min(30, job.max_contents_per_keyword), offset=cursor)
        before = len(found)
        for raw in page.items:
            aw = parse_tiktok_aweme(raw)
            if aw:
                found.setdefault(aw.aweme_id, raw)
        if page.error:
            return list(found.values())[:job.max_contents_per_keyword], page.error
        stagnant = stagnant + 1 if len(found) == before else 0
        if len(found) >= job.max_contents_per_keyword or not page.has_more or stagnant >= job.stagnant_pages:
            break
        if not page.cursor.isdecimal() or int(page.cursor) == cursor or page.cursor in seen:
            break
        seen.add(page.cursor)
        cursor = int(page.cursor)
        await asyncio.sleep(.6)
    return list(found.values())[:job.max_contents_per_keyword], ''


async def comments(browser, account, identity, cfg, item_id, *, limit=100,
                   include_replies=True, author='', target_url=''):
    if limit <= 0:
        return CommentBatch(), ''
    if cfg.engine.tiktok_read_mode == 'native':
        result = await client_for(account, identity, cfg).comments(item_id,
            count=min(200, limit), include_replies=include_replies,
            author_unique_id=author, target_url=target_url)
        raw, error, transport = result.items, result.error, 'api'
    elif cfg.engine.tiktok_read_mode == 'browser':
        raw, error = await fetch_tiktok_comments(browser, identity, item_id, set(),
            max_comments=min(200, limit), include_replies=include_replies,
            author_unique_id=author, target_url=target_url, block_media=True)
        transport = 'browser'
    else:
        return CommentBatch(error='tiktok_invalid_read_mode'), 'tiktok_invalid_read_mode'
    values = {c['comment_id']: c for c in (parse_tiktok_comment(v) for v in raw) if c}
    # Bounded traversal is not proof of full platform coverage.
    return CommentBatch(values.values(), transport=transport, error=error), error
