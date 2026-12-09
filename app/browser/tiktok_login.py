"""Bounded TikTok navigation and allowlisted diagnostics, with no network retry.

Never collect page text, cookies, request headers, query values, console text or
hydration data in diagnostics. Authentication remains the caller's separate gate.
"""
from __future__ import annotations
import asyncio
from contextvars import copy_context
import re
import time
from urllib.parse import urlsplit

_ALLOWED_PATHS = {'/', '/login', '/login/phone-or-email', '/login/phone-or-email/email',
                  '/login/qrcode', '/signup', '/foryou'}


def safe_url(value):
    try:
        u = urlsplit(str(value or ''))
        if u.scheme not in {'http', 'https'}:
            return u.scheme + ':' if u.scheme in {'about', 'chrome-error'} else ''
        path = u.path if u.path in _ALLOWED_PATHS else '/[redacted]'
        return f'{u.scheme}://{u.hostname or ""}{path}'
    except ValueError:
        return ''


def error_kind(value):
    text = str(value or '')
    match = re.search(r'net::ERR_[A-Z_]+', text)
    if match:
        return match[0]
    for name in ('TimeoutError', 'TargetClosedError', 'TypeError', 'ReferenceError', 'SyntaxError'):
        if name in text or type(value).__name__ == name:
            return name
    return 'browser_error'


class LoginDiagnostics:
    def __init__(self, page):
        self.page = page
        self.started = time.monotonic()
        self.events = []
        self.state = {'phase': 'opening', 'committed': False, 'domcontentloaded': False,
                      'ready_state': 'unknown', 'page_state': 'unknown', 'final_url': '',
                      'authentication_confirmed': False}
        self.handlers = []
        self._listen('request', self.request)
        self._listen('response', self.response)
        self._listen('requestfailed', self.failed)
        self._listen('console', lambda message: self.add('console', level=message.type,
                                                     error_kind=error_kind(message.text)))
        self._listen('pageerror', lambda error: self.add('pageerror', error_kind=error_kind(error)))
        self._listen('domcontentloaded', self.dom_ready)

    def _listen(self, event, fn):
        self.page.on(event, fn)
        self.handlers.append((event, fn))

    def add(self, event, **fields):
        self.events.append({'event': event, 'elapsed_ms': round((time.monotonic()-self.started)*1000), **fields})
        self.events = self.events[-80:]

    def dom_ready(self, *_):
        self.state['domcontentloaded'] = True
        self.add('domcontentloaded')

    def request(self, request):
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            self.add('document_request', url=safe_url(request.url),
                     redirected_from=safe_url(request.redirected_from.url) if request.redirected_from else '')

    def response(self, response):
        request = response.request
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            self.add('document_response', url=safe_url(response.url), http_status=response.status)

    def failed(self, request):
        self.add('requestfailed', url=safe_url(request.url),
                 resource_type=request.resource_type, error_kind=error_kind(request.failure))

    async def inspect(self):
        self.state['final_url'] = safe_url(self.page.url)
        try:
            value = await asyncio.wait_for(self.page.evaluate('''() => {
              const text = (document.body?.innerText || '').slice(0, 16000).toLowerCase();
              const visible = selector => [...document.querySelectorAll(selector)].some(el =>
                el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
              return {ready_state: document.readyState,
                has_login: visible('[data-e2e="top-login-button"], [data-e2e="login-button"], [data-e2e="login-modal"], a[href^="/login"]') ||
                  /log in to tiktok|登录 tiktok|登录tiktok/.test(text),
                verification: /verify to continue|security verification|complete the puzzle|拖动滑块|安全验证/.test(text),
                restricted: /access denied|not available in your region|暂时无法访问/.test(text),
                has_content: visible('[data-e2e="video-desc"], [data-e2e="recommend-list-item-container"], video'),
                has_body: !!document.body && document.body.getClientRects().length > 0};
            }'''), timeout=3)
            if not isinstance(value, dict):
                value = {}
            ready = value.get('ready_state')
            self.state['ready_state'] = ready if ready in {'loading','interactive','complete'} else 'unknown'
            self.state['page_state'] = ('verification' if value.get('verification') is True else
                'restricted' if value.get('restricted') is True else
                'login' if value.get('has_login') is True else
                'content' if value.get('has_content') is True else
                'partial' if value.get('has_body') is True else 'unknown')
        except Exception as exc:
            self.add('inspect_error', error_kind=error_kind(exc))
        return self.snapshot()

    def snapshot(self):
        return {**self.state, 'events': list(self.events)}

    def detach(self):
        for event, fn in self.handlers:
            try:
                self.page.remove_listener(event, fn)
            except Exception:
                pass


