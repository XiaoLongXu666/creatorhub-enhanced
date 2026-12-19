import base64
import ctypes
import json
import os
from pathlib import Path
import re
import sys
import time


class MallError(PermissionError):
    def __init__(self, message, code="mall_denied", status=403):
        super().__init__(message)
        self.code, self.status = code, status


class NetworkUnavailable(MallError):
    pass


def verify_ticket(ticket, keys, account_id, software_id, device_id, highest=(0, 0)):
    import jwt

    try:
        header = jwt.get_unverified_header(ticket)
        if (
            header.get("alg") != "EdDSA"
            or header.get("typ") != "JWT"
            or header.get("kid") not in keys
        ):
            raise ValueError()
        c = jwt.decode(
            ticket,
            keys[header["kid"]],
            algorithms=["EdDSA"],
            issuer="software-mall",
            audience="software-client",
            leeway=0,
            options={
                "strict_aud": True,
                "require": [
                    "iss",
                    "aud",
                    "sub",
                    "software_id",
                    "device_id",
                    "features",
                    "device_limit",
                    "entitlement_version",
                    "binding_version",
                    "iat",
                    "exp",
                    "jti",
                ],
            },
        )
        if (c["sub"], c["software_id"], c["device_id"]) != (
            account_id,
            software_id,
            device_id,
        ):
            raise ValueError()
        for key in (
            "device_limit",
            "entitlement_version",
            "binding_version",
            "iat",
            "exp",
        ):
            if type(c[key]) is not int:
                raise ValueError()
        if (
            c["device_limit"] <= 0
            or not 0 < c["exp"] - c["iat"] <= 86400
            or c["iat"] > int(time.time())
            or c["entitlement_version"] < highest[0]
            or c["binding_version"] < highest[1]
            or not isinstance(c["jti"], str)
            or not c["jti"]
        ):
            raise ValueError()
        if type(c["features"]) is not dict or len(c["features"]) > 64:
            raise ValueError()
        for k, v in c["features"].items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", k) or type(v) not in (
                bool,
                int,
                str,
            ):
                raise ValueError()
        return c
    except Exception as exc:
        raise MallError(
            "授权票据无效、已过期或与当前账号/设备不符", "license_invalid"
        ) from None


class SecureStore:
    """DPAPI on Windows; native Secret Service/KWallet on Linux, never plaintext fallback.

    The owner holds a process lock for its whole session. Browser windows all use
    that process; a second server cannot race refresh-token rotation.
    """

    def __init__(self, software_code):
        from filelock import FileLock, Timeout

        base = (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/state"))
            / "ChaoshuCreatorHub"
            / "mall"
        )
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = base / (software_code + ".dpapi")
        self.lock = FileLock(str(base / (software_code + ".lock")))
        try:
            self.lock.acquire(timeout=0)
        except Timeout:
            raise MallError(
                "另一进程正在使用商城会话，请关闭重复实例", "session_in_use"
            ) from None
        self.code = software_code
        if sys.platform != "win32":
            try:
                import keyring

                backend = keyring.get_keyring()
                if not type(backend).__module__.startswith(
                    ("keyring.backends.SecretService", "keyring.backends.kwallet")
                ):
                    raise ValueError()
                self.keyring = keyring
            except Exception:
                self.close()
                raise MallError(
                    "系统安全凭据库不可用，不能持久化商城登录",
                    "credential_store_unavailable",
                ) from None

    @staticmethod
    def _dpapi(data, decrypt=False):
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
            ]

        buffer = ctypes.create_string_buffer(data)
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        output = Blob()
        lib = ctypes.WinDLL("crypt32", use_last_error=True)
        fun = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
        fun.argtypes = [
            ctypes.POINTER(Blob),
            ctypes.c_void_p,
            ctypes.POINTER(Blob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(Blob),
        ]
        fun.restype = wintypes.BOOL
        if not fun(
            ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)
        ):
            raise MallError("Windows 凭据加密操作失败", "credential_store_unavailable")
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            kernel = ctypes.WinDLL("kernel32")
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))

    def read(self):
        try:
            if sys.platform == "win32":
                raw = (
                    self._dpapi(self.path.read_bytes(), True).decode()
                    if self.path.exists()
                    else ""
                )
            else:
                self._native_ready()
                raw = self.keyring.get_password("chaoshu-creatorhub-mall", self.code)
            return json.loads(raw) if raw else {}
        except MallError:
            raise
        except Exception:
            raise MallError(
                "无法读取安全凭据，请检查系统凭据库", "credential_store_unavailable"
            ) from None

    def write(self, data):
        try:
            raw = json.dumps(data, ensure_ascii=False)
            if sys.platform == "win32":
                tmp = self.path.with_suffix(".tmp")
                tmp.write_bytes(self._dpapi(raw.encode()))
                tmp.replace(self.path)
            else:
                self._native_ready()
                self.keyring.set_password("chaoshu-creatorhub-mall", self.code, raw)
        except MallError:
            raise
        except Exception:
            raise MallError(
                "无法保存安全凭据，本次登录不能继续", "credential_store_unavailable"
            ) from None

    def _native_ready(self):
        """Do not block background startup on an interactive unlock dialog."""
        backend = self.keyring.get_keyring()
        if type(backend).__module__.startswith("keyring.backends.SecretService"):
            from contextlib import closing
            import secretstorage

            with closing(secretstorage.dbus_init()) as bus:
                path = getattr(backend, "preferred_collection", None)
                collection = (secretstorage.Collection(bus, path) if path
                              else secretstorage.Collection(bus))
                if collection.is_locked():
                    raise MallError(
                        "系统密钥环已锁定，请先在“密码与密钥”中解锁，再重试商城登录",
                        "credential_store_locked",
                    )

    def close(self):
        self.lock.release()
