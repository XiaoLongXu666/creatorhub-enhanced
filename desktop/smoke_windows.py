"""Exercise the packaged executable without touching user accounts or data."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
import uuid


def main():
    executable = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="creatorhub-smoke-") as temp:
        home = Path(temp)
        env = {**os.environ, "CREATORHUB_DESKTOP_HOME": temp, "LOCALAPPDATA": temp, "PYTHONUTF8": "1"}
        (home / "logs").mkdir()
        env["CHROME_LOG_FILE"] = str(home / "logs" / "chromium.log")
        # The harness can use Python; the installed child must not depend on it,
        # developer Node, user browser caches or build-runner PATH entries.
        windir = os.environ.get("SystemRoot", r"C:\Windows")
        env["PATH"] = os.pathsep.join((str(Path(windir) / "System32"), windir))
        env.pop("PLAYWRIGHT_BROWSERS_PATH", None)
        env.pop("CREATORHUB_MALL_CONFIG", None)
        try:
            subprocess.run([str(executable), "--smoke-test"], env=env, check=True, timeout=120)
            subprocess.run([str(executable), "--shell-smoke-test"], env=env, check=True, timeout=120)
        except Exception:
            for log in (home / "logs").glob("*.log"):
                print(log.read_text(encoding="utf-8", errors="replace")[-12000:])
            raise
        # Force a port conflict without stopping another service.
        occupied = socket.socket()
        try:
            occupied.bind(("127.0.0.1", 8000))
            occupied.listen()
        except OSError:
            occupied.close()
            occupied = None
        session = uuid.uuid4().hex
        child = subprocess.Popen([str(executable), "--serve", "--session", session], env=env)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            deadline = time.monotonic() + 120
            ready = False
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise RuntimeError(f"Service exited early: {child.returncode}")
                path = home / "runtime" / f"{session}.json"
                if path.exists():
                    port = json.loads(path.read_text(encoding="utf-8"))["port"]
                    assert port != 8000, "Port collision fallback did not occur"
                    url = f"http://127.0.0.1:{port}"
                    try:
                        with opener.open(url + "/_desktop/ready", timeout=1) as response:
                            ready = json.load(response) == {"session": session}
                    except OSError:
                        pass
                    if ready:
                        break
                time.sleep(.25)
            assert ready, "Service did not become ready"
            duplicate = subprocess.run([str(executable), "--serve", "--session", uuid.uuid4().hex,
                                        "--skip-browser-install"], env=env, timeout=15)
            assert duplicate.returncode != 0, "A duplicate frozen service used the same data directory"
            web = Path(__file__).resolve().parents[1] / "app" / "web"
            assets = ("app.js", "engine-settings.js", "workbench.js", "workbench.css", "mall.js")
            for path in ("/", "/health", "/guide/", "/guide/xhs/", "/guide/douyin/",
                         *(f"/static/{name}" for name in assets)):
                with opener.open(url + path, timeout=5) as response:
                    assert response.status == 200, path
                    if path == "/":
                        assert b'data-guide-base="/guide/"' in response.read()
                    elif path.startswith("/static/"):
                        data = response.read()
                        # Built React assets differ from checked-in sources in the
                        # fresh acceptance runner; validate exact hashes in the build job.
                        if not os.environ.get("CREATORHUB_INSTALLED_ACCEPTANCE"):
                            assert data == (web / path.rsplit("/", 1)[1]).read_bytes(), \
                                f"Frozen workbench asset differs from the current build: {path}"
                        assert data, path
            with opener.open(url + "/api/mall/status", timeout=5) as response:
                mall = json.load(response)
                assert mall["configured"] and not mall["authorized"]
                assert mall["activation_supported"] and not mall["account"]["id"]
            try:
                opener.open(urllib.request.Request(url + "/api/publish", data=b"{}",
                    headers={"Content-Type": "application/json"}), timeout=5)
            except urllib.error.HTTPError as error:
                assert error.code == 403
            else:
                raise AssertionError("Unlicensed mutation was not denied")
            (home / "runtime" / f"{session}.stop").touch()
            assert child.wait(timeout=35) == 0, "Service shutdown failed"
            assert (home / "data" / "creatorhub.db").is_file()
            print("PASS: frozen imports, bundled resources, isolated database, port fallback, HTTP routes and graceful stop")
        except Exception:
            for log in (home / "logs").glob("*.log"):
                print(log.read_text(encoding="utf-8", errors="replace")[-12000:])
            raise
        finally:
            if child.poll() is None:
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True)
                child.wait(timeout=20)
            if occupied:
                occupied.close()


if __name__ == "__main__":
    main()
