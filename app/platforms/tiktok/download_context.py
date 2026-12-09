"""Prepare inputs for the existing downloader; this module never starts a download."""
from .client import _cookie_map
from .urls import parse_video_reference


def download_context(account, identity, source_url):
    if account.platform != 'tiktok' or identity.account_id != account.id:
        raise ValueError('tiktok_download_account_mismatch')
    ref = parse_video_reference(source_url)
    if not ref:
        raise ValueError('invalid_tiktok_video_reference')
    cookies = _cookie_map(getattr(account, 'creator_storage_state', ''))
    cookies.update(_cookie_map(account.storage_state))
    return {'user_agent': identity.ua, 'proxy': identity.proxy,
            'referer': ref.url, 'cookies': cookies}
