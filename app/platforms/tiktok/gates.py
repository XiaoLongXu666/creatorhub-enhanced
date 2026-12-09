"""PR8 validation gate. Existing task/risk infrastructure remains authoritative."""
from __future__ import annotations
import json
import re
from urllib.parse import parse_qs
from starlette.responses import JSONResponse


class TikTokGateMiddleware:
    def __init__(self, app, enabled):
        self.app, self.enabled = app, enabled

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] in {'GET', 'HEAD', 'OPTIONS'}:
            return await self.app(scope, receive, send)
        path = scope['path']
        # Replay the request unchanged after inspecting JSON routing fields.
        messages = []
        headers = dict(scope.get('headers', []))
        while b'application/json' in headers.get(b'content-type', b''):
            message = await receive()
            messages.append(message)
            if message['type'] != 'http.request' or not message.get('more_body'):
                break
        body = b''.join(m.get('body', b'') for m in messages)
        try:
            payload = json.loads(body) if body else {}
        except (ValueError, UnicodeDecodeError):
            payload = {}
        platforms, account_ids = set(), set()
        def inspect(value):
            if isinstance(value, dict):
                if isinstance(value.get('platform'), str):
                    platforms.add(value['platform'])
                for key in ('account_id', 'collection_account_id'):
                    candidate = value.get(key)
                    if isinstance(candidate, int) or (isinstance(candidate, str) and candidate.isdecimal()):
                        account_ids.add(int(candidate))
                for item in value.get('account_ids', []) if isinstance(value.get('account_ids'), list) else []:
                    if isinstance(item, int):
                        account_ids.add(item)
                for child in value.values():
                    inspect(child)
            elif isinstance(value, list):
                for child in value:
                    inspect(child)
        inspect(payload)
        query = parse_qs(scope.get('query_string', b'').decode())
        platforms.update(query.get('platform', []))
        account_ids.update(int(v) for v in query.get('account_id', []) if v.isdecimal())
        match = re.fullmatch(r'/api/accounts/(\d+)(?:/.*)?', path)
        if match:
            account_ids.add(int(match[1]))
        work = re.fullmatch(r'/api/account-works/(\d+)(?:/.*)?', path)
        if account_ids or work:
            from ...db import get_session
            from ...models import DouyinAccount, AccountWork
            with get_session() as session:
                if work:
                    row = session.get(AccountWork, int(work[1]))
                    if row:
                        platforms.add(row.platform)
                        account_ids.add(row.account_id)
                for account_id in account_ids:
                    row = session.get(DouyinAccount, account_id)
                    if row:
                        platforms.add(row.platform)
        resource = re.fullmatch(r'/api/(monitors|comment-watches|collections)/(\d+)(?:/.*)?', path)
        if resource:
            from ...db import get_session
            from ...models import MonitorTarget, CommentWatch, KeywordCollectionJob
            model = {'monitors': MonitorTarget, 'comment-watches': CommentWatch,
                     'collections': KeywordCollectionJob}[resource[1]]
            with get_session() as session:
                row = session.get(model, int(resource[2]))
                if row:
                    platforms.add(row.platform)
        targeted = 'tiktok' in platforms or path.startswith('/api/login/tiktok/')
        if targeted:
            allowed = (path == '/api/login/tiktok/start' or
                       re.fullmatch(r'/api/accounts/\d+/(refresh-profile|works/sync|relogin/start|open-browser)', path) or
                       re.fullmatch(r'/api/account-works/\d+/comments/sync', path))
            read_management = (path in {'/api/monitors', '/api/comment-watches', '/api/collections'} or
                re.fullmatch(r'/api/(monitors|comment-watches)/\d+(?:/(scan-now|run-now))?', path) or
                re.fullmatch(r'/api/collections/\d+(?:/(retry|cancel))?', path))
            allowed = allowed or read_management
            unsafe = isinstance(payload, dict) and any(payload.get(k) for k in ('enabled', 'download_enabled', 'download_media'))
            if read_management and unsafe:
                allowed = False
            if not allowed or not self.enabled():
                reason = ('tiktok_operation_not_enabled' if not allowed
                          else 'tiktok_web_unverified_disabled')
                return await JSONResponse({'detail': reason}, status_code=403)(scope, receive, send)
        index = 0
        async def replay():
            nonlocal index
            if index < len(messages):
                message = messages[index]
                index += 1
                return message
            return await receive()
        await self.app(scope, replay, send)
