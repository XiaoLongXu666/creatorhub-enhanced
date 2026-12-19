"""Isolated protocol tests; all signed fixtures/HTTP stubs are test-only.

No production token, private key, subscription, or database is used.
"""

import asyncio
import base64
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from app.mall.client import LoginCoordinator, MallApiClient
from app.mall.config import MallConfig
from app.mall.manager import LicenseManager
from app.mall.security import MallError, NetworkUnavailable, verify_ticket


class MemoryStore:
    def __init__(self, code):
        self.value = {}

    def read(self):
        return copy.deepcopy(self.value)

    def write(self, value):
        self.value = copy.deepcopy(value)

    def close(self):
        pass


@pytest.fixture
def env():
    key = Ed25519PrivateKey.generate()
    pem = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )
    cfg = MallConfig(
        str(uuid4()),
        "creatorhub",
        "creatorhub-desktop",
        "test-only",
        {"license-v1": pem},
    )
    m = LicenseManager(cfg, MemoryStore)
    m._storage()
    m.account = {"id": str(uuid4()), "display_name": "隔离测试"}
    m.device = {"id": str(uuid4())}
    m._identity()

    def sign(**changes):
        now = int(time.time())
        c = dict(
            iss="software-mall",
            aud="software-client",
            sub=m.account["id"],
            software_id=cfg.software_id,
            device_id=m.device["id"],
            features={
                "workspace_use": True,
                "interactions": True,
                "interaction_batch_limit": 2,
            },
            device_limit=2,
            entitlement_version=2,
            binding_version=3,
            iat=now - 1,
            exp=now + 300,
            jti=str(uuid4()),
        )
        c.update(changes)
        return jwt.encode(c, key, algorithm="EdDSA", headers={"kid": "license-v1"})

    m.ticket = sign()
    return m, sign, key


def test_valid_strict_features_and_batch(env):
    m, sign, _ = env
    m.require("interactions", 2)
    with pytest.raises(MallError):
        m.require("interactions", 3)
    for value in ["true", 1, False, None]:
        m.ticket = sign(
            features=(
                {"workspace_use": True, "interactions": value}
                if value is not None
                else {"workspace_use": True}
            )
        )
        with pytest.raises(MallError):
            m.require("interactions")


@pytest.mark.parametrize(
    "changes",
    [
        {"sub": str(uuid4())},
        {"software_id": str(uuid4())},
        {"device_id": str(uuid4())},
        {"iss": "other"},
        {"aud": "other"},
        {"exp": 1},
        {"iat": int(time.time()) + 100},
        {"device_limit": True},
        {"entitlement_version": "2"},
        {"binding_version": -1},
        {"exp": int(time.time()) + 90000},
        {"features": {"bad-key": True}},
        {"features": {"nested": {}}},
        {"jti": ""},
        {"features": []},
    ],
)
def test_invalid_signed_tickets_rejected(env, changes):
    m, sign, _ = env
    m.ticket = sign(**changes)
    with pytest.raises(MallError):
        m.claims()


def test_tampering_unknown_key_and_replay(env):
    m, sign, key = env
    valid = m.ticket
    parts = valid.split(".")
    parts[1] = (
        base64.urlsafe_b64encode(b'{"features":{"workspace_use":true}}')
        .decode()
        .rstrip("=")
    )
    m.ticket = ".".join(parts)
    with pytest.raises(MallError):
        m.claims()
    m.ticket = valid
    m.data["versions"] = {m._context(): [3, 3]}
    with pytest.raises(MallError):
        m.claims()
    m.data["versions"] = {}
    m.ticket = jwt.encode(
        jwt.decode(valid, options={"verify_signature": False}),
        key,
        algorithm="EdDSA",
        headers={"kid": "new-untrusted"},
    )
    with pytest.raises(MallError):
        m.claims()


def test_clock_rollback(env):
    m, _, _ = env
    m.data["time_floor"] = time.time() + 120
    with pytest.raises(MallError, match="时间"):
        m.claims()


def test_callback_state_host_once_and_cancellation():
    got = []
    login = LoginCoordinator(
        "creatorhub-desktop", lambda *args: got.append(args), timeout=5
    )
    q = parse_qs(urlsplit(login.url).query)
    assert len(q["code_challenge"][0]) == 43
    assert q["redirect_uri"] == [login.redirect_uri]
    client = httpx.Client(trust_env=False)
    base = login.redirect_uri
    try:
        assert (
            client.get(base, params={"code": "c", "state": "wrong"}).status_code == 400
        )
        assert (
            client.get(
                base,
                params={"code": "c", "state": q["state"][0]},
                headers={"Host": "evil.test"},
            ).status_code
            == 400
        )
        assert not got
        assert (
            client.get(base, params={"code": "c", "state": q["state"][0]}).status_code
            == 200
        )
        assert len(got) == 1 and got[0][2] == base
    finally:
        login.close()
        client.close()


