"""TikTok manual scans on existing models and account guards; no scheduler/writes."""
import json
import time
from datetime import datetime, timezone

from sqlmodel import select
from ..db import get_session
from ..models import MonitorTarget, ContentRecord, DouyinAccount, CommentWatch, CommentRecord
from ..comment_reads import CommentBatch, save_read_state
from ..browser.tiktok_fetcher import fetch_tiktok_profile_works
from ..platforms.tiktok import reads
from ..platforms.tiktok.extract import parse_tiktok_aweme


class TikTokReadMixin:
    def _tiktok_account(self, account_id):
        if not self.cfg.engine.tiktok_web_enabled:
            raise ValueError('tiktok_web_unverified_disabled')
        with get_session() as session:
            acc = session.get(DouyinAccount, account_id) if account_id else None
            if not acc or acc.platform != 'tiktok' or acc.status != 'active' or not acc.storage_state:
                raise ValueError('TikTok 读取必须绑定已登录的 TikTok 账号')
            if self._proxy_bad(acc):
                raise ValueError('TikTok 账号代理标记为不可用')
            return acc

    async def _scan_tiktok_target_locked(self, target_id):
        from .monitor import _monitor_strategy, _monitor_content_matches
        with get_session() as session:
            target = session.get(MonitorTarget, target_id)
        error, added, selected = '', 0, []
        try:
            acc = self._tiktok_account(target.account_id)
            identity = self.browser.identity_for(acc)
            strategy = _monitor_strategy(target, default_scrolls=6, default_items=5)
            items, error = await fetch_tiktok_profile_works(self.browser, identity, target.sec_uid,
                max_results=100, max_scrolls=strategy['max_scrolls'], block_media=True)
            # Failure must not advance the first successful scan/backfill watermark.
            if error:
                raise ValueError(error)
            values = {aw.aweme_id: aw for aw in (parse_tiktok_aweme(raw) for raw in items) if aw}
            selected = sorted(values.values(), key=lambda aw: (aw.create_time, aw.aweme_id), reverse=True)
            since = int(target.created_at.replace(tzinfo=timezone.utc).timestamp())
            backfill = target.initial_backfill_count
            if target.last_scan_at is None and backfill >= 0:
                current = [aw for aw in selected if aw.create_time >= since]
                historical = [aw for aw in selected if aw.create_time and aw.create_time < since]
                selected = current + historical[:backfill]
            elif target.last_scan_at is not None:
                selected = [aw for aw in selected if not aw.create_time or aw.create_time >= since]
            with get_session() as session:
                known = set(session.exec(select(ContentRecord.aweme_id).where(ContentRecord.target_id == target_id)).all())
                for aw in selected:
                    if aw.aweme_id in known or not _monitor_content_matches(aw, strategy):
                        continue
                    if strategy['max_items'] and added >= strategy['max_items']:
                        break
                    known.add(aw.aweme_id)
                    # Keep the existing downloader's media snapshot contract, but never enqueue it.
                    media = [{'url': m.url, 'kind': m.kind, 'ext': m.ext, 'index': m.index,
                              'source_url': aw.source_url} for m in aw.medias]
                    session.add(ContentRecord(platform='tiktok', target_id=target_id,
                        aweme_id=aw.aweme_id, desc=aw.desc, media_type=aw.media_type,
                        quality=aw.quality_label, create_time=aw.create_time, cover_url=aw.cover or '',
                        like_count=aw.like_count, comment_count=aw.comment_count, duration=aw.duration,
                        media_json=json.dumps(media), download_status='skipped'))
                    added += 1
                session.commit()
        except Exception as exc:
            error = str(exc)
        with get_session() as session:
            target = session.get(MonitorTarget, target_id)
            target.last_error = error
            if not error:
                target.last_scan_at = datetime.utcnow()
            session.add(target); session.commit()
        return {'ok': not error, 'new': added, 'scanned': len(selected), 'error': error}

    async def _scan_tiktok_watch_locked(self, watch_id):
        with get_session() as session:
            watch = session.get(CommentWatch, watch_id)
        error, added = '', 0
        try:
            acc = self._tiktok_account(watch.account_id)
            identity = self.browser.identity_for(acc)
            settings = self._comment_watch_settings(watch_id)
            works = [(watch.aweme_id, watch.sec_uid, '')]
            if watch.kind == 'user':
                items, error = await fetch_tiktok_profile_works(self.browser, identity, watch.sec_uid,
                    max_results=100, max_scrolls=settings['max_scrolls'], block_media=True)
                if error:
                    raise ValueError(error)
                parsed = {aw.aweme_id: aw for aw in (parse_tiktok_aweme(raw) for raw in items) if aw}
                ordered = sorted(parsed.values(), key=lambda aw: (aw.create_time, aw.aweme_id), reverse=True)
                cutoff = int(time.time()) - settings['recent_days'] * 86400
                works = [(aw.aweme_id, watch.sec_uid, aw.source_url) for aw in ordered
                         if not aw.create_time or aw.create_time >= cutoff][:settings['recent_works']]
            for item_id, author, url in works:
                batch, error = await reads.comments(self.browser, acc, identity, self.cfg, item_id,
                    limit=min(200, settings['max_scrolls'] * 20), author=author, target_url=url)
                with get_session() as session:
                    known = set(session.exec(select(CommentRecord.comment_id).where(
                        CommentRecord.watch_id == watch_id, CommentRecord.aweme_id == item_id)).all())
                    for comment in batch:
                        if comment['comment_id'] not in known:
                            known.add(comment['comment_id'])
                            session.add(CommentRecord(platform='tiktok', watch_id=watch_id,
                                aweme_id=item_id, collection_account_id=acc.id, **comment))
                            added += 1
                    row = session.get(CommentWatch, watch_id)
                    save_read_state(row, batch, work_id=item_id)
                    session.add(row); session.commit()
                if error:
                    break
        except Exception as exc:
            error = str(exc)
        with get_session() as session:
            row = session.get(CommentWatch, watch_id)
            row.last_error = error
            if not error:
                row.last_scan_at = datetime.utcnow()
            else:
                save_read_state(row, error=error, work_id=watch.aweme_id)
            row.comment_count = len(session.exec(select(CommentRecord.id).where(CommentRecord.watch_id == watch_id)).all())
            session.add(row); session.commit()
        return {'ok': not error, 'new_comments': added, 'error': error}
