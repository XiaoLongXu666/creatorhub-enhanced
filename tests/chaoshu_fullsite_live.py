"""Explicit read-only browser audit of the running workbench, never sends.

Run with the project Python and PLAYWRIGHT_BROWSERS_PATH=.venv/browsers.
Only GET requests to the selected loopback service reach the network.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from patchright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWPORTS = [(1920, 1080), (1440, 900), (1280, 800), (390, 844)]
PLATFORMS = ['douyin', 'xhs', 'tiktok', 'kuaishou', 'shipinhao']


def audit(origin):
    assert urlparse(origin).hostname in ('127.0.0.1', 'localhost')
    output = ROOT / 'artifacts'
    report = {'origin': origin, 'viewports': VIEWPORTS, 'views': [], 'screenshots': [],
              'errors': [], 'blocked_writes': [], 'blocked_external': 0, 'http_errors': []}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(reduced_motion='reduce')
        context.add_init_script("localStorage.setItem('creatorhub-appearance', JSON.stringify({theme:'dark',density:'comfortable',motion:'reduced'}))")

        def guard(route):
            request = route.request
            if request.method != 'GET':
                report['blocked_writes'].append({'method': request.method, 'path': urlparse(request.url).path})
                route.abort()
            elif urlparse(request.url).netloc != urlparse(origin).netloc:
                report['blocked_external'] += 1
                route.abort()
            else:
                route.continue_()

        context.route('**/*', guard)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on('pageerror', lambda e: report['errors'].append(str(e)))
        page.on('response', lambda r: report['http_errors'].append({'path': urlparse(r.url).path, 'status': r.status}) if r.status >= 400 else None)
        page.goto(origin, wait_until='networkidle')
        close = page.get_by_role('button', name='关闭新手向导', exact=True)
        if close.is_visible():
            close.click()

        def menu():
            toggle = page.locator('#nav-toggle')
            if toggle.is_visible() and toggle.get_attribute('aria-expanded') != 'true':
                toggle.click()

        def screenshot(name):
            filename = f'chaoshu-live-{name}.png'
            page.screenshot(path=str(output / filename), full_page=False)
            report['screenshots'].append('artifacts/' + filename)

        for width, height in VIEWPORTS:
            page.set_viewport_size({'width': width, 'height': height})
            for platform in PLATFORMS:
                page.locator(f'.pswitch [data-pf="{platform}"]').click()
                menu()
                routes = page.locator('.navitem').evaluate_all("nodes => nodes.filter(n => n.getClientRects().length && getComputedStyle(n).display !== 'none').map(n => n.dataset.tab)")
                for route in routes:
                    menu()
                    page.locator(f'.navitem[data-tab="{route}"]').click()
                    page.wait_for_function('(route) => document.body.dataset.csPage === route', arg=route)
                    page.wait_for_timeout(90)
                    page.evaluate('window.scrollTo(0,0)')
                    result = page.evaluate("""() => ({
                      width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth,
                      panel: [...document.querySelectorAll('main > [data-panel]')].filter(n=>n.getClientRects().length).map(n=>n.dataset.panel),
                      palette:getComputedStyle(document.body).getPropertyValue('--acc').trim(),
                      tables:[...document.querySelectorAll('.table-wrap')].filter(n=>n.getClientRects().length).length
                    })""")
                    result.update(platform=platform, route=route, viewport=[width, height])
                    if result['scroll'] > result['width'] + 2:
                        report['errors'].append(f'overflow {platform}/{route}/{width}: {result["scroll"]}')
                    report['views'].append(result)
                    if (platform == 'douyin' and width in (1440, 390)) or route == 'overview' or (route in ('accounts', 'comments', 'hub') and width == 1440):
                        screenshot(f'{platform}-{route}-{width}')
                    # Inspect every existing tab without changing any form value.
                    for tab in page.locator('[data-panel="' + route + '"] [role=tab]').all():
                        if tab.is_visible():
                            tab.click()
                            page.wait_for_timeout(60)
                            if page.evaluate('document.documentElement.scrollWidth > innerWidth + 2'):
                                report['errors'].append(f'tab overflow {platform}/{route}/{width}/{tab.inner_text()}')
                    if platform == 'douyin' and width in (1440, 390) and route in ('monitors', 'comments', 'collections', 'notifications'):
                        page.locator('#wb-create').click()
                        screenshot(f'{platform}-{route}-form-{width}')
                        page.keyboard.press('Escape')
                    if route == 'hub':
                        for tab in page.locator('[data-hubtab]').all():
                            if tab.is_visible():
                                tab.click()
                                page.wait_for_timeout(60)
                                name = tab.get_attribute('data-hubtab')
                                if page.evaluate('document.documentElement.scrollWidth > innerWidth + 2'):
                                    report['errors'].append(f'hub overflow {platform}/{name}/{width}')
                                if name == 'dm' and width in (1440, 390):
                                    screenshot(f'{platform}-dm-{width}')
                print(f'Checked {platform} {width}x{height}: {len(routes)} routes', flush=True)
        browser.close()
    (output / 'chaoshu-live-audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'views': len(report['views']), 'errors': report['errors'], 'blocked_writes': report['blocked_writes']}, ensure_ascii=False))
    return 1 if report['errors'] or report['blocked_writes'] else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', default='http://127.0.0.1:18000')
    parser.add_argument('--run', action='store_true', required=True)
    args = parser.parse_args()
    raise SystemExit(audit(args.origin))