def test_callback_timeout():
    login = LoginCoordinator(
        "creatorhub-desktop", lambda *x: pytest.fail("exchange"), timeout=5
    )
    state = login.state
    login.deadline = time.monotonic() - 1
    try:
        assert (
            httpx.get(
                login.redirect_uri,
                params={"code": "c", "state": state},
                trust_env=False,
            ).status_code
            == 400
        )
    finally:
        login.close()


def test_cancelled_exchange_cannot_restore_login(env):
    m, _, _ = env
    m.cancel_login()
    with pytest.raises(MallError, match="取消"):
        m._exchange(0, "code", "verifier", "http://127.0.0.1:1/auth/callback")


def test_rotation_serialized_and_persisted():
    calls = []
    saved = []

    def handle(r):
        calls.append(r.url.path)
        if r.url.path.endswith("refresh"):
            assert json.loads(r.content)["refresh_token"] == "old"
            return httpx.Response(
                200,
                json={
                    "access_token": "new-access",
                    "refresh_token": "new-refresh",
                    "token_type": "bearer",
                    "expires_in": 900,
                    "session_expires_at": "2099-01-01T00:00:00Z",
                },
            )
        assert r.headers["Authorization"] == "Bearer new-access"
        assert saved[-1] == "new-refresh"
        return httpx.Response(200, json={"ok": True})

    a = MallApiClient(saved.append, httpx.MockTransport(handle))
    a.refresh = "old"
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _: a.request("GET", "me"), range(5)))
    assert calls.count("/api/auth/refresh") == 1


def test_lost_refresh_response_not_reused():
    saved = []

    def fail(r):
        raise httpx.ReadTimeout("lost")

    a = MallApiClient(saved.append, httpx.MockTransport(fail))
    a.refresh = "old"
    with pytest.raises(NetworkUnavailable):
        a.rotate()
    assert not a.refresh and saved == [""]


def test_proof_signature_sync_never_rebinds(env):
    m, sign, _ = env
    calls = []
    nonce = "literal nonce +不是base64"
    ticket = sign()

    def request(method, path, body=None):
        calls.append(path)
        if "/challenge?" in path:
            return {"challenge_id": str(uuid4()), "nonce": nonce}
        assert path == "license"
        m._identity().public_key().verify(
            base64.b64decode(body["signature"]), nonce.encode()
        )
        return {"ticket": ticket, "entitlement": {"plan_name": "测试展示"}}

    m.api.request = request
    assert m.sync()["authorized"]
    assert len(calls) == 2 and "bindings" not in calls
    assert m.data["versions"][m._context()] == [2, 3]


def test_explicit_denial_and_invalid_response_clear_cache(env):
    m, sign, _ = env
    for status in (401, 403, 404, 409, 422, 429, 503):
        m.ticket = sign()

        def deny(*args, **kwargs):
            raise MallError("denied", status=status)

        m.api.request = deny
        with pytest.raises(MallError):
            m.sync()
        assert not m.ticket


def test_only_network_timeout_allows_unexpired_offline(env):
    m, sign, _ = env

    def offline(*a, **kw):
        raise NetworkUnavailable("offline")

    m.api.request = offline
    assert m.sync()["authorized"]
    m.ticket = sign(exp=1)
    with pytest.raises(MallError):
        m.sync()


def test_logout_offline_clears_authority_but_keeps_identity(env):
    m, _, _ = env
    m.api.refresh = "token"
    secret = m.data["private_key"]

    def offline(*a, **kw):
        raise NetworkUnavailable("offline")

    m.api.request = offline
    assert m.logout() == {"cloud_revoked": False}
    assert not m.account and not m.ticket and not m.api.refresh
    assert m.data["private_key"] == secret and m.data["refresh_token"] == ""


def test_scope_mismatch_and_nonwindows_activation(env, monkeypatch):
    m, _, _ = env
    m.api.request = lambda *a, **k: {
        "id": str(uuid4()),
        "client_kind": "storefront",
        "client_software_id": m.config.software_id,
    }
    with pytest.raises(MallError):
        m._me()
    monkeypatch.setattr("app.mall.manager.platform.system", lambda: "Linux")
    with pytest.raises(MallError, match="Windows"):
        m.activate()


