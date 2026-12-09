"""Verify current-user responses on the existing webpage, never public authors.

Bounded navigation/read retry only; no login, writes or cached identity grants.
"""
import asyncio
import hashlib
import json
import logging
import re
from urllib.parse import quote, urlsplit


log = logging.getLogger(__name__)


class PageIdentityGuard:
    def __init__(self, account, *, exact_reply=False):
        self.account = account
        self.exact_reply = exact_reply
        self.route_pattern = None
        self.page = None
        self.identity = None
        self.cookies = None
        self.pending = set()
        self.failure = 'browser_identity_response_missing'
        self.self_url = ''
        self.requests_seen = 0
        self.responses_seen = 0
        self.http_status = None
        self.fields = []
        self.navigations = []
        self.read_retried = False
        self.network_session = None
        self.blocked_write_paths = set()

    async def _cookie_digest(self):
        keys = {'sessionid', 'sessionid_ss', 'sid_tt', 'web_session'}
        rows = await self.page.context.cookies()
        values = sorted((r['domain'], r['name'], r['value']) for r in rows if r['name'] in keys)
        if not values:
            raise ValueError('browser_session_identity_unavailable')
        return hashlib.sha256(json.dumps(values).encode()).hexdigest()

    def _is_self_read(self, request):
        url = urlsplit(request.url)
        domain = 'douyin.com' if self.account.platform == 'douyin' else 'xiaohongshu.com'
        path = '/aweme/v1/web/user/profile/self' if self.account.platform == 'douyin' else '/api/sns/web/v2/user/me'
        return (request.method == 'GET' and url.scheme == 'https'
                and (url.hostname == domain or (url.hostname or '').endswith('.' + domain))
                and url.path.rstrip('/') == path)

    def request(self, request):
        if self._is_self_read(request):
            self.requests_seen += 1
            self.self_url = request.url  # internal only; signed URLs never enter diagnostics

    def request_failed(self, request):
        if self._is_self_read(request):
            self._reject('browser_identity_request_failed')

    def response(self, response):
        if self._is_self_read(response.request):
            self.responses_seen += 1
            self.self_url = response.url
            work = asyncio.create_task(self.consume(response))
            self.pending.add(work)
            work.add_done_callback(self.pending.discard)

    def _reject(self, reason, *, fatal=False):
        # An actual identity conflict or server refusal cannot be overwritten
        # by a later matching/cached response in this execution.
        if self.identity is not False:
            self.failure = reason
            self.identity = False if fatal else None

    async def consume(self, response):
        if self.identity is False:
            return
        self.http_status = response.status
        if response.status != 200:
            self._reject('browser_identity_response_http_error', fatal=True)
            return
        try:
            data = await asyncio.wait_for(response.json(), timeout=5)
        except Exception:
            self._reject('browser_identity_response_unreadable')
            return
        if self.identity is False:
            return
        if not isinstance(data, dict):
            self._reject('browser_identity_fields_missing')
            return
        if self.account.platform == 'douyin':
            from .fetcher import _extract_user
            if data.get('status_code') not in (None, 0, '0'):
                self._reject('browser_identity_response_rejected', fatal=True)
                return
            user = _extract_user(data) or {}
            if not user:
                nested = data.get('data') if isinstance(data.get('data'), dict) else {}
                # A partial response can still prove a UID conflict. Missing
                # sec_uid must not conceal that conflict during a read retry.
                user = next((u for u in (data.get('user'), data.get('user_info'),
                             nested.get('user'), nested.get('user_info'), data)
                             if isinstance(u, dict) and u.get('uid')), {})
            expected = {'sec_uid': str(self.account.sec_uid or '')}
            if self.account.uid:
                expected['uid'] = str(self.account.uid)
        else:
            if data.get('success') is False or data.get('code') not in (None, 0, '0'):
                self._reject('browser_identity_response_rejected', fatal=True)
                return
            user = data.get('data') or {}
            if not isinstance(user, dict):
                user = {}
            if user.get('guest'):
                self._reject('browser_login_required', fatal=True)
                return
            expected = {'user_id': str(self.account.sec_uid or '')}
        self.fields = sorted(k for k in ('uid', 'sec_uid', 'user_id', 'guest') if k in user)
        # Compare every supplied typed ID before considering incomplete fields.
        # Never substitute a display ID, nickname, public author or localStorage.
        if any(str(user[k]) != v for k, v in expected.items() if user.get(k) not in (None, '')):
            self._reject('browser_logged_in_identity_mismatch', fatal=True)
        elif any(not v for v in expected.values()):
            self._reject('browser_account_identity_incomplete', fatal=True)
        elif any(user.get(k) in (None, '') for k in expected):
            self._reject('browser_identity_fields_missing')
        else:
            self.identity = True
            self.failure = ''

    def diagnostic_evidence(self):
        return ('browser_identity_check:' + json.dumps({
            'platform': self.account.platform, 'requests_seen': self.requests_seen,
            'responses_seen': self.responses_seen, 'http_status': self.http_status,
            'identity_fields': self.fields, 'navigations': self.navigations,
            'read_retried': self.read_retried, 'reason': self.failure,
            'service_worker_network_bypass': self.network_session is not None,
            'blocked_write_paths': sorted(self.blocked_write_paths),
        }, ensure_ascii=False, sort_keys=True),)

    async def _settle(self):
        if self.pending:
            _, remaining = await asyncio.wait(tuple(self.pending), timeout=5)
            if remaining:
                self._reject('browser_identity_response_unreadable')
                for task in remaining:
                    task.cancel()
                await asyncio.gather(*remaining, return_exceptions=True)

    async def _wait_identity(self):
        for _ in range(60):  # bounded hydration wait, not a send retry
            if self.identity is not None:
                break
            await self.page.wait_for_timeout(250)
        await self._settle()

    def _require_identity(self):
        if self.identity is not True:
            log.warning('Browser identity check stopped account=%s %s',
                        self.account.id, self.diagnostic_evidence()[0])
            raise ValueError(self.failure or 'browser_identity_response_missing')

    async def prepare(self, page):
        self.page = page
        page.on('request', self.request)
        page.on('requestfailed', self.request_failed)
        page.on('response', self.response)
        # Make this owned task tab's native requests observable by Playwright.
        # Do not unregister workers, alter the account Profile, or trust an
        # unchecked controller. Failure to establish CDP coverage fails closed.
        try:
            self.network_session = await page.context.new_cdp_session(page)
            await self.network_session.send('Network.enable')
            await self.network_session.send('Network.setBypassServiceWorker', {'bypass': True})
        except Exception:
            if self.network_session is not None:
                await self.network_session.detach()
            self.network_session = None
            raise ValueError('service_worker_write_cannot_be_verified') from None
        if self.exact_reply:
            # The existing CommentWriteProbe is installed later and permits
            # ONLY its exact target/content request. All unknown writes stop.
            self.route_pattern = re.compile(r'https://(?:[A-Za-z0-9-]+\.)*(?:douyin|xiaohongshu)\.com/.*')
            async def read_only(route):
                path = urlsplit(route.request.url).path.rstrip('/')
                if route.request.method in {'GET', 'HEAD', 'OPTIONS'} or path == '/api/sns/web/v1/feed':
                    return await route.continue_()
                if '/comment/' in path and len(self.blocked_write_paths) < 16:
                    self.blocked_write_paths.add(path)  # paths only, never signed query strings
                await route.abort()
            await page.route(self.route_pattern, read_only)
            if not hasattr(page, 'route_web_socket'):
                raise ValueError('websocket_write_guard_unavailable')
            async def block_socket(socket):
                await socket.close()
            await page.route_web_socket('**/*', block_socket)
        if not self.account.sec_uid:
            self._reject('browser_account_identity_incomplete', fatal=True)
            self._require_identity()
        if self.account.platform == 'douyin':
            # Reuse the self-profile reader's navigation strategy. An explicit
            # own-profile URL is only a trigger; profile/other is never accepted.
            urls = [('self', 'https://www.douyin.com/user/self'),
                    ('own_profile', 'https://www.douyin.com/user/' + quote(self.account.sec_uid, safe=''))]
        else:
            urls = [('home', 'https://www.xiaohongshu.com/'),
                    ('explore', 'https://www.xiaohongshu.com/explore')]
        for label, url in urls:
            self.navigations.append(label)
            try:
                await page.goto(url, wait_until='domcontentloaded', timeout=30000)
            except Exception:
                self._reject('browser_identity_navigation_failed')
            current = urlsplit(page.url)
            if (current.hostname or '').startswith('passport.') or current.path.startswith('/login'):
                self._reject('browser_login_required', fatal=True)
            await self._wait_identity()
            if self.identity is not None:
                break
        current = urlsplit(page.url)
        if (self.identity is None and self.account.platform == 'douyin'
                and current.scheme == 'https' and current.hostname == 'www.douyin.com'):
            from .fetcher import _refetch_in_page
            self.read_retried = True
            # The homepage may cache self data and emit no current-user request.
            # Read the existing self endpoint once, using the page's fetch stack.
            # Consume its HTTP response through the listener, not the return body.
            self_url = self.self_url or ('https://www.douyin.com/aweme/v1/web/user/profile/self/'
                                         '?aid=6383&device_platform=webapp')
            try:
                await asyncio.wait_for(_refetch_in_page(page, self_url), timeout=8)
                await self._wait_identity()
            except Exception:
                self._reject('browser_identity_request_failed')
        self._require_identity()
        self.cookies = await self._cookie_digest()

    async def validate(self):
        if self.network_session is not None:
            try:
                # Reassert on the same tab immediately before every write. A
                # disconnected CDP session cannot silently retain permission.
                await self.network_session.send('Network.setBypassServiceWorker', {'bypass': True})
            except Exception:
                raise ValueError('service_worker_write_cannot_be_verified') from None
        elif await self.page.evaluate('Boolean(navigator.serviceWorker && navigator.serviceWorker.controller)'):
            raise ValueError('service_worker_write_cannot_be_verified')
        await self._settle()
        self._require_identity()
        if await self._cookie_digest() != self.cookies:
            raise ValueError('browser_account_changed_before_submit')

    async def check_contact_restrictions(self):
        """Read visible refusal notices; never click, create a session or send."""
        for text in ('对方不允许陌生人私信', '对方已关闭私信', '对方拒收消息',
                     '暂时无法发送消息', '你已被对方拉黑', '私信功能已被限制'):
            notices = self.page.get_by_text(text, exact=True)
            for index in range(min(await notices.count(), 8)):
                if await notices.nth(index).is_visible():
                    raise ValueError('recipient_contact_restricted:' + text)

    async def close(self):
        if self.page:
            self.page.remove_listener('request', self.request)
            self.page.remove_listener('requestfailed', self.request_failed)
            self.page.remove_listener('response', self.response)
            if self.exact_reply and self.route_pattern is not None:
                # route_web_socket has no unroute API. Retire this owned task
                # tab, retaining BrowserManager's account context/profile.
                try:
                    await self.page.close()
                except Exception:
                    pass
        for task in tuple(self.pending):
            task.cancel()
        if self.pending:
            await asyncio.gather(*tuple(self.pending), return_exceptions=True)
        if self.network_session is not None:
            try:
                await self.network_session.send('Network.setBypassServiceWorker', {'bypass': False})
                await self.network_session.detach()
            except Exception:
                pass
            self.network_session = None
