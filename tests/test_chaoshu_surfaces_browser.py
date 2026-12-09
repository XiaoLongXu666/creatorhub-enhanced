"""Owned web surfaces: real renderer, isolated service state, no real writes."""
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest
from patchright.sync_api import sync_playwright
from test_web_appearance_browser import ui, navigate, assert_no_overflow

pytestmark = [pytest.mark.local_cdp, pytest.mark.skipif(
    os.environ.get('CREATORHUB_RUN_LOCAL_CDP') != '1', reason='isolated browser opt-in')]
SIZES = [(1920, 1080), (1440, 900), (1280, 800), (390, 844)]


def capture(page, name):
    if directory := os.environ.get('CREATORHUB_UI_ARTIFACTS'):
        page.screenshot(path=str(Path(directory) / f'chaoshu-{name}.png'))


@pytest.mark.parametrize('width,height', SIZES)
def test_workbench_chaoshu_pages_and_forms(ui, width, height):
    page, errors = ui
    page.set_viewport_size({'width': width, 'height': height})
    page.locator('[data-theme-choice=dark]').click()
    mobile = width <= 860
    for route in ['overview', 'accounts', 'hub', 'monitors', 'comments', 'danmaku',
                  'collections', 'autocomment', 'publish', 'share-download', 'queue',
                  'notifications', 'settings', 'risk-control']:
        navigate(page, route, mobile=mobile)
        assert_no_overflow(page, f'chaoshu-{route}-{width}')
        for tab in page.locator(f'[data-panel="{route}"] [role=tab]').all():
            if tab.is_visible():
                tab.click()
                assert_no_overflow(page, f'chaoshu-{route}-{tab.inner_text()}-{width}')
        if route in ['monitors', 'comments', 'collections', 'danmaku', 'autocomment', 'notifications']:
            page.locator('#wb-create').click()
            sheet = page.locator('.wb-sheet[data-state=open]')
            box = sheet.bounding_box()
            assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
            assert box['y'] >= 0 and box['y'] + box['height'] <= height + 1
            # Native submit controls are still present in the original form.
            actions = sheet.locator('.form-actions button').all()
            if actions:
                actions[-1].scroll_into_view_if_needed()
                assert actions[-1].is_visible()
            page.keyboard.press('Escape')
        if route == 'hub':
            page.locator('[data-hubtab=dm]').click()
            assert_no_overflow(page, f'chaoshu-dm-{width}')
    assert errors == []


@pytest.fixture
def desktop_page(tmp_path):
    from desktop.launcher import prepare_home
    from desktop.controller import Controller
    from desktop.web_shell import ShellServer
    prepare_home(tmp_path)
    controller = Controller(tmp_path, install_browser=False)
    controller.preferences['open_on_ready'] = False
    server = ShellServer(controller)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(reduced_motion='reduce')
            context.route('**/*', lambda r: r.continue_() if r.request.method == 'GET' and urlparse(r.request.url).netloc == urlparse(server.origin).netloc else r.abort())
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.on('response', lambda r: errors.append(f'HTTP {r.status}: {urlparse(r.url).path}') if r.status >= 400 and urlparse(r.url).path != '/favicon.ico' else None)
            page.goto(server.origin, wait_until='networkidle')
            yield page, errors
            assert controller.process is None and controller.worker is None
            assert not (tmp_path / 'data' / 'creatorhub.db').exists()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize('width,height', SIZES)
def test_desktop_chaoshu_routes_and_dialogs(desktop_page, width, height):
    page, errors = desktop_page
    page.set_viewport_size({'width': width, 'height': height})
    # Local appearance only, no preference or lifecycle endpoint is called.
    page.evaluate("document.documentElement.dataset.theme='dark'")
    for route in ['workspace', 'activity', 'guides', 'settings']:
        page.locator(f'a[href="#/{route}"]').first.click()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 2'), route
        capture(page, f'desktop-{route}-{width}')
    page.locator('a[href="#/workspace"]').first.click()
    page.get_by_role('button', name='文件与数据', exact=False).click()
    dialog = page.get_by_role('dialog')
    assert dialog.is_visible()
    box = dialog.bounding_box()
    assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
    capture(page, f'desktop-data-{width}')
    page.keyboard.press('Escape')
    page.get_by_role('button', name='诊断与帮助', exact=False).click()
    assert page.get_by_role('dialog').is_visible()
    page.keyboard.press('Escape')
    assert errors == []


@pytest.mark.parametrize('width,height', SIZES)
def test_guide_chaoshu_all_pages(tmp_path, width, height):
    from preview.build_preview import build_guide
    build_guide(tmp_path)
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(tmp_path)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width': width, 'height': height}, reduced_motion='reduce')
            context.route('**/*', lambda r: r.continue_() if urlparse(r.request.url).netloc == urlparse(origin).netloc else r.abort())
            page = context.new_page()
            for route in ['', 'douyin', 'xhs', 'kuaishou', 'shipinhao']:
                page.goto(origin + '/' + route, wait_until='networkidle')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 2'), route
                assert page.locator('h1').is_visible()
                if route in ['', 'douyin']:
                    capture(page, f'guide-{route or "index"}-{width}')
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