def test_real_routes_fail_closed_without_touching_business_data(monkeypatch):
    from app.main import app
    import app.mall.manager as module

    monkeypatch.setattr(module, "_manager", LicenseManager(MallConfig()))

    # Do NOT enter lifespan: production DB/browser/task startup is prohibited here.
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
            base_url="http://127.0.0.1",
        ) as c:
            assert (await c.get("/health")).status_code == 200
            for path in [
                "/api/collections",
                "/api/publish",
                "/api/account-actions",
                "/api/interactions/batches",
                "/api/share-download",
            ]:
                assert (await c.post(path, json={})).status_code == 503
            assert (await c.get("/api/publish/published")).status_code == 503
            assert (await c.get("/api/reports/comments.xlsx")).status_code == 503
            assert (await c.post("/api/mall/login")).status_code == 403
            csrf = (await c.get("/api/mall/session")).json()["csrf_token"]
            assert (
                await c.post("/api/mall/login", headers={"X-Mall-Session": csrf})
            ).status_code == 503
            assert (await c.get("/api/mall/status")).json()["configured"] is False
            assert (
                await c.post(
                    "/api/mall/logout",
                    headers={"Origin": "https://evil.test", "X-Mall-Session": csrf},
                )
            ).status_code == 403

    asyncio.run(scenario())


def test_direct_scheduler_and_services_cannot_bypass(monkeypatch):
    import app.mall.manager as module
    from app.engine.monitor import MonitorEngine
    from app.engine.downloader import Downloader
    from app.engine.compose import generate
    from app.interaction_service import create_batch

    monkeypatch.setattr(module, "_manager", LicenseManager(MallConfig()))
    for method in [
        "scan_target",
        "scan_comment_watch",
        "scan_danmaku_watch",
        "run_collection_job",
        "publish_task",
        "run_comment_rule",
        "execute_action_task",
        "execute_comment_task",
    ]:
        with pytest.raises(MallError):
            asyncio.run(getattr(MonitorEngine, method)(object(), 1))
    with pytest.raises(MallError):
        asyncio.run(Downloader.download_aweme(object(), None))
    with pytest.raises(MallError):
        asyncio.run(generate({}, {}))
    with pytest.raises(MallError):
        create_batch({"targets": [{}]}, None)


def test_unknown_api_and_remote_get_protected():
    from app.mall.guard import api_feature

    assert api_feature("GET", "/api/new-future-business") == "workspace_use"
    assert api_feature("GET", "/api/dm/stream") == "interactions"
    assert api_feature("GET", "/api/comments") is None
    assert api_feature("POST", "/api/task-queue/batch-stop") is None


def test_explicit_activation_separate_proofs_and_stable_device(env, monkeypatch):
    m, sign, _ = env
    monkeypatch.setattr("app.mall.manager.platform.system", lambda: "Windows")
    account_id, device_id, ticket = m.account["id"], m.device["id"], sign()
    calls, registrations, challenges = [], [], []

    def request(method, path, body=None):
        calls.append(path)
        if path == "me":
            return dict(
                id=account_id,
                client_kind="desktop",
                client_software_id=m.config.software_id,
            )
        if path == "devices":
            registrations.append(body.copy())
            assert body["platform"] == "windows"
            assert len(base64.b64decode(body["public_key"])) == 32
            return dict(body, id=device_id, account_id=account_id, status="active")
        if "/challenge?" in path:
            challenge = dict(challenge_id=str(uuid4()), nonce=str(uuid4()))
            challenges.append(challenge)
            return challenge
        challenge = challenges[-1]
        assert body["challenge_id"] == challenge["challenge_id"]
        m._identity().public_key().verify(
            base64.b64decode(body["signature"]), challenge["nonce"].encode()
        )
        if path == "bindings":
            return {"status": "active"}
        assert path == "license"
        return {"ticket": ticket, "entitlement": {}}

    m.api.request = request
    assert m.activate()["authorized"]
    assert len(challenges) == 2
    assert m.activate()["authorized"]
    assert registrations[0] == registrations[1]
    assert len({c["challenge_id"] for c in challenges}) == 4
    assert calls.count("bindings") == 2


def test_device_conflict_keeps_identity_and_clears_grant(env, monkeypatch):
    m, _, _ = env
    monkeypatch.setattr("app.mall.manager.platform.system", lambda: "Windows")
    secret, install = m.data["private_key"], m.data["installation_id"]

    def request(method, path, body=None):
        if path == "me":
            return dict(
                id=m.account["id"],
                client_kind="desktop",
                client_software_id=m.config.software_id,
            )
        raise MallError("device conflict", status=409)

    m.api.request = request
    with pytest.raises(MallError):
        m.activate()
    assert not m.ticket
    assert (m.data["private_key"], m.data["installation_id"]) == (secret, install)


