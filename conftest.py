"""Keep the default test suite separate from local accounts and browsers."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest


def pytest_configure(config):
    # main.py loads its configuration during import, before fixtures run.
    # Set the override here so collection never reads the user's config.yaml.
    root = tempfile.TemporaryDirectory(prefix="creatorhub-tests-")
    previous = os.environ.get("CREATORHUB_CONFIG_PATH")
    previous_mall = os.environ.get("CREATORHUB_MALL_CONFIG")
    path = Path(root.name)
    config_file = path / "config.yaml"
    config_file.write_text(
        "server:\n  host: 127.0.0.1\n"
        f"storage:\n  db_path: {json.dumps(str(path / 'test.db'))}\n"
        "engine:\n"
        f"  profiles_dir: {json.dumps(str(path / 'profiles'))}\n"
        f"  media_dir: {json.dumps(str(path / 'media'))}\n",
        encoding="utf-8",
    )
    os.environ["CREATORHUB_CONFIG_PATH"] = str(config_file)
    os.environ["CREATORHUB_MALL_CONFIG"] = str(path / "absent-mall.json")

    def cleanup():
        if previous is None:
            os.environ.pop("CREATORHUB_CONFIG_PATH", None)
        else:
            os.environ["CREATORHUB_CONFIG_PATH"] = previous
        if previous_mall is None:
            os.environ.pop("CREATORHUB_MALL_CONFIG", None)
        else:
            os.environ["CREATORHUB_MALL_CONFIG"] = previous_mall
        root.cleanup()

    config.add_cleanup(cleanup)


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch, request):
    """An unmocked browser boundary is a test failure, not a fallback launch.

    The existing, explicitly opted-in local CDP tests are the sole exception.
    Those tests use temporary profiles and a local HTTP fixture, not accounts.
    """
    if (request.node.get_closest_marker("local_cdp") is not None
            and os.environ.get("CREATORHUB_RUN_LOCAL_CDP") == "1"):
        return

    from patchright.async_api import BrowserType
    from patchright.async_api._context_manager import PlaywrightContextManager
    from patchright.sync_api import BrowserType as SyncBrowserType
    from patchright.sync_api._context_manager import (
        PlaywrightContextManager as SyncPlaywrightContextManager,
    )
    from app.browser.cdp import XhsCdpBackend

    def blocked(*_args, **_kwargs):
        # pytest.fail is intentionally not an Exception: production code's
        # catch-and-fallback paths must not hide a missing mock in a test.
        pytest.fail(
            "Real browser access is blocked in default tests. Mock the browser "
            "boundary, or explicitly run a local_cdp test with "
            "CREATORHUB_RUN_LOCAL_CDP=1.",
            pytrace=True,
        )

    monkeypatch.setattr(XhsCdpBackend, "_spawn_process", blocked)
    monkeypatch.setattr(PlaywrightContextManager, "start", blocked)
    monkeypatch.setattr(PlaywrightContextManager, "__aenter__", blocked)
    monkeypatch.setattr(SyncPlaywrightContextManager, "start", blocked)
    monkeypatch.setattr(SyncPlaywrightContextManager, "__enter__", blocked)
    for browser_type in (BrowserType, SyncBrowserType):
        for method in ("launch", "launch_persistent_context", "connect_over_cdp"):
            monkeypatch.setattr(browser_type, method, blocked)


@pytest.fixture
def signed_mall_license(monkeypatch):
    """Ephemeral, signed license for business regressions that opt in explicitly.

    Never calls the mall, persists credentials or bypasses the production guard.
    Authorization denial tests must use their own unlicensed manager.
    """
    import time
    from uuid import uuid4
    import jwt
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.mall.config import MallConfig
    from app.mall.manager import LicenseManager
    import app.mall.manager as module

    key = Ed25519PrivateKey.generate()
    cfg = MallConfig(str(uuid4()), 'creatorhub', 'creatorhub-desktop', 'test-only', {
        'license-v1': key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()})
    manager = LicenseManager(cfg)
    manager.account = {'id': str(uuid4())}
    manager.device = {'id': str(uuid4())}
    now = int(time.time())
    features = {k: True for k in ('workspace_use', 'collection', 'monitoring',
        'interactions', 'ai_copy', 'publishing', 'downloads', 'automation', 'data_export')}
    features['interaction_batch_limit'] = 1000
    features.update(platform_douyin=True, platform_xhs=True, platform_kuaishou=True,
                    platform_shipinhao=True, platform_tiktok=True, account_unlimited=True)
    manager.ticket = jwt.encode(dict(iss='software-mall', aud='software-client',
        sub=manager.account['id'], software_id=cfg.software_id, device_id=manager.device['id'],
        features=features, device_limit=1, entitlement_version=1, binding_version=1,
        iat=now-1, exp=now+3600, jti=str(uuid4())), key, algorithm='EdDSA', headers={'kid':'license-v1'})
    monkeypatch.setattr(module, '_manager', manager)
    yield manager
    manager.close()
