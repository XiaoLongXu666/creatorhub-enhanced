"""PR0 infrastructure adapter: use a pinned temporary Chromium, block networking.

Does not modify production code, fixtures, CSS, assertions or expected results.
Loaded explicitly with pytest -p pytest_browser_adapter.
"""
import os
from urllib.parse import urlsplit
import pytest

@pytest.fixture(autouse=True)
def pr0_browser_environment(monkeypatch, request):
    if request.node.get_closest_marker('local_cdp') is None:
        return
    from patchright.sync_api import BrowserType, BrowserContext
    launch = BrowserType.launch
    route_method = BrowserContext.route
    def pinned_launch(self, *args, **kwargs):
        kwargs.pop('channel', None)
        kwargs['executable_path'] = self.executable_path
        return launch(self, *args, **kwargs)
    def route_guard(self, url, handler, **kwargs):
        def guarded(route):
            parsed = urlsplit(route.request.url)
            if parsed.hostname not in {'127.0.0.1','localhost'} or parsed.path.startswith('/api/'):
                route.abort()
            else:
                handler(route)
        return route_method(self, url, guarded, **kwargs)
    monkeypatch.setattr(BrowserType, 'launch', pinned_launch)
    monkeypatch.setattr(BrowserContext, 'route', route_guard)
