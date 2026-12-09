"""Expose only the page belonging to a currently running interactive login."""
from __future__ import annotations

import asyncio
import json
import secrets
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class LoginView:
    page: Any = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    frames: dict[str, tuple[int, int, str, float]] = field(default_factory=dict)
    input_target: Any = None
    input_token: str = ""
    input_url: str = ""
    input_created: float = 0


INPUT_KEYS = frozenset({
    "Backspace", "Delete", "Tab", "Shift+Tab", "Enter", "Escape",
    "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End",
    "Shift+ArrowLeft", "Shift+ArrowRight", "Shift+Home", "Shift+End",
    "ControlOrMeta+A",
})


async def clear_input(view: LoginView) -> None:
    target, view.input_target = view.input_target, None
    view.input_token = ""
    if target is not None:
        try:
            await target.dispose()
        except Exception:
            pass


async def bind_input(view: LoginView) -> dict:
    """Bind keyboard control to the focused editable element, including iframes.

    Only focus metadata is inspected; field values never leave the login page.
    Each successful input gets a new token so uncertain requests cannot replay.
    """
    await clear_input(view)
    for frame in view.page.frames:
        target = None
        try:
            handle = await frame.evaluate_handle("""() => {
              const el = document.activeElement;
              if (!document.hasFocus() || !el || el.disabled || el.readOnly) return null;
              if (el.isContentEditable || el.tagName === 'TEXTAREA' ||
                  (el.tagName === 'INPUT' && ['text', 'password', 'tel', 'number',
                    'email', 'search', 'url'].includes(el.type))) return el;
              return null;
            }""")
            target = handle.as_element()
            if target is None:
                await handle.dispose()
                continue
            mode = await target.evaluate("""el =>
              ['numeric', 'decimal', 'tel', 'email', 'url', 'search'].includes(el.inputMode)
                ? el.inputMode : ['tel', 'number'].includes(el.type) ? 'tel' : 'text'
            """)
            # Only geometry and the static placeholder are exposed, never a
            # phone number, password or other entered value.
            bounds = await target.bounding_box()
            label = await target.get_attribute("placeholder")
            view.input_target = target
            view.input_token = secrets.token_urlsafe(24)
            view.input_url = view.page.url
            view.input_created = asyncio.get_running_loop().time()
            return {"input_token": view.input_token, "input_mode": mode,
                    "input_bounds": bounds, "input_label": str(label or "输入框")[:80]}
        except Exception:
            if target is not None:
                try:
                    await target.dispose()
                except Exception:
                    pass
    return {"input_token": "", "input_mode": "text"}


async def input_is_current(view: LoginView, token: str) -> bool:
    if (not view.input_token or not secrets.compare_digest(view.input_token, token)
            or view.input_target is None or view.page.url != view.input_url
            or asyncio.get_running_loop().time() - view.input_created > 120):
        return False
    return bool(await view.input_target.evaluate("""el =>
      el.isConnected && el === el.ownerDocument.activeElement &&
      el.ownerDocument.hasFocus() && !el.disabled && !el.readOnly
    """))


async def click_page(page, x: float, y: float) -> None:
    """Deliver one focused press/release, including to cross-origin login frames."""
    await page.bring_to_front()
    await page.mouse.move(x, y)
    # Let hover/focus handlers render before pressing. Authentication widgets
    # may install their button handlers during that render.
    await asyncio.sleep(0.05)
    await page.mouse.down(button="left")
    try:
        await asyncio.sleep(0.08)
    finally:
        await page.mouse.up(button="left")


_current: ContextVar[str | None] = ContextVar("login_view_task", default=None)
_views: dict[str, LoginView] = {}


def prepare_profile(profile_dir: Path) -> bool:
    """Block a native app probe only in this workbench's active login profile.

    Douyin requests bitbrowser:// during login. On Linux that opens a native
    'Open xdg-open?' modal, which page screenshots omit and CDP input cannot
    dismiss. A profile-local URL block prevents this unrelated app launch.
    The caller must hold the profile lock, before Chromium starts.
    """
    if get(_current.get()) is None:
        return False
    preferences = profile_dir / "Default" / "Preferences"
    original = preferences.read_text(encoding="utf-8") if preferences.exists() else None
    try:
        payload = json.loads(original) if original is not None else {}
        if not isinstance(payload, dict):
            raise ValueError
        policy = payload.setdefault("policy", {})
        if not isinstance(policy, dict):
            raise ValueError
        blocked = policy.setdefault("url_blocklist", [])
        if not isinstance(blocked, list):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("浏览器 Preferences 格式异常，已保留原文件，请检查账号环境") from None
    if "bitbrowser:*" in blocked:
        return False
    blocked.append("bitbrowser:*")
    preferences.parent.mkdir(parents=True, exist_ok=True)
    backup = preferences.with_name("Preferences.before-login-view")
    if original is not None and not backup.exists():
        backup.write_text(original, encoding="utf-8")
        backup.chmod(0o600)
    temporary = preferences.with_suffix(".login-view.tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(preferences)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def begin(task_id: str):
    _views[task_id] = LoginView()
    return _current.set(task_id)


def attach(page) -> None:
    view = _views.get(_current.get())
    if view is not None:
        view.page = page
        view.frames.clear()


def get(task_id: str) -> LoginView | None:
    return _views.get(task_id)


def end(task_id: str, token) -> None:
    _views.pop(task_id, None)
    _current.reset(token)
