"""Login previews are scoped to an active task and never replay input."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import app.main as main
from app.browser import login_view


def test_external_app_probe_block_is_scoped_and_preserves_profile(tmp_path):
    preferences = tmp_path / "Default" / "Preferences"
    preferences.parent.mkdir()
    original = '{"profile":{"name":"existing"},"policy":{"url_blocklist":["example.test"],"url_allowlist":["https://allowed.test"]}}'
    preferences.write_text(original)
    assert login_view.prepare_profile(tmp_path) is False
    assert preferences.read_text() == original
    token = login_view.begin("profile-test")
    try:
        assert login_view.prepare_profile(tmp_path) is True
        changed = json.loads(preferences.read_text())
        expected = json.loads(original)
        expected["policy"]["url_blocklist"].append("bitbrowser:*")
        assert changed == expected
        assert preferences.with_name("Preferences.before-login-view").read_text() == original
        previous = preferences.stat().st_mtime_ns
        assert login_view.prepare_profile(tmp_path) is False
        assert preferences.stat().st_mtime_ns == previous
    finally:
        login_view.end("profile-test", token)


@pytest.mark.parametrize("content", ['{broken', '[]', '{"policy":null}', '{"policy":{"url_blocklist":"wrong"}}'])
def test_invalid_profile_preferences_are_not_overwritten(tmp_path, content):
    preferences = tmp_path / "Default" / "Preferences"
    preferences.parent.mkdir()
    preferences.write_text(content)
    token = login_view.begin("profile-test")
    try:
        with pytest.raises(ValueError, match="Preferences"):
            login_view.prepare_profile(tmp_path)
        assert preferences.read_text() == content
    finally:
        login_view.end("profile-test", token)


def fake_page():
    return SimpleNamespace(
        url="https://example.test/login", is_closed=lambda: False,
        screenshot=AsyncMock(return_value=b"fixture-png"),
        evaluate=AsyncMock(return_value={"width": 1000, "height": 800}),
        bring_to_front=AsyncMock(),
        mouse=SimpleNamespace(move=AsyncMock(), down=AsyncMock(), up=AsyncMock()),
        frames=[],
        keyboard=SimpleNamespace(insert_text=AsyncMock(), press=AsyncMock()),
    )


def editable_page():
    page = fake_page()
    target = SimpleNamespace(dispose=AsyncMock(),
                             bounding_box=AsyncMock(return_value={"x": 10, "y": 20, "width": 180, "height": 30}),
                             get_attribute=AsyncMock(return_value="手机号"))
    target.as_element = lambda: target
    target.evaluate = AsyncMock(side_effect=lambda script: True if "isConnected" in script else "text")
    page.frames = [SimpleNamespace(evaluate_handle=AsyncMock(return_value=target))]
    return page, target


def client(peer="127.0.0.1"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(
        app=main.app, client=(peer, 1234)), base_url="http://127.0.0.1")


def test_task_contexts_do_not_share_login_pages():
    async def scenario():
        ready = asyncio.Event()
        pages = [fake_page(), fake_page()]
        async def worker(index):
            task = f"isolated-{index}"
            token = login_view.begin(task)
            try:
                await ready.wait()
                login_view.attach(pages[index])
                await asyncio.sleep(0)
                assert login_view.get(task).page is pages[index]
            finally:
                login_view.end(task, token)
        tasks = [asyncio.create_task(worker(index)) for index in range(2)]
        ready.set()
        await asyncio.gather(*tasks)
        assert login_view.get("isolated-0") is None
        assert login_view.get("isolated-1") is None
    asyncio.run(scenario())


def test_preview_click_mapping_and_single_dispatch(monkeypatch):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": "waiting"}})
    async def scenario():
        page = fake_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            async with client() as http:
                response = await http.get("/api/login/browser/frame?task_id=view")
                assert response.status_code == 200
                assert response.content == b"fixture-png"
                assert response.headers["cache-control"] == "no-store"
                assert response.headers["content-type"] == "image/png"
                body = {"task_id": "view", "frame_id": response.headers["x-login-frame"],
                        "x": 0.25, "y": 0.5}
                result = await http.post("/api/login/browser/click", json=body)
                assert result.status_code == 200
                page.bring_to_front.assert_awaited_once()
                page.mouse.move.assert_awaited_once_with(250, 400)
                page.mouse.down.assert_awaited_once_with(button="left")
                page.mouse.up.assert_awaited_once_with(button="left")
                replay = await http.post("/api/login/browser/click", json=body)
                assert replay.status_code == 409
                page.mouse.down.assert_awaited_once()
                assert (await http.post("/api/login/browser/click", json={**body, "x": 2})).status_code == 422
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())


def test_displayed_frame_survives_concurrent_preview_refreshes(monkeypatch):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": "waiting"}})
    async def scenario():
        page = fake_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            async with client() as http:
                displayed = await http.get("/api/login/browser/frame?task_id=view")
                # Slow clients or a second viewer may keep displaying an older
                # image while other captures complete on the server.
                for _ in range(5):
                    await http.get("/api/login/browser/frame?task_id=view")
                body = {"task_id": "view", "frame_id": displayed.headers["x-login-frame"],
                        "x": 0.25, "y": 0.5}
                assert (await http.post("/api/login/browser/click", json=body)).status_code == 200
                assert (await http.post("/api/login/browser/click", json=body)).status_code == 409
                page.mouse.down.assert_awaited_once()
                # History stays bounded even if the client never clicks.
                for _ in range(35):
                    await http.get("/api/login/browser/frame?task_id=view")
                assert len(login_view.get("view").frames) <= 32
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["persisted", "confirmed", "expired", "error"])
def test_finished_login_cannot_be_viewed_or_controlled(monkeypatch, status):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": status}})
    async def scenario():
        page = fake_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            async with client() as http:
                assert (await http.get("/api/login/browser/frame?task_id=view")).status_code == 404
                assert (await http.post("/api/login/browser/click", json={
                    "task_id": "view", "frame_id": "old", "x": 0.5, "y": 0.5,
                })).status_code == 404
                page.screenshot.assert_not_awaited()
                page.mouse.down.assert_not_awaited()
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())


def test_navigation_expiry_and_uncertain_click_are_not_replayed(monkeypatch):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": "waiting"}})
    async def scenario():
        page = fake_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            async with client() as http:
                response = await http.get("/api/login/browser/frame?task_id=view")
                body = {"task_id": "view", "frame_id": response.headers["x-login-frame"],
                        "x": 0.5, "y": 0.5}
                page.url = "https://example.test/different"
                assert (await http.post("/api/login/browser/click", json=body)).status_code == 409
                page.mouse.down.assert_not_awaited()
                page.url = "https://example.test/login"
                view = login_view.get("view")
                width, height, url, moment = view.frames[body["frame_id"]]
                view.frames[body["frame_id"]] = (width, height, url, moment - 40)
                assert (await http.post("/api/login/browser/click", json=body)).status_code == 409
                page.mouse.down.assert_not_awaited()
                response = await http.get("/api/login/browser/frame?task_id=view")
                body["frame_id"] = response.headers["x-login-frame"]
                page.mouse.up.side_effect = RuntimeError("private browser detail")
                result = await http.post("/api/login/browser/click", json=body)
                assert result.status_code == 409 and "private" not in result.text
                assert (await http.post("/api/login/browser/click", json=body)).status_code == 409
                page.mouse.down.assert_awaited_once()
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())


def test_cross_origin_and_remote_preview_requests_are_blocked(monkeypatch):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": "waiting"}})
    async def scenario():
        page = fake_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            async with client("192.0.2.9") as http:
                assert (await http.get("/api/login/browser/frame?task_id=view")).status_code == 403
            async with client() as http:
                assert (await http.get("/api/login/browser/frame?task_id=view", headers={
                    "Origin": "https://foreign.example"})).status_code == 403
                assert (await http.post("/api/login/browser/click", json={
                    "task_id": "view", "frame_id": "old", "x": 0.5, "y": 0.5,
                }, headers={"Origin": "https://foreign.example"})).status_code == 403
                assert (await http.get("/api/login/browser/frame?task_id=another-task")).status_code == 404
            page.screenshot.assert_not_awaited()
            page.mouse.down.assert_not_awaited()
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())


def test_keyboard_tokens_rotate_and_inputs_are_not_replayed(monkeypatch):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": "waiting"}})
    async def scenario():
        page, target = editable_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            async with client() as http:
                frame = await http.get("/api/login/browser/frame?task_id=view")
                clicked = await http.post("/api/login/browser/click", json={
                    "task_id": "view", "frame_id": frame.headers["x-login-frame"], "x": .5, "y": .5})
                first = clicked.json()["input_token"]
                body = {"task_id": "view", "input_token": first, "text": "fixture-password"}
                entered = await http.post("/api/login/browser/input", json=body)
                assert entered.status_code == 200 and "fixture-password" not in entered.text
                second = entered.json()["input_token"]
                assert second and second != first
                assert (await http.post("/api/login/browser/input", json=body)).status_code == 409
                page.keyboard.insert_text.assert_awaited_once_with("fixture-password")
                pressed = await http.post("/api/login/browser/input", json={
                    "task_id": "view", "input_token": second, "key": "Backspace"})
                assert pressed.status_code == 200
                page.keyboard.press.assert_awaited_once_with("Backspace")
                target.evaluate.side_effect = None
                target.evaluate.return_value = False  # Focus changed independently.
                assert (await http.post("/api/login/browser/input", json={
                    "task_id": "view", "input_token": pressed.json()["input_token"], "text": "123456"
                })).status_code == 409
                page.keyboard.insert_text.assert_awaited_once()
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())


def test_keyboard_failure_expiry_and_finished_tasks_do_not_leak_or_send(monkeypatch):
    monkeypatch.setattr(main, "login_tasks", {"view": {"status": "waiting"}})
    async def scenario():
        page, _ = editable_page()
        token = login_view.begin("view")
        try:
            login_view.attach(page)
            view = login_view.get("view")
            binding = await login_view.bind_input(view)
            body = {"task_id": "view", "input_token": binding["input_token"], "text": "private-fixture"}
            async with client() as http:
                view.input_created -= 121
                assert (await http.post("/api/login/browser/input", json=body)).status_code == 409
                page.keyboard.insert_text.assert_not_awaited()
                binding = await login_view.bind_input(view)
                body["input_token"] = binding["input_token"]
                page.keyboard.insert_text.side_effect = RuntimeError("private-fixture")
                failed = await http.post("/api/login/browser/input", json=body)
                assert failed.status_code == 409 and "private-fixture" not in failed.text
                assert (await http.post("/api/login/browser/input", json=body)).status_code == 409
                page.keyboard.insert_text.assert_awaited_once()
                main.login_tasks["view"]["status"] = "confirmed"
                assert (await http.post("/api/login/browser/input", json=body)).status_code == 404
                assert (await http.post("/api/login/browser/input", json={
                    **body, "text": "", "key": "Control+L"})).status_code == 400
        finally:
            login_view.end("view", token)
    asyncio.run(scenario())
