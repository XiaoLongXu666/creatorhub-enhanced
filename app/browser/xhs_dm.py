"""Single-attempt browser submission semantics for Xiaohongshu direct messages."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import traceback
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from .xhs_selectors import find_visible, selector_diagnostic

log = logging.getLogger(__name__)


def _entry_error(exc: Exception, stage: str) -> str:
    # SDK errors can contain signed URLs or editor text. Keep code locations,
    # not exception messages, request bodies, locals or session information.
    locations = ','.join(
        f'{Path(frame.filename).name}:{frame.name}:{frame.lineno}'
        for frame in traceback.extract_tb(exc.__traceback__)[-3:])
    log.warning('xhs_dm_entry_failed stage=%s type=%s locations=%s',
                stage, type(exc).__name__, locations)
    return f'打开私信入口失败: {type(exc).__name__} (stage={stage})'


_DM_WRITE_PATHS = (
    "/api/im/web/short_link/send_message",
    "/api/im/web/message/send",
    "/api/im/web/msg/send",
    "/api/im/web/chat/send",
    "/api/im/web/message/create",
    "/api/im/web/msg/create",
)


async def _mark_submit(on_submit: Any) -> None:
    if on_submit is None:
        return
    result = on_submit()
    if inspect.isawaitable(result):
        await result


class _SubmitLocator:
    """Record the durable boundary immediately before the sole click."""

    def __init__(self, locator: Any, submitted: dict, on_submit: Any):
        self._locator = locator
        self._submitted = submitted
        self._on_submit = on_submit

    def __getattr__(self, name: str):
        return getattr(self._locator, name)

    async def click(self, *args, **kwargs):
        await _mark_submit(self._on_submit)
        self._submitted["dispatched"] = True
        return await self._locator.click(*args, **kwargs)


def _is_xhs_dm_write_response(response: Any) -> bool:
    try:
        parsed = urlsplit(str(response.url or ""))
        host = str(parsed.hostname or "").lower()
        path = str(parsed.path or "").rstrip("/").lower()
        method = str(getattr(response.request, "method", "") or "").upper()
        status = int(response.status)
        return (
            (host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com"))
            and method == "POST"
            and 200 <= status < 300
            and path in _DM_WRITE_PATHS
        )
    except Exception:
        return False


def _dm_response_handler(evidence: dict, submitted: dict):
    def on_response(response):
        if submitted["dispatched"] and _is_xhs_dm_write_response(response):
            evidence["responses"].append(response)
    return on_response


def _payload_result(payload: Any) -> Literal["accepted", "rejected", "unknown"]:
    if not isinstance(payload, dict):
        return "unknown"
    root_success = payload.get("success")
    data = payload.get("data")
    data_success = data.get("success") if isinstance(data, dict) else None
    if root_success is False or data_success is False:
        return "rejected"
    code_results: list[bool] = []
    for key in ("code", "result_code"):
        if key not in payload:
            continue
        value = payload[key]
        accepted_code = not isinstance(value, bool) and (
            value == 0 or str(value).strip() == "0")
        code_results.append(accepted_code)
        if not accepted_code:
            return "rejected"
    if root_success is True or data_success is True or any(code_results):
        return "accepted"
    return "unknown"


async def _consume_responses(evidence: dict) -> bool:
    while evidence["responses"]:
        response = evidence["responses"].pop(0)
        try:
            payload = await asyncio.wait_for(response.json(), timeout=4)
            result = _payload_result(payload)
        except Exception:
            result = "unknown"
        if result == "accepted":
            evidence["accepted"] = True
            return True
        if result == "rejected":
            evidence["business_rejected"] = True
            evidence["rejection_reason"] = (
                f"api_rejected:code={payload.get('code', payload.get('result_code'))}:"
                + str(payload.get('msg') or payload.get('message') or 'platform_refused')[:200])
    return bool(evidence["accepted"])


async def _exact_text_count(page: Any, text: str) -> int | None:
    try:
        return max(0, int(await page.get_by_text(text, exact=True).count()))
    except Exception:
        return None


async def _sent_bubble_count(page: Any, text: str) -> int | None:
    """Count rendered message bubbles without counting the editor itself."""
    try:
        return max(0, int(await page.evaluate(
            """value => [...document.querySelectorAll(
              '.xhs-im-bubble__text,[class*="xhs-im-bubble__text"]')]
              .filter(node => (node.textContent || '').trim() === value).length""",
            text)))
    except Exception:
        return None


async def _wait_visible(
        page: Any, interaction: Any, group: str, *,
        require_enabled: bool = False,
        attempts: int = 8, strict: bool = False) -> tuple[Any | None, str]:
    total_attempts = max(1, int(attempts))
    for attempt in range(total_attempts):
        from .xhs_selectors import find_unique_visible
        finder = find_unique_visible if strict else find_visible
        try:
            found = await finder(page, group, require_enabled=require_enabled)
        except ValueError as exc:
            if str(exc) == 'ambiguous_xhs_control':
                raise ValueError('ambiguous_xhs_control:' + group) from None
            raise
        if found[0] is not None:
            return found
        if attempt + 1 < total_attempts:
            await interaction.pause(0.15, 0.35)
    return None, ""


async def send_xhs_dm_page(
        mgr: Any, page: Any, text: str, *,
        on_submit: Any = None,
        timeout_seconds: int = 15, target_uid: str = "", strict: bool = False,
        native_envelope: Any = None) -> tuple[bool, str]:
    """Send one visible DM once and require explicit post-submit evidence."""
    text = str(text or "").strip()
    if not text:
        return False, "空内容"

    if target_uid:
        from .xhs_dm_target import target_url_matches, verify_active_recipient
        if not target_url_matches(page.url, target_uid, profile=True):
            return False, "target_identity_mismatch"
    interaction = mgr.xhs_interaction
    submitted = {"dispatched": False}
    evidence = {
        "accepted": False,
        "business_rejected": False,
        "responses": [],
    }
    on_response = _dm_response_handler(evidence, submitted)
    listener_installed = False
    route_installed = False
    target_blocked = ''
    request_dispatched = False
    entry_popups = []
    popup_listener_installed = False
    stage = 'locate_editor'

    def popup_listener(popup):
        # Patchright/Playwright attach a wrapper attribute to event callbacks.
        # Built-in bound methods such as list.append cannot hold that attribute.
        entry_popups.append(popup)
    route_pattern = re.compile(r'https://(?:[A-Za-z0-9-]+\.)*xiaohongshu\.com' +
                               '(?:' + '|'.join(re.escape(p) for p in _DM_WRITE_PATHS) + r')/?(?:\?.*)?$')
    async def guard_target(route):
        nonlocal target_blocked, request_dispatched
        if route.request.method != 'POST':
            return await route.continue_()
        if request_dispatched:
            return await route.abort()
        try:
            body = json.loads(route.request.post_data or '{}')
            # Current native short-link writes contain RSA-encrypted protobuf.
            # They cannot be checked as flat JSON. Do not silently accept them
            # or manufacture/replay a request on another channel.
            if isinstance(body, dict) and 'message' in body:
                if not strict or native_envelope is None:
                    target_blocked = 'xhs_encrypted_dm_request_unverified'
                    return await route.abort()
                try:
                    await native_envelope.verify(body)
                    matches = True
                except ValueError as exc:
                    target_blocked = str(exc)
                    return await route.abort()
            else:
                recipient = body.get('receiver_id') or body.get('target_uid') or body.get('to_user_id')
                matches = str(recipient or '') == target_uid and (body.get('text') or body.get('content')) == text
        except (ValueError, AttributeError, TypeError):
            matches = False
        if not matches:
            target_blocked = 'target_identity_mismatch'
            return await route.abort()
        request_dispatched = True
        if strict:
            await route.fallback()
        else:
            await route.continue_()

    try:
        editor, _ = await _wait_visible(
            page, interaction, "dm.editor", attempts=5, strict=strict)
        # Direct /chat/{uid} routes already contain the editor.  Profile routes
        # still use the legacy entry button, preserving new-conversation support.
        if editor is None:
            stage = 'locate_entry'
            entry, _ = await _wait_visible(
                page, interaction, "dm.entry", attempts=8, strict=strict, require_enabled=strict)
            if entry is None:
                diagnostic = await selector_diagnostic(page, "dm.entry")
                return False, f"未找到私信入口(页面可能改版)；{diagnostic}"
            entry_stage = 'register_popup_listener'
            try:
                if strict and target_uid:
                    from .xhs_dm_target import open_profile_chat
                    entry_stage = 'bind_profile_chat'
                    await open_profile_chat(page, entry, interaction, target_uid)
                elif strict:
                    page.on('popup', popup_listener)
                    popup_listener_installed = True
                    entry_stage = 'click_entry'
                    await interaction.click_visible(entry)
                else:
                    entry_stage = 'click_entry'
                    await interaction.click_visible(entry)
                entry_stage = 'wait_entry'
                await interaction.pause(0.25, 0.55)
            except Exception as exc:
                if isinstance(exc, ValueError) and str(exc).startswith(('xhs_', 'target_identity_', 'web_dm_')):
                    return False, str(exc)
                return False, _entry_error(exc, entry_stage)
            if entry_popups:
                # The native profile icon can open /chat in a new tab. It is
                # outside this task tab's identity/request guards; never type
                # into it or guess the selected recipient from its nickname.
                return False, 'xhs_dm_popup_target_unverified'
            editor, _ = await _wait_visible(
                page, interaction, "dm.editor", attempts=40 if strict else 8, strict=strict)
        if editor is None:
            diagnostic = await selector_diagnostic(page, "dm.editor")
            return False, f"未找到私信输入框(页面可能改版)；{diagnostic}"

        if target_uid:
            stage = 'verify_recipient'
            if strict:
                await verify_active_recipient(page, target_uid)
            elif not target_url_matches(page.url, target_uid, profile=True):
                return False, 'target_identity_mismatch_after_entry'

        if strict and not await editor.is_editable():
            return False, 'web_dm_editor_unavailable'
        try:
            stage = 'fill_editor'
            # The native rich editor resets its caret on each locator typing
            # call. Per-character calls reverse short Chinese drafts. Reuse
            # the existing single insert action and its exact-text check.
            await interaction.insert_long(editor, text, page=page)
        except Exception as exc:
            return False, f"私信内容输入失败: {type(exc).__name__}"
        existing_matches = await _exact_text_count(page, text)
        existing_bubbles = await _sent_bubble_count(page, text)
        await interaction.pause(0.7, 1.6)

        stage = 'locate_submit'
        native_enter = strict and bool(target_uid) and await editor.evaluate(
            "el => el.matches('.xhs-im-input-bar-editor[contenteditable=\"true\"]')"
            " && !!el.closest('.xhs-im-chat-window')"
            " && el.getAttribute('data-placeholder') === '发消息...'")
        # The native widget has an Enter instruction as well as an emoji
        # control. Broad legacy 'send' selectors can match that instruction's
        # nested spans. Choose its known keyboard action before those selectors.
        submit = None
        if not native_enter:
            submit, _ = await _wait_visible(
                page, interaction, "dm.submit",
                require_enabled=True, attempts=4, strict=strict)
        try:
            page.on("response", on_response)
            listener_installed = True
        except Exception:
            pass

        if target_uid:
            stage = 'install_write_guard'
            await page.route(route_pattern, guard_target)
            route_installed = True
            if strict:
                await verify_active_recipient(page, target_uid)
        if native_envelope is not None:
            stage = 'install_native_observer'
            await native_envelope.install(page)
        try:
            if submit is not None:
                await interaction.click_visible(
                    _SubmitLocator(submit, submitted, on_submit))
            elif strict:
                # The current native chat widget sends with Enter and has no
                # send button (its only action button may be the emoji picker).
                # Permit this reviewed native control only, never a generic
                # textarea/search box. Disabled native editors keep
                # contenteditable=true but clear their data-placeholder.
                if not native_enter:
                    return False, "web_dm_send_entry_unavailable"
                await _mark_submit(on_submit)
                submitted["dispatched"] = True
                await editor.press("Enter")
            else:
                await _mark_submit(on_submit)
                submitted["dispatched"] = True
                await editor.press("Enter")
        except Exception as exc:
            if submitted["dispatched"]:
                return False, f"write_uncertain:私信已提交但页面连接中断: {type(exc).__name__}"
            return False, f"私信提交前失败: {type(exc).__name__}"

        attempts = max(2, min(60, max(1, int(timeout_seconds)) * 4))
        for _ in range(attempts):
            if target_blocked and not request_dispatched:
                return False, f"{target_blocked}:request_aborted"
            if await _consume_responses(evidence):
                # Acceptance proves dispatch, not storage/delivery to this recipient.
                return False, "write_uncertain:accepted_without_message_confirmation"
            if evidence["business_rejected"]:
                return False, evidence["rejection_reason"]
            try:
                if page.is_closed():
                    break
            except Exception:
                break
            await interaction.pause(0.2, 0.45)

        detail = (
            "平台返回了业务拒绝结果，但提交状态仍需核对"
            if evidence["business_rejected"]
            else "私信已提交一次，但未取得明确成功证据"
        )
        return False, f"write_uncertain:{detail}，请到平台核对"
    except Exception as exc:
        _entry_error(exc, stage)  # source locations only; never editor/session data
        if submitted["dispatched"]:
            return False, f"write_uncertain:私信提交后页面异常: {type(exc).__name__}"
        if isinstance(exc, ValueError) and str(exc).startswith(('xhs_', 'target_identity_', 'web_dm_', 'ambiguous_xhs_')):
            return False, str(exc)
        return False, f"私信页面异常: {type(exc).__name__} (stage={stage})"
    finally:
        if popup_listener_installed:
            try:
                page.remove_listener('popup', popup_listener)
            except Exception:
                pass
            for popup in entry_popups:
                try:
                    await popup.close()
                except Exception:
                    pass
        if route_installed:
            try:
                await page.unroute(route_pattern, guard_target)
            except Exception:
                pass
        if listener_installed:
            try:
                page.remove_listener("response", on_response)
            except Exception:
                pass