def test_401_then_failed_refresh_never_grants_offline(env):
    m, _, _ = env

    def handle(request):
        if request.url.path.endswith("/auth/refresh"):
            raise httpx.ConnectError("offline")
        return httpx.Response(401)

    m.api = MallApiClient(m._save_refresh, httpx.MockTransport(handle))
    m.api.access = "test-access"
    m.api.refresh = "test-refresh"
    m.api.deadline = time.monotonic() + 600
    with pytest.raises(MallError):
        m.sync()
    assert not m.ticket


def test_license_retry_gets_a_new_challenge(env):
    m, sign, _ = env
    proofs = []

    def request(method, path, body=None):
        if "/challenge?" in path:
            return dict(challenge_id=str(uuid4()), nonce="nonce")
        proofs.append(body.copy())
        if len(proofs) == 1:
            raise MallError("fresh challenge", status=401)
        return {"ticket": sign()}

    m.api.request = request
    assert m.sync()["authorized"]
    assert len(proofs) == 2 and proofs[0]["challenge_id"] != proofs[1]["challenge_id"]


def test_malformed_response_and_storage_failure_deny(env):
    m, sign, _ = env

    def request(method, path, body=None):
        if "/challenge?" in path:
            return dict(challenge_id=str(uuid4()), nonce="nonce")
        return []

    m.api.request = request
    with pytest.raises(MallError):
        m.sync()
    assert not m.ticket
    m.ticket = sign()

    def valid_request(method, path, body=None):
        if "/challenge?" in path:
            return dict(challenge_id=str(uuid4()), nonce="nonce")
        return {"ticket": sign()}

    m.api.request = valid_request

    def failed_write(data):
        raise MallError("safe storage unavailable")

    m.store.write = failed_write
    with pytest.raises(MallError):
        m.sync()
    assert not m.ticket
    with pytest.raises(MallError):
        m.logout()
    assert not m.ticket and not m.account and not m.api.refresh
    assert (
        not m.data.get("ticket")
        and not m.data.get("account")
        and not m.data.get("refresh_token")
    )


def test_storage_read_failure_releases_lock_and_retries(env):
    m, _, _ = env
    closed = []

    class BrokenStore(MemoryStore):
        def read(self):
            raise MallError("cannot read")

        def close(self):
            closed.append(True)

    m.store = None
    m.store_factory = BrokenStore
    for _ in range(2):
        with pytest.raises(MallError):
            m._storage()
        assert m.store is None
    assert len(closed) == 2


def test_config_requires_confirmed_values_and_pinned_key(tmp_path, monkeypatch, env):
    m, _, _ = env
    path = tmp_path / "mall-client.json"
    monkeypatch.setenv("CREATORHUB_MALL_CONFIG", str(path))
    assert MallConfig.load().missing()
    path.write_text("{invalid")
    assert MallConfig.load().missing()
    from dataclasses import asdict

    config = asdict(m.config)
    config["trusted_keys"] = {}
    path.write_text(json.dumps(config))
    assert "trusted_keys" in MallConfig.load().missing()
    path.write_text(json.dumps(asdict(m.config)))
    assert not MallConfig.load().missing()


def test_api_unlock_and_relock_from_verified_features(env, monkeypatch):
    from fastapi import FastAPI
    from app.mall.guard import MallAccessMiddleware
    import app.mall.manager as module

    m, sign, _ = env
    monkeypatch.setattr(module, "_manager", m)
    app = FastAPI()
    app.add_middleware(MallAccessMiddleware)
    dispatched = []

    @app.post("/api/collections")
    def collect():
        dispatched.append(True)
        return {"accepted": True}

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/api/collections")).status_code == 403
            m.ticket = sign(features={"workspace_use": True, "collection": True})
            assert (await client.post("/api/collections")).status_code == 200
            m.ticket = sign(features={"workspace_use": True, "collection": False})
            assert (await client.post("/api/collections")).status_code == 403
            m.ticket = sign(exp=1, features={"workspace_use": True, "collection": True})
            assert (await client.post("/api/collections")).status_code == 403

    asyncio.run(scenario())
    assert len(dispatched) == 1


