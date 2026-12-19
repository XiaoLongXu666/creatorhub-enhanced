import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from desktop.offline_bundle import prepare_mall_config, installer_manifest, MAX_INSTALLER_BYTES

ROOT = Path(__file__).resolve().parents[1]


def test_public_config_is_versioned_without_developer_state(tmp_path):
    out = tmp_path / "mall-client.json"
    prepare_mall_config(ROOT / "desktop/mall-client.public.json", out, "0.2.5")
    raw = json.loads(out.read_text())
    assert raw["app_version"] == "0.2.5"
    assert raw["client_code"] == "creatorhub-desktop"
    from app.mall.config import MallConfig
    assert not MallConfig(**raw).missing()


@pytest.mark.parametrize("change", [{"refresh_token": "do-not-bundle"}, {"software_id": "00000000-0000-0000-0000-000000000000"}, {"trusted_keys": {}}])
def test_config_rejects_secrets_wrong_product_and_missing_key(tmp_path, change):
    raw = json.loads((ROOT / "desktop/mall-client.public.json").read_text())
    raw.update(change)
    source = tmp_path / "source.json"
    source.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        prepare_mall_config(source, tmp_path / "output", "0.2.5")
    assert not (tmp_path / "output").exists()


def test_manifest_records_exact_bytes_and_rejects_oversize(tmp_path):
    exe = tmp_path / "setup.exe"
    exe.write_bytes(b"MZtest-only-not-an-installer")
    result = installer_manifest(exe, "0.2.5", "abc")
    assert result["sha256"] == hashlib.sha256(exe.read_bytes()).hexdigest()
    assert result["size_bytes"] == exe.stat().st_size
    with exe.open("r+b") as stream:
        stream.truncate(MAX_INSTALLER_BYTES + 1)
    with pytest.raises(ValueError, match="512 MiB"):
        installer_manifest(exe, "0.2.5", "abc")
    exe.write_text("not an exe")
    with pytest.raises(ValueError, match="Windows EXE"):
        installer_manifest(exe, "0.2.5", "abc")


def test_frozen_runtime_does_not_download_when_bundle_is_missing(tmp_path, monkeypatch):
    import desktop.launcher as launcher
    monkeypatch.setattr(launcher.sys, "frozen", True, raising=False)
    monkeypatch.setattr(launcher, "resources", lambda: tmp_path)
    with pytest.raises(RuntimeError, match="缺少浏览器"):
        launcher.configure_bundled_runtime(tmp_path / "home")


def test_mall_build_cannot_update_to_upstream_binary(tmp_path, monkeypatch):
    from desktop import updates
    (tmp_path / "mall-client.json").write_text('{}')
    monkeypatch.setattr(updates.sys, "frozen", True, raising=False)
    monkeypatch.setattr(updates.sys, "_MEIPASS", str(tmp_path), raising=False)
    checker = updates.UpdateChecker("0.2.5", tmp_path / "cache", tmp_path)
    with patch.object(updates, "fetch_release", side_effect=AssertionError("Must not request upstream")):
        assert checker.check() is False
        assert checker.state()["status"] == "unavailable"
        with pytest.raises(ValueError, match="潮枢商城"):
            checker.download_url("v9.0.0")
        checker.start_monitor()
        assert checker.monitor is None
