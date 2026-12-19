"""Documented mall protocol. Tokens never leave the native backend."""

import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from .config import API_BASE, STORE_BASE
from .security import MallError, NetworkUnavailable


class MallApiClient:
    def __init__(self, save_refresh, transport=None):
        self.http = httpx.Client(
            base_url=API_BASE + "/",
            timeout=15,
            follow_redirects=False,
            transport=transport,
        )
        self.save_refresh = save_refresh
        self.access = self.refresh = ""
        self.deadline = 0
        self.lock = threading.RLock()

    def raw(self, method, path, body=None, authenticated=False):
        headers = {"Authorization": "Bearer " + self.access} if authenticated else {}
        try:
            r = self.http.request(method, path.lstrip("/"), json=body, headers=headers)
        except (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError):
            raise NetworkUnavailable(
                "无法连接商城，请检查网络", "mall_offline", 503
            ) from None
        except httpx.HTTPError:
            raise MallError(
                "商城请求未完成，请重新同步", "mall_transport", 503
            ) from None
        if r.status_code != 200:
            raise MallError(
                f"商城拒绝请求（HTTP {r.status_code}），请核对登录、绑定及软件配置",
                "mall_http",
                (
                    r.status_code
                    if r.status_code in (401, 403, 404, 409, 422, 429)
                    else 503
                ),
            )
        try:
            result = r.json()
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except ValueError:
            raise MallError("商城返回了无效数据", "mall_response", 503) from None

    def tokens(self, result):
        try:
            if (
                not all(
                    isinstance(result[k], str) and result[k]
                    for k in ("access_token", "refresh_token", "session_expires_at")
                )
                or result.get("token_type", "").lower() != "bearer"
                or type(result["expires_in"]) is not int
                or result["expires_in"] <= 0
            ):
                raise ValueError()
            self.save_refresh(
                result["refresh_token"]
            )  # Persist rotation before using it.
            self.access, self.refresh = result["access_token"], result["refresh_token"]
            self.deadline = time.monotonic() + result["expires_in"]
        except Exception:
            self.access = self.refresh = ""
            raise MallError(
                "无法安全保存登录状态，请重新登录", "session_storage"
            ) from None

    def rotate(self):
        if not self.refresh:
            raise MallError("请登录商城账号", "login_required", 401)
        token = self.refresh
        # A lost response cannot safely be replayed with the one-use old token.
        self.access = self.refresh = ""
        self.save_refresh("")
        self.tokens(self.raw("POST", "auth/refresh", {"refresh_token": token}))

    def request(self, method, path, body=None):
        with self.lock:
            if time.monotonic() >= self.deadline or not self.access:
                self.rotate()
            try:
                return self.raw(method, path, body, True)
            except MallError as e:
                if e.status != 401:
                    raise
                try:
                    self.rotate()
                except NetworkUnavailable:
                    # An explicit denial must not become an offline grant.
                    raise MallError(
                        "会话被拒绝且刷新未完成，请重新登录", "session_rejected", 401
                    ) from None
                # Proof requests must obtain a new challenge in the manager.
                if method != "GET":
                    raise MallError(
                        "会话已刷新，请使用新挑战重试", "fresh_challenge", 401
                    )
                return self.raw(method, path, body, True)

    def clear(self):
        self.access = self.refresh = ""
        self.deadline = 0


class LoginCoordinator:
    def __init__(self, client_code, exchange, timeout=180):
        self.verifier = secrets.token_urlsafe(48)
        self.state = secrets.token_urlsafe(32)
        self.deadline = time.monotonic() + timeout
        self.used = False
        self.lock = threading.Lock()
        self.exchange = exchange
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # code/state are secrets.

            def do_GET(self):
                parts = urlsplit(self.path)
                q = parse_qs(parts.query)
                valid = (
                    self.headers.get_all("Host")
                    == [f"127.0.0.1:{self.server.server_port}"]
                    and parts.path == "/auth/callback"
                    and set(q) == {"code", "state"}
                    and all(len(v) == 1 for v in q.values())
                    and len(q["code"][0]) <= 4096
                )
                if valid:
                    with owner.lock:
                        valid = (
                            not owner.used
                            and time.monotonic() < owner.deadline
                            and hmac.compare_digest(q["state"][0], owner.state)
                        )
                        if valid:
                            owner.used = True
                status = 400
                message = "登录回调无效或已过期，请返回软件重新登录。"
                if valid:
                    try:
                        owner.exchange(q["code"][0], owner.verifier, owner.redirect_uri)
                        status = 200
                        message = "商城登录已完成，请返回潮枢智能查看账号并激活本机。"
                    except Exception:
                        message = "登录未完成，请返回软件查看提示并重试。"
                    finally:
                        owner.verifier = owner.state = ""
                        threading.Thread(target=owner.close, daemon=True).start()
                body = message.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

        class CallbackServer(ThreadingHTTPServer):
            daemon_threads = True

        self.server = CallbackServer(("127.0.0.1", 0), Handler)
        self.redirect_uri = f"http://127.0.0.1:{self.server.server_port}/auth/callback"
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        self.url = (
            STORE_BASE
            + "/authorize?"
            + urlencode(
                dict(
                    client_code=client_code,
                    redirect_uri=self.redirect_uri,
                    code_challenge=challenge,
                    state=self.state,
                )
            )
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.timer = threading.Timer(timeout, self.close)
        self.timer.daemon = True
        self.timer.start()

    def close(self):
        with self.lock:
            self.used = True
            self.state = self.verifier = ""
        self.timer.cancel()
        self.server.shutdown()
        self.server.server_close()