def test_automation_and_final_submit_deny_before_mutation(env, monkeypatch):
    import app.mall.manager as module
    from app.engine.dm_automation import XhsDmAutomation
    from app.engine.im_receiver import ImReceiverManager
    from app.engine.monitor import MonitorEngine
    from app.models import PublishTask

    m, sign, _ = env
    monkeypatch.setattr(module, "_manager", m)
    assert (
        XhsDmAutomation._evaluate_message(object(), 1, "conv", "msg")
        == "license_required"
    )
    m.ticket = sign(exp=1)
    with pytest.raises(MallError):
        MonitorEngine._mark_write_submit(PublishTask, 1)
    ImReceiverManager._handle(object(), 1, {"text": "must not persist"})


def test_account_switch_clears_previous_ticket_and_device(env):
    m, _, _ = env
    new_id = str(uuid4())
    m.api.request = lambda *a, **k: dict(
        id=new_id, client_kind="desktop", client_software_id=m.config.software_id
    )
    m._me()
    assert m.account["id"] == new_id and not m.ticket and not m.device


def test_startup_session_rejection_allows_new_login(env):
    m, _, _ = env
    m.data.update(
        account=m.account,
        refresh_token="test-refresh",
        ticket=m.ticket,
        devices={m.account["id"]: m.device},
    )

    def deny(*args, **kwargs):
        m.stop_event.set()
        raise MallError("revoked", status=403)

    m.api.request = deny
    m.start()
    m.thread.join(timeout=2)
    assert not m.thread.is_alive()
    assert not m.account and not m.device and not m.ticket and not m.api.refresh
    assert not m.data.get("account") and not m.data.get("refresh_token")


def test_history_and_cancellation_remain_available_without_future_api_bypass():
    from app.mall.guard import api_feature

    for method, path in [
        ("GET", "/api/contents/1/media"),
        ("HEAD", "/api/contents/1/local-media"),
        ("GET", "/api/share-download/history/1/media/0"),
        ("GET", "/api/collections/1/contents/2/local-media/0"),
        ("POST", "/api/collections/1/cancel"),
        ("POST", "/api/follow-sync-jobs/abc/cancel"),
    ]:
        assert api_feature(method, path) is None
    assert api_feature("POST", "/api/future-business/cancel") == "workspace_use"
    assert api_feature("POST", "/api/accounts/1/follows/sync-jobs") == "collection"
    assert api_feature("POST", "/api/account-works/1/comments/sync") == "monitoring"


def test_locked_native_store_fails_without_opening_unlock_prompt(monkeypatch):
    from types import SimpleNamespace
    import sys
    from app.mall.security import SecureStore

    backend = type("Keyring", (), {"__module__": "keyring.backends.SecretService"})()
    calls = []
    monkeypatch.setitem(sys.modules, "secretstorage", SimpleNamespace(
        dbus_init=lambda: SimpleNamespace(close=lambda: None),
        Collection=lambda *args: SimpleNamespace(is_locked=lambda: True,
                                                unlock=lambda: calls.append("unlock"))))
    store = object.__new__(SecureStore)
    store.code = "creatorhub-test"
    store.keyring = SimpleNamespace(get_keyring=lambda: backend,
                                    get_password=lambda *args: calls.append("read"),
                                    set_password=lambda *args: calls.append("write"))
    monkeypatch.setattr(sys, "platform", "linux")
    for operation in (store.read, lambda: store.write({"refresh_token": "test-only"})):
        with pytest.raises(MallError) as error:
            operation()
        assert error.value.code == "credential_store_locked"
    assert calls == []


def test_worker_recovers_after_credential_store_becomes_available(env):
    m, _, _ = env
    m.store = None
    attempts = []

    class Store(MemoryStore):
        def read(self):
            attempts.append(1)
            if len(attempts) == 1:
                raise MallError("locked", "credential_store_locked")
            return {}

    class Steps:
        def __init__(self): self.stopped = False
        def is_set(self): return self.stopped
        def wait(self, delay):
            assert delay <= 300
            self.stopped = len(attempts) >= 2
        def set(self): self.stopped = True

    m.store_factory = Store
    m.stop_event = Steps()
    m.start()
    m.thread.join(timeout=2)
    assert not m.thread.is_alive() and len(attempts) == 2
    assert not m.error and m.store is not None
    assert not m.account and not m.ticket


def test_linux_status_explains_activation_limit_without_registering(env, monkeypatch):
    import app.mall.manager as module
    m, _, _ = env
    monkeypatch.setattr(module.platform, "system", lambda: "Linux")
    s = m.status()
    assert s["activation_supported"] is False and "Windows" in s["activation_message"]
    with pytest.raises(MallError) as error:
        m.activate()
    assert error.value.code == "unsupported_platform"
