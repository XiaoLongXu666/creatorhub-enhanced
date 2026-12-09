import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.browser import environment


def installed(root):
    path = root / '.venv/browsers/chromium-1228/chrome-linux64/chrome'
    path.parent.mkdir(parents=True)
    path.touch()
    return str(path.parents[2])


def test_project_browser_is_found_without_shell_launcher(tmp_path, monkeypatch):
    expected = installed(tmp_path)
    monkeypatch.setattr(environment.shutil, 'which', lambda _: None)
    original = {'CUSTOM': 'preserve'}
    env = environment.browser_environment(original, root=tmp_path)
    assert env['PLAYWRIGHT_BROWSERS_PATH'] == expected
    assert original == {'CUSTOM': 'preserve'}
    assert 'DISPLAY' not in env


def test_explicit_browser_and_display_are_not_replaced(tmp_path):
    installed(tmp_path)
    original = {'PLAYWRIGHT_BROWSERS_PATH': '/explicit', 'DISPLAY': ':44', 'XAUTHORITY': '/explicit/auth'}
    assert environment.browser_environment(original, root=tmp_path) == original


def test_empty_project_cache_preserves_default_installation(tmp_path, monkeypatch):
    (tmp_path / '.venv/browsers').mkdir(parents=True)
    monkeypatch.setattr(environment.shutil, 'which', lambda _: None)
    assert 'PLAYWRIGHT_BROWSERS_PATH' not in environment.browser_environment({}, root=tmp_path)


@pytest.mark.parametrize('accessible', [True, False])
def test_only_current_users_verified_local_desktop_is_selected(tmp_path, monkeypatch, accessible):
    monkeypatch.setattr(environment.sys, 'platform', 'linux')
    monkeypatch.setattr(environment.os, 'getuid', lambda: 1000)
    monkeypatch.setattr(environment.shutil, 'which', lambda name: '/usr/bin/' + name)
    visited = []
    def run(command, **kwargs):
        visited.append(command)
        if command[1:2] == ['list-sessions']:
            return SimpleNamespace(stdout='other 2000 somebody\nown 1000 me\n')
        if command[1:2] == ['show-session']:
            assert command[2] == 'own'
            return SimpleNamespace(stdout='User=1000\nDisplay=:10\n')
        assert command == ['xdpyinfo'] and kwargs['env']['DISPLAY'] == ':10'
        return SimpleNamespace(returncode=0 if accessible else 1)
    monkeypatch.setattr(environment.subprocess, 'run', run)
    env = environment.browser_environment({}, root=tmp_path)
    assert env.get('DISPLAY') == (':10' if accessible else None)
    assert len(visited) == 3


@pytest.mark.parametrize('message,prefix', [
    ("BrowserType.launch: Executable doesn't exist at /private/install", 'browser_executable_missing:'),
    ('Missing X server or $DISPLAY', 'browser_display_unavailable:'),
    ('Unknown failure https://example.test/?token=SECRET', 'browser_operation_failed:open_browser:Error'),
])
def test_launch_failure_is_actionable_unsubmitted_and_does_not_leak_credentials(message, prefix):
    from patchright.async_api import Error
    from app.browser.fetcher import post_comment_browser
    from app.platforms.interaction import WriteState
    outcomes, before = [], AsyncMock()
    manager = SimpleNamespace(new_page=AsyncMock(side_effect=Error(message)))
    ok, reason = asyncio.run(post_comment_browser(manager, object(), 'work', 'text',
        headed=False, target_comment_id='comment', require_reply=True,
        on_outcome=outcomes.append, on_submit=before))
    assert not ok and reason.startswith(prefix) and 'SECRET' not in reason
    assert outcomes[0].state == WriteState.NOT_SUBMITTED
    assert 'browser_failure_stage:open_browser' in outcomes[0].evidence
    before.assert_not_awaited()
