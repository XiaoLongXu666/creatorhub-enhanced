import base64
import platform
import secrets
import threading
import time
from urllib.parse import urlencode

from .client import MallApiClient, LoginCoordinator
from .config import MallConfig, STORE_BASE
from .security import MallError, NetworkUnavailable, SecureStore, verify_ticket


class LicenseManager:
    def __init__(self, config=None, store_factory=SecureStore, transport=None):
        self.config = config or MallConfig.load()
        self.store_factory = store_factory
        self.store = None
        self.data = {}
        self.account = {}
        self.ticket = ""
        self.device = {}
        self.error = ""
        self.login = None
        self.generation = 0
        self.lock = threading.RLock()
        self.anchor = None
        self.api = MallApiClient(self._save_refresh, transport)
        self.entitlement = {}
        self.stop_event = threading.Event()
        self.thread = None

    def ready(self):
        missing = self.config.missing()
        if missing:
            raise MallError(
                "商城接入尚未完成，请联系软件提供方配置登录与授权",
                "configuration_required",
                503,
            )

    def _storage(self):
        if self.store is None:
            store = self.store_factory(self.config.software_code)
            try:
                data = store.read()
                if not isinstance(data, dict):
                    raise MallError("安全凭据格式异常", "credential_store_unavailable")
            except Exception:
                store.close()
                raise
            self.store = store
            self.data = data

    def _save(self):
        self.store.write(self.data)

    def _save_refresh(self, token):
        self.data["refresh_token"] = token
        self._save()

    def _clear_license(self):
        self.ticket = ""
        self.entitlement = {}
        self.data.pop("ticket", None)
        if self.store:
            self._save()

    def _context(self):
        return ":".join(
            (
                self.account.get("id", ""),
                self.config.software_id,
                self.device.get("id", ""),
            )
        )

    def claims(self):
        # Snapshot reads do not wait for a 15s network request on the UI event loop.
        self.ready()
        account, device, ticket = self.account, self.device, self.ticket
        if not account or not ticket or not device:
            raise MallError("请登录商城并激活本机或同步权益", "license_required")
        now = time.time()
        floor = self.data.get("time_floor", 0)
        if self.anchor:
            floor = max(floor, self.anchor[0] + time.monotonic() - self.anchor[1] - 5)
        if now + 5 < floor:
            raise MallError(
                "检测到系统时间回拨，请校正时间后重新同步", "clock_rollback"
            )
        context = ":".join((account["id"], self.config.software_id, device["id"]))
        high = self.data.get("versions", {}).get(context, [0, 0])
        claims = verify_ticket(
            ticket,
            self.config.trusted_keys,
            account["id"],
            self.config.software_id,
            device["id"],
            high,
        )
        if (
            self.account is not account
            or self.device is not device
            or self.ticket != ticket
        ):
            raise MallError("账号或授权已变化，请重新操作", "license_changed")
        return claims

    def require(self, feature="workspace_use", count=None):
        c = self.claims()
        features = c["features"]
        if (
            features.get("workspace_use") is not True
            or features.get(feature) is not True
        ):
            raise MallError("当前套餐未开放此功能，请购买或同步权益", "feature_denied")
        if count is not None:
            limit = features.get("interaction_batch_limit")
            if type(limit) is not int or limit < 0 or count > limit:
                raise MallError("超出当前套餐单批互动条数上限", "quota_exceeded")
        return c

    def status(self):
        with self.lock:
            missing = self.config.missing()
            claims = None
            try:
                claims = self.claims()
            except MallError as e:
                reason = str(e)
            else:
                reason = "授权有效"
            return {
                "configured": not missing,
                "missing": missing,
                "account": {
                    k: self.account.get(k) for k in ("id", "display_name", "username")
                },
                "authorized": claims is not None,
                "features": claims["features"] if claims else {},
                "expires_at": claims["exp"] if claims else None,
                "message": self.error or reason,
                "login_pending": bool(self.login and not self.login.used),
                "activation_supported": platform.system() == "Windows",
                "activation_message": (
                    "" if platform.system() == "Windows"
                    else "当前系统可登录商城；商城设备激活暂仅支持 Windows。"
                ),
                "plan_name": self.entitlement.get("plan_name", ""),
                "purchase_url": (
                    STORE_BASE
                    + "/?"
                    + urlencode({"software": self.config.software_code})
                    if self.config.software_code
                    else None
                ),
                "devices_url": STORE_BASE + "/devices",
                "orders_url": STORE_BASE + "/orders",
                "entitlements_url": STORE_BASE + "/entitlements",
            }

    def _me(self):
        me = self.api.request("GET", "me")
        if (
            me.get("client_kind") != "desktop"
            or me.get("client_software_id") != self.config.software_id
            or not isinstance(me.get("id"), str)
            or not me.get("id")
        ):
            raise MallError("商城桌面会话与当前软件不匹配", "session_scope")
        if self.account and self.account["id"] != me["id"]:
            self._clear_license()
            self.device = self.data.get("devices", {}).get(me["id"], {})
        self.account = {k: me.get(k) for k in ("id", "display_name", "username")}
        self.data["account"] = self.account
        self._save()

    def start_login(self):
        with self.lock:
            self.ready()
            self._storage()
            self.cancel_login()
            if self.account or self.api.refresh:
                raise MallError(
                    "请先退出当前商城账号再切换账号", "account_switch_required"
                )
            self.error = ""
            generation = self.generation
            self.login = LoginCoordinator(
                self.config.client_code, lambda *args: self._exchange(generation, *args)
            )
            return {"url": self.login.url, "expires_in": 180}

    def cancel_login(self):
        with self.lock:
            self.generation += 1
            if self.login:
                self.login.close()
                self.login = None

    def _exchange(self, generation, code, verifier, redirect_uri):
        with self.lock:
            if generation != self.generation:
                raise MallError("登录已取消", "login_canceled")
            try:
                self._clear_license()
                self.api.tokens(
                    self.api.raw(
                        "POST",
                        "auth/exchange",
                        dict(
                            code=code,
                            verifier=verifier,
                            redirect_uri=redirect_uri,
                            client_code=self.config.client_code,
                        ),
                    )
                )
                self._me()
                self.device = {}
                # Recover this account's device only; never bind on login/sync.
                self.device = self.data.get("devices", {}).get(self.account["id"], {})
                self.error = "登录成功，请明确激活本机；已激活设备可同步权益"
            except MallError as e:
                self.error = str(e)
                self._forget_session()
                raise

    def _identity(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization

        if not self.data.get("private_key"):
            key = Ed25519PrivateKey.generate()
            self.data.update(
                installation_id=secrets.token_urlsafe(24),
                private_key=base64.b64encode(
                    key.private_bytes(
                        serialization.Encoding.Raw,
                        serialization.PrivateFormat.Raw,
                        serialization.NoEncryption(),
                    )
                ).decode(),
            )
            self._save()
        return Ed25519PrivateKey.from_private_bytes(
            base64.b64decode(self.data["private_key"])
        )

    def _proof(self):
        challenge = self.api.request(
            "POST",
            f"devices/{self.device['id']}/challenge?"
            + urlencode({"software_id": self.config.software_id}),
            {},
        )
        if not isinstance(challenge.get("nonce"), str) or not isinstance(
            challenge.get("challenge_id"), str
        ):
            raise MallError("设备挑战格式不正确", "challenge_invalid")
        signature = base64.b64encode(
            self._identity().sign(challenge["nonce"].encode("utf-8"))
        ).decode()
        return dict(
            device_id=self.device["id"],
            software_id=self.config.software_id,
            challenge_id=challenge["challenge_id"],
            signature=signature,
        )

    def activate(self):
        with self.lock:
            self.ready()
            self._storage()
            if platform.system() != "Windows":
                raise MallError(
                    "商城当前仅支持 Windows 设备注册；请在 Windows 联调本机激活",
                    "unsupported_platform",
                )
            self._clear_license()
            self._me()
            from cryptography.hazmat.primitives import serialization

            pub = (
                self._identity()
                .public_key()
                .public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
            )
            device = self.api.request(
                "POST",
                "devices",
                dict(
                    installation_id=self.data["installation_id"],
                    display_name="潮枢智能本机",
                    public_key=base64.b64encode(pub).decode(),
                    platform="windows",
                    os_version=platform.version()[:80],
                ),
            )
            if (
                device.get("account_id") != self.account["id"]
                or device.get("installation_id") != self.data["installation_id"]
                or device.get("public_key") != base64.b64encode(pub).decode()
                or device.get("status") != "active"
                or not device.get("id")
            ):
                raise MallError("设备响应与本机身份不符", "device_mismatch")
            self.device = device
            self.data.setdefault("devices", {})[self.account["id"]] = device
            self._save()
            self._clear_license()
            self.api.request(
                "POST",
                "bindings",
                {**self._proof(), "app_version": self.config.app_version},
            )
            return self.sync()

    def sync(self):
        with self.lock:
            self.ready()
            if not self.device:
                raise MallError("请先明确激活本机", "device_required")
            try:
                for attempt in range(2):
                    try:
                        response = self.api.request("POST", "license", self._proof())
                        break
                    except MallError as e:
                        if e.status != 401 or attempt:
                            raise
                ticket = response.get("ticket", "")
                high = self.data.get("versions", {}).get(self._context(), [0, 0])
                c = verify_ticket(
                    ticket,
                    self.config.trusted_keys,
                    self.account["id"],
                    self.config.software_id,
                    self.device["id"],
                    high,
                )
                if c["iat"] + 5 < self.data.get("time_floor", 0):
                    raise MallError("服务器时间早于已知可信时间", "clock_rollback")
                self.data.setdefault("versions", {})[self._context()] = [
                    c["entitlement_version"],
                    c["binding_version"],
                ]
                self.data["time_floor"] = max(c["iat"], self.data.get("time_floor", 0))
                self.data["ticket"] = ticket
                self._save()
                self.ticket = ticket
                self.anchor = (time.time(), time.monotonic())
                self.entitlement = response.get("entitlement", {})
                self.error = ""
                return self.status()
            except NetworkUnavailable as e:
                self.error = str(e) + "；仅在原票据有效期内可离线使用"
                self.claims()  # Cannot manufacture an offline entitlement.
                return self.status()
            except MallError as e:
                self.error = str(e)
                self._clear_license()
                raise
            except Exception:
                self._clear_license()
                raise MallError(
                    "授权响应异常，已停止受限功能", "license_response"
                ) from None

    def _forget_session(self):
        self.api.clear()
        self.account = {}
        self.device = {}
        self.ticket = ""
        self.entitlement = {}
        self.data.pop("account", None)
        self.data.pop("ticket", None)
        self.data["refresh_token"] = ""
        if self.store:
            self._save()

    def logout(self):
        with self.lock:
            self.cancel_login()
            revoked = False
            try:
                if self.api.access or self.api.refresh:
                    self.api.request("POST", "auth/logout", {})
                    revoked = True
            except MallError:
                pass
            finally:
                self._forget_session()
            self.error = "已退出商城账号" + ("" if revoked else "；云端会话未确认撤销")
            return {"cloud_revoked": revoked}

    def start(self):
        if self.config.missing():
            return
        if self.thread and self.thread.is_alive():
            return

        def work():
            restored, delay = False, 45
            while not self.stop_event.is_set():
                try:
                    if not restored:
                        with self.lock:
                            self._storage()
                            self.api.refresh = self.data.get("refresh_token", "")
                            self.account = self.data.get("account", {})
                            self.device = self.data.get("devices", {}).get(
                                self.account.get("id"), {}
                            )
                            self.ticket = self.data.get("ticket", "")
                            restored = True
                            self.error = ""
                            if self.api.refresh:
                                try:
                                    self._me()
                                except NetworkUnavailable:
                                    pass
                                except MallError as e:
                                    self.error = str(e)
                                    self._forget_session()
                    if self.account and self.device:
                        self.sync()
                    delay = 45 if not self.error else min(delay * 2, 300)
                except MallError as e:
                    self.error = str(e)
                    delay = min(delay * 2, 300)
                self.stop_event.wait(delay)

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=20)
        with self.lock:
            self.cancel_login()
            self.api.http.close()
            if self.store:
                self.store.close()


_manager = None
_manager_lock = threading.Lock()


def get_manager():
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = LicenseManager()
        return _manager
