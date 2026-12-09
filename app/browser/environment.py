"""Resolve installed browser assets and the current user's existing desktop.

Only fill missing environment variables. Never create a display, change a
Profile, or silently override an explicitly selected browser installation.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def browser_environment(environ=None, *, root=None):
    env = dict(os.environ if environ is None else environ)
    root = Path(root) if root is not None else Path(__file__).resolve().parents[2]
    bundled = root / '.venv' / 'browsers'
    if 'PLAYWRIGHT_BROWSERS_PATH' not in env and bundled.is_dir():
        # An empty cache is not an installation. Leave Patchright's normal
        # user cache intact on installations that do not use project assets.
        patterns = ('chromium-*/chrome-linux*/chrome', 'chromium-*/chrome-win*/chrome.exe',
                    'chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium')
        if any(p.is_file() for pattern in patterns for p in bundled.glob(pattern)):
            env['PLAYWRIGHT_BROWSERS_PATH'] = str(bundled.resolve())
    if not sys.platform.startswith('linux') or 'DISPLAY' in env or env.get('WAYLAND_DISPLAY'):
        return env
    if not shutil.which('loginctl') or not shutil.which('xdpyinfo'):
        return env
    try:
        sessions = subprocess.run(['loginctl', 'list-sessions', '--no-legend', '--no-pager'],
            capture_output=True, text=True, timeout=2, check=True).stdout.splitlines()
        own = [row.split()[0] for row in sessions
               if len(row.split()) >= 2 and row.split()[1] == str(os.getuid())]
        for sid in own[:8]:
            if not re.fullmatch(r'[A-Za-z0-9_-]+', sid):
                continue
            details = subprocess.run(['loginctl', 'show-session', sid, '--property=User', '--property=Display'],
                capture_output=True, text=True, timeout=2, check=True).stdout
            props = dict(line.split('=', 1) for line in details.splitlines() if '=' in line)
            display = props.get('Display', '')
            if props.get('User') != str(os.getuid()) or not re.fullmatch(r':\d+(?:\.\d+)?', display):
                continue
            candidate = dict(env, DISPLAY=display)
            probe = subprocess.run(['xdpyinfo'], env=candidate, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=2, check=False)
            if probe.returncode == 0:
                env['DISPLAY'] = display
                break
    except (OSError, subprocess.SubprocessError):
        # Missing/unreachable desktop remains a normal, explicit launch error.
        pass
    return env


def launch_error_reason(exc, stage):
    """Actionable error categories without URLs, credentials or launch argv."""
    message = str(exc).lower()
    if 'executable doesn\'t exist' in message or 'executable not found' in message:
        return 'browser_executable_missing:未找到浏览器内核，请检查浏览器安装目录并重启服务'
    if 'missing x server' in message or 'without having a xserver' in message or 'cannot open display' in message:
        return 'browser_display_unavailable:未连接可用图形桌面，请从已登录桌面启动或配置 DISPLAY'
    if isinstance(exc, ValueError) and re.fullmatch(r'[a-z][a-z0-9_]*(?::[a-z0-9_=-]+)*', str(exc)):
        return str(exc)  # existing validated reason codes remain compatible
    if type(exc).__name__ == 'TimeoutError':
        return f'browser_timeout:{stage}'
    return f'browser_operation_failed:{stage}:{type(exc).__name__}'
