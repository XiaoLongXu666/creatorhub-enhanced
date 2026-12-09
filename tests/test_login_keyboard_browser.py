"""Exercise the real preview UI against a cross-origin form, without real login."""
import asyncio
import os
import socket
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response

import app.main as main
from app.browser import login_view


@pytest.mark.local_cdp
@pytest.mark.skipif(os.environ.get("CREATORHUB_RUN_LOCAL_CDP") != "1", reason="Opt-in isolated browser test")
def test_remote_login_keyboard_in_cross_origin_frame(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    binaries = list((root / ".venv/browsers").glob("chromium-*/chrome-linux64/chrome"))
    if not binaries:
        pytest.skip("Local Chromium is needed for the isolated browser integration test")
    from patchright.async_api import async_playwright, expect

    monkeypatch.setattr(main, "login_tasks", {"keyboard-test": {"status": "waiting"}})

    async def scenario():
        app = FastAPI()
        for route in main.app.routes:
            if getattr(route, "path", "").startswith("/api/login/browser/"):
                app.router.routes.append(route)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"

        @app.get("/target")
        async def target_html():
            return HTMLResponse(f'<iframe src="http://localhost:{port}/fields" style="width:800px;height:600px"></iframe>')

        @app.get("/fields")
        async def fields_html():
            return HTMLResponse('''<style>input,textarea {display:block;margin:25px;width:300px;height:40px}</style>
              <input id="phone" type="tel" maxlength="11" placeholder="手机号">
              <input id="otp" type="text" maxlength="6" placeholder="验证码">
              <input id="password" type="password" placeholder="密码">
              <textarea id="note"></textarea>''')

        @app.get("/view.js")
        async def javascript():
            return Response((root / "app/web/login-view.js").read_text(), media_type="application/javascript")

        @app.get("/control")
        async def control_html():
            return HTMLResponse('''<style>[hidden] {display:none !important}</style><div id="login-view" hidden>
              <div id="login-view-status"></div>
              <div id="login-view-screen" style="position:relative;display:inline-block">
                <img id="login-view-image" hidden style="display:block;width:640px;border:1px solid black">
                <div id="login-view-focus" hidden style="position:absolute;pointer-events:none;outline:2px solid blue"></div>
              </div>
              <input id="login-view-keyboard" type="password" autocomplete="off">
              <button data-login-key="Tab">下一项</button></div>
              <script src="/view.js"></script><script>LoginView.start("keyboard-test")</script>''')

        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, lifespan="off"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        token = login_view.begin("keyboard-test")
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(.02)
            async with async_playwright() as pw:
                remote = await pw.chromium.launch(executable_path=str(binaries[0]), headless=True,
                                                   args=["--no-sandbox", "--no-proxy-server"])
                local = await pw.chromium.launch(executable_path=str(binaries[0]), headless=True,
                                                  args=["--no-sandbox", "--no-proxy-server"])
                try:
                    target = await remote.new_page(viewport={"width": 1000, "height": 800})
                    await target.goto(base + "/target")
                    frame = target.frames[1]
                    login_view.attach(target)
                    control = await local.new_page()
                    await control.goto(base + "/control")
                    await control.locator("#login-view-image").wait_for(state="visible")
                    browser_errors = []
                    control.on("pageerror", lambda error: browser_errors.append(str(error)))

                    async def value(selector, expected):
                        for _ in range(150):
                            if await frame.locator(selector).input_value() == expected:
                                return
                            await asyncio.sleep(.04)
                        pytest.fail(f"Remote {selector} did not receive the expected fixture input")

                    # Click the scaled screenshot, not the target page itself.
                    box = await frame.locator("#phone").bounding_box()
                    image = await control.locator("#login-view-image").bounding_box()
                    async with control.expect_response(lambda r: r.url.endswith("/api/login/browser/click")) as click_response:
                        await control.mouse.dblclick(image["x"] + 1 + (box["x"] + 30) * 640 / 1000,
                                                     image["y"] + 1 + (box["y"] + 20) * 640 / 1000)
                    assert (await (await click_response.value).json())["input_token"]
                    assert await control.locator("#login-view-keyboard").evaluate("el => el === document.activeElement"), \
                        "Repeated clicks during a refresh must keep the local keyboard focused"
                    await control.keyboard.type("13800138000", delay=0)
                    await value("#phone", "13800138000")
                    await control.locator("#login-view-focus").wait_for(state="visible")
                    await expect(control.locator("#login-view-status")).to_contain_text("手机号")
                    await control.keyboard.press("Backspace")
                    await value("#phone", "1380013800")
                    await control.keyboard.type("0")
                    await value("#phone", "13800138000")
                    await control.keyboard.press("Control+A")
                    await control.keyboard.type("13900139000", delay=0)
                    await value("#phone", "13900139000")

                    # Tab and subsequent text must remain ordered while requests
                    # are still in flight; pasted OTP is inserted exactly once.
                    await control.keyboard.press("Tab")
                    await control.locator("#login-view-keyboard").evaluate('''el => {
                      const data = new DataTransfer(); data.setData('text/plain', '123456');
                      el.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, bubbles:true, cancelable:true}));
                    }''')
                    await value("#otp", "123456")
                    await control.keyboard.press("Tab")
                    await control.keyboard.type("Fixture!Pass9", delay=0)
                    await value("#password", "Fixture!Pass9")

                    await control.keyboard.press("Tab")
                    await value("#note", "")
                    await control.locator("#login-view-keyboard").evaluate('''el => {
                      el.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true}));
                      el.value = '中文输入';
                      el.dispatchEvent(new InputEvent('input', {isComposing:true, bubbles:true}));
                      el.dispatchEvent(new CompositionEvent('compositionend', {data:'中文输入', bubbles:true}));
                      el.dispatchEvent(new InputEvent('input', {bubbles:true}));
                    }''')
                    await value("#note", "中文输入")
                    assert await control.locator("#login-view-keyboard").input_value() == ""
                    assert not browser_errors
                finally:
                    await local.close()
                    await remote.close()
        finally:
            login_view.end("keyboard-test", token)
            server.should_exit = True
            await serving
            sock.close()

    asyncio.run(scenario())