async def navigate(page, diagnostics, *, visible_timeout=12, url="https://www.tiktok.com/"):
    """One navigation; timeout is diagnostic evidence, never authentication."""
    try:
        response = await page.goto(url, wait_until='commit', timeout=15000)
        diagnostics.state['committed'] = True
        if response is not None:
            diagnostics.add('navigation_commit', http_status=response.status, url=safe_url(response.url))
    except Exception as exc:
        diagnostics.add('navigation_error', error_kind=error_kind(exc))
    # Wait for usable UI separately; do not wait for every third-party script.
    if visible_timeout > 0 and not page.is_closed():
        try:
            await page.locator('[data-e2e="top-login-button"], [data-e2e="login-button"], '
                '[data-e2e="login-modal"], a[href^="/login"], video').first.wait_for(
                    state='visible', timeout=int(visible_timeout * 1000))
        except Exception as exc:
            diagnostics.add('visible_wait', error_kind=error_kind(exc))
    diagnostics.state['phase'] = 'manual_login'
    return await diagnostics.inspect()


class LoginPopups:
    """Follow only popups opened by this TikTok login page, never other accounts."""
    def __init__(self, page, diagnostics, attach):
        self.parent, self.diagnostics, self.attach = page, diagnostics, attach
        self.popups = []
        self.attach_context = copy_context()
        page.on('popup', self.opened)

    async def opened(self, popup):
        self.popups.append(popup)
        self.diagnostics.add('login_popup_opened', url=safe_url(popup.url))
        # A blocked/failed popup is observable without leaking OAuth parameters.
        popup.on('framenavigated', lambda frame: self.diagnostics.add(
            'login_popup_navigation', url=safe_url(frame.url)) if frame == popup.main_frame else None)
        popup.on('requestfailed', lambda req: self.diagnostics.add(
            'login_popup_requestfailed', url=safe_url(req.url), error_kind=error_kind(req.failure)))
        popup.on('close', lambda *_: self.closed(popup))
        if self.attach:
            self.attach_context.run(self.attach, popup)
        try:
            size = await asyncio.wait_for(enlarge_login_popup(popup), timeout=5)
            self.diagnostics.add('login_popup_resized', **size)
        except Exception as exc:
            self.diagnostics.add('login_popup_resize_error', error_kind=error_kind(exc))
        try:
            await popup.bring_to_front()
        except Exception as exc:
            self.diagnostics.add('login_popup_focus_error', error_kind=error_kind(exc))

    def closed(self, popup):
        self.diagnostics.add('login_popup_closed')
        remaining = [p for p in self.popups if p is not popup and not p.is_closed()]
        if self.attach:
            self.attach_context.run(self.attach, remaining[-1] if remaining else self.parent)

    def detach(self):
        try:
            self.parent.remove_listener('popup', self.opened)
        except Exception:
            pass


def login_window_bounds(screen, *, popup=False):
    """Ordinary, centered window with room for native decorations on all sides."""
    available_w = max(1, int(screen.get('width', 1280)))
    available_h = max(1, int(screen.get('height', 1000)))
    width = max(1, min(1100 if popup else 1280, int(available_w * .85)))
    height = max(1, min(900, int(available_h * .85)))
    return {'width': width, 'height': height,
            'left': int(screen.get('left', 0)) + (available_w - width) // 2,
            'top': int(screen.get('top', 0)) + (available_h - height) // 2}


async def resize_login_window(page, *, popup=False):
    """Resize only this TikTok login target, retaining native chrome and scrolling."""
    session = None
    try:
        screen = await asyncio.wait_for(page.evaluate(
            '({width: screen.availWidth, height: screen.availHeight, '
            'left: screen.availLeft, top: screen.availTop})'), timeout=3)
        bounds = login_window_bounds(screen, popup=popup)
        session = await page.context.new_cdp_session(page)
        window = await session.send('Browser.getWindowForTarget')
        window_id = window['windowId']
        await session.send('Browser.setWindowBounds', {
            'windowId': window_id, 'bounds': {'windowState': 'normal'}})
        await session.send('Browser.setWindowBounds', {
            'windowId': window_id, 'bounds': bounds})
        return bounds
    finally:
        if session is not None:
            await session.detach()


async def enlarge_login_popup(popup):
    return await resize_login_window(popup, popup=True)


async def session_state(page, expected_uid=''):
    """Only hydrated, matching identity proves a reopened TikTok session."""
    try:
        raw = await asyncio.wait_for(page.evaluate("""() => {
          const el = document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');
          try { return JSON.parse(el?.textContent || '{}').__DEFAULT_SCOPE__?.['webapp.app-context'] || null; }
          catch (_) { return null; }
        }"""), timeout=3)
        from ..platforms.tiktok import parse_tiktok_app_context
        user = parse_tiktok_app_context(raw)
        if user and user.get('uid') and user.get('unique_id'):
            return 'authenticated' if not expected_uid or user['uid'] == expected_uid else 'unconfirmed'
        return 'logged_out' if isinstance(raw, dict) and raw.get('isLogin') is False else 'unconfirmed'
    except Exception:
        return 'unconfirmed'
