"""Bind native XHS chat navigation to a UID in the already guarded task tab."""
import re
from urllib.parse import parse_qs, urlsplit, quote


def chat_url(uid):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', uid or ''):
        raise ValueError('xhs_recipient_id_invalid')
    return 'https://www.xiaohongshu.com/chat?openUid=' + quote(uid, safe='')


def target_url_matches(url, uid, *, profile=False):
    expected = urlsplit(chat_url(uid))
    actual = urlsplit(str(url))
    if actual.scheme != 'https' or actual.netloc != expected.netloc or actual.fragment:
        return False
    if profile and actual.path.rstrip('/') == '/user/profile/' + uid:
        return True
    if actual.path.rstrip('/') == '/chat/' + uid:  # older Web route
        return True
    return (actual.path.rstrip('/') == '/chat'
            and parse_qs(actual.query, keep_blank_values=True).get('openUid') == [uid])


async def verify_active_recipient(page, uid):
    """URL alone is insufficient: the selected native C2C row must agree.

    The native narrow view hides its sidebar, so inspect its active data IDs,
    not visibility or the recipient nickname. Missing/ambiguous state fails shut.
    """
    if not target_url_matches(page.url, uid):
        raise ValueError('target_identity_mismatch_after_entry')
    rows = page.locator('.xhs-im-conv-item--active')
    if (await rows.count() != 1 or await rows.get_attribute('data-conv-kind') != 'c2c'
            or await rows.get_attribute('data-conv-id') != uid):
        raise ValueError('xhs_active_conversation_identity_unverified')


async def open_profile_chat(page, entry, interaction, uid):
    """Open the observed native profile-entry route in the guarded task tab.

    The native button opens /chat?openUid=... in another window. Navigating to
    that same first-party route in this tab keeps the existing request/socket
    guards in force from the very first request. A visible enabled profile
    entry is required; the active C2C row is checked after navigation as well.
    No popup adoption, guessed nickname or protocol message is involved.
    """
    if (not target_url_matches(page.url, uid, profile=True)
            or urlsplit(str(page.url)).path.rstrip('/') != '/user/profile/' + uid):
        raise ValueError('target_identity_mismatch_before_entry')
    if not await entry.is_visible() or not await entry.is_enabled():
        raise ValueError('web_dm_entry_unavailable')
    await page.goto(chat_url(uid), wait_until='domcontentloaded', timeout=30000)
