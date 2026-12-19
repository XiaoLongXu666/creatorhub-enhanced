import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import patch

import pytest

from desktop.offline_bundle import prepare_mall_config, installer_manifest, MAX_INSTALLER_BYTES

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("damage", [None, "modified", "extra", "parent_path", "wrong_package"])
def test_fixed_webview_copy_is_exact_and_rejects_unverified_files(tmp_path, monkeypatch, damage):
    from desktop import build_windows as builder
    root = tmp_path / "repository"
    (root / "desktop").mkdir(parents=True)
    spec = {"version": "test-only", "architecture": "x64", "sha256": "0" * 64}
    (root / "desktop/webview2-fixed.public.json").write_text(json.dumps(spec))
    monkeypatch.setattr(builder, "ROOT", root)
    stage = tmp_path / "staging"
    source = stage / "webview2"
    records = []
    for name, data in (("msedgewebview2.exe", b"copy-only fixture"),
                       ("WidevineCdm/LICENSE", b"fixture license")):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        records.append({"path": name, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {**spec, "files": records}
    if damage == "modified":
        (source / "msedgewebview2.exe").write_bytes(b"changed")
    elif damage == "extra":
        (source / "unverified.dll").write_bytes(b"unapproved")
    elif damage == "parent_path":
        records[0]["path"] = "../outside.exe"
    elif damage == "wrong_package":
        manifest["sha256"] = "1" * 64
    (stage / "webview2-runtime.json").write_text(json.dumps(manifest), encoding="utf-8-sig")
    destination = tmp_path / "bundle/webview2"
    if damage:
        with pytest.raises(ValueError):
            builder.copy_verified_webview(stage, destination)
        assert not destination.exists()
    else:
        builder.copy_verified_webview(stage, destination)
        assert {p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()} == {
            row["path"] for row in records}
        for row in records:
            assert (destination / row["path"]).read_bytes() == (source / row["path"]).read_bytes()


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


def test_repository_resources_never_include_private_or_development_files(tmp_path):
    from desktop.bundle_policy import repository_resources, APP_ASSETS, DESKTOP_ASSETS, BUSINESS_DATA
    approved = ["config.example.yaml", *BUSINESS_DATA,
                *("app/web/" + n for n in APP_ASSETS),
                *("desktop/web/" + n for n in DESKTOP_ASSETS),
                "desktop/licenses/CreatorHub-LICENSE.upstream.txt",
                "desktop/languages/ChineseSimplified-LICENSE.txt"]
    for name in [*approved, "artifacts/emulator/system.img", "tests/sample.json", "data/user.db",
                 "docs/report.md", "app/mall/README.md", "app/web/test_preview.html", "config.yaml"]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    resources = repository_resources(tmp_path)
    assert {source.relative_to(tmp_path).as_posix() for source, _ in resources} == set(approved)
    assert all("\\" not in destination for _, destination in resources)
    (tmp_path / "app/web/mall.js").unlink()
    with pytest.raises(ValueError, match="Missing"):
        repository_resources(tmp_path)


@pytest.mark.parametrize("root", [PurePosixPath("/构建 空间"), PureWindowsPath("D:/构建 空间"),
                                  PureWindowsPath("//server/share/构建 空间")])
def test_relative_resource_names_are_portable_for_posix_drive_and_unc_roots(root):
    from desktop.bundle_paths import relative_resource_path
    from desktop.bundle_report import component
    relative = (root / "_internal/desktop/web/app.js").relative_to(root)
    assert relative_resource_path(relative).as_posix() == "_internal/desktop/web/app.js"
    assert relative_resource_path(str(relative)).as_posix() == "_internal/desktop/web/app.js"
    assert component(relative) == component(str(relative)) == "desktop-frontend"


@pytest.mark.parametrize("separator", ["/", "\\"])
@pytest.mark.parametrize("name", ["runtime/Tests/fixture.json", "runtime/docs/index.html",
                                 "runtime/.env.local", "runtime/user.SQLITE3", "runtime/test_preview.html"])
def test_exclusion_rules_match_both_path_separators(separator, name):
    from desktop.bundle_policy import excluded_resource
    assert excluded_resource(name.replace("/", separator))
    assert excluded_resource(PureWindowsPath(name))
    assert not excluded_resource("runtime/package/core.js".replace("/", separator))


@pytest.mark.parametrize("path_type", [PurePosixPath, PureWindowsPath])
def test_driver_wheel_paths_keep_exact_whitelist_on_both_platforms(tmp_path, monkeypatch, path_type):
    from types import SimpleNamespace
    import desktop.bundle_policy as policy
    names = ["patchright/driver/node.exe", "patchright/driver/package/cli.js",
             "patchright/driver/package/LICENSE", "patchright/driver/package/README.md",
             "patchright/driver/package/types/protocol.d.ts", "patchright/driver/package/tests/fixture.js",
             "patchright/driver/package/tools/build.js"]
    for name in names:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture", encoding="utf-8")
    dist = SimpleNamespace(files=[path_type(name) for name in names],
                           locate_file=lambda path: tmp_path / path.as_posix())
    monkeypatch.setattr(policy.metadata, "distribution", lambda _: dist)
    actual = policy.driver_data()
    assert {dest for _, dest in actual} == set(names[:3])
    assert all(source.is_file() for source, _ in actual)


def test_license_inventory_uses_portable_relative_names(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import desktop.offline_bundle as bundle
    source = tmp_path / "wheel"
    license_path = source / "runtime.dist-info/licenses/LICENSE.txt"
    license_path.parent.mkdir(parents=True)
    license_path.write_text("fixture license", encoding="utf-8")
    dist = SimpleNamespace(metadata={"Name": "runtime"}, version="1.0",
                           files=[PurePosixPath("runtime.dist-info/licenses/LICENSE.txt")],
                           locate_file=lambda path: source / path,
                           read_text=lambda _: "Name: runtime\nVersion: 1.0\n")
    monkeypatch.setattr(bundle.importlib.metadata, "distribution", lambda _: dist)
    output = tmp_path / "许可 空间"
    sources = bundle.collect_licenses(output, ["runtime"])
    result = json.loads((output / "inventory.json").read_text(encoding="utf-8"))
    assert result[0]["license_files"] == ["runtime/0/LICENSE.txt"]
    assert {path.relative_to(output).as_posix() for path in sources} == {
        "runtime/0/LICENSE.txt", "runtime/METADATA.txt", "inventory.json"}


def test_browser_revision_whitelist_does_not_copy_old_versions_or_emulators(tmp_path):
    from desktop.bundle_policy import browser_directories
    names = ("chromium", "chromium-headless-shell", "ffmpeg", "winldd")
    descriptors = tmp_path / "browsers.json"
    descriptors.write_text(json.dumps({"browsers": [dict(name=n, revision="42") for n in (*names, "android", "firefox")]}))
    for name in (*names, "android", "firefox"):
        (tmp_path / (name.replace("-", "_") + "-42")).mkdir()
    (tmp_path / "chromium-40").mkdir()
    assert {p.name for p in browser_directories(tmp_path, descriptors)} == {
        n.replace("-", "_") + "-42" for n in names}


def test_identical_contents_share_inno_source_but_keep_all_paths(tmp_path):
    from desktop.bundle_report import write_report
    bundle = tmp_path / "app"
    for name, data in (("CreatorHub.exe", b"MZmain"),
                       ("_internal/browsers/chromium-42/common.dll", b"same runtime"),
                       ("_internal/browsers/chromium_headless_shell-42/common.dll", b"same runtime"),
                       ("_internal/patchright/driver/node.exe", b"MZnode")):
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    inno = tmp_path / "installer-files.iss"
    report = write_report(bundle, tmp_path / "report", inno=inno)
    assert report["total_bytes"] - report["unique_content_bytes"] == len(b"same runtime")
    lines = [line for line in inno.read_text(encoding="utf-8-sig").splitlines() if 'DestName: "common.dll"' in line]
    assert len(lines) == 2
    assert lines[0].split('; DestDir:')[0] == lines[1].split('; DestDir:')[0]
    assert 'chromium_headless_shell-42' in lines[1]
    assert not report["forbidden"]
    # Only the archive source mapping changes; no local file is deleted/changed.
    assert (bundle / "_internal/browsers/chromium_headless_shell-42/common.dll").read_bytes() == b"same runtime"


def test_inno_manifest_and_size_report_handle_windows_paths_on_any_host(tmp_path):
    from copy import deepcopy
    from desktop.bundle_report import write_report, write_installer_files
    bundle = tmp_path / "安装 空间"
    for name in ["CreatorHub.exe", "_internal/desktop/web/中文 空格{ui}/app.js",
                 "_internal/app/web/中文 空格{ui}/app.js"]:
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"same fixture content")
    output = tmp_path / "report"
    baseline = tmp_path / "posix.iss"
    report = write_report(bundle, output, inno=baseline)
    assert report["unique_content_bytes"] == len(b"same fixture content")
    assert all("\\" not in item["path"] for item in report["files"])
    assert all("\\" not in path for group in report["duplicates"] for path in group["paths"])
    assert json.loads((output / "bundle-size.json").read_text(encoding="utf-8")) == report
    native = deepcopy(report)
    for item in native["files"]:
        item["path"] = str(PureWindowsPath(item["path"]))
    windows = tmp_path / "windows.iss"
    write_installer_files(bundle, windows, native)
    text = windows.read_text(encoding="utf-8-sig")
    assert text == baseline.read_text(encoding="utf-8-sig")
    assert 'DestDir: "{app}\\_internal\\desktop\\web\\中文 空格{{ui}"; DestName: "app.js"' in text


@pytest.mark.parametrize("path", ["/outside/file", r"C:\outside\file", "C:relative", r"\outside\file",
                                 r"\\server\share\file", "../private.db", r"app\..\private.db", "", "."])
def test_installer_manifest_rejects_absolute_and_parent_paths_on_any_host(tmp_path, path):
    from desktop.bundle_report import write_installer_files
    output = tmp_path / "bad.iss"
    report = {"forbidden": [], "files": [{"path": path, "bytes": 1, "sha256": "fixture"}]}
    with pytest.raises(ValueError, match="bundle-relative"):
        write_installer_files(tmp_path, output, report)
    assert not output.exists()


@pytest.mark.parametrize("name", ["_internal/CONFIG.YAML", "_internal/Cookies.JSON", "_internal/Profiles/fixture.txt",
                                  "_internal/browsers/chromium_headless_shell-42/debug.log"])
def test_private_files_remain_forbidden_with_windows_case_variants(tmp_path, name):
    from desktop.bundle_report import write_report
    bundle = tmp_path / "bundle"
    path = bundle / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"fixture")
    output = tmp_path / "report"
    with pytest.raises(ValueError, match="Forbidden"):
        write_report(bundle, output)
    assert json.loads((output / "bundle-size.json").read_text(encoding="utf-8"))["forbidden"] == [name]


@pytest.mark.parametrize("module_mode", [False, True])
def test_size_report_cli_supports_paths_with_spaces_and_non_ascii(tmp_path, module_mode):
    import os
    import subprocess
    import sys
    bundle = tmp_path / "安装 空间"
    binary = bundle / "_internal/patchright/driver/node.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"fixture")
    output = tmp_path / "诊断 空间"
    entry = ["-m", "desktop.bundle_report"] if module_mode else [str(ROOT / "desktop/bundle_report.py")]
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    result = subprocess.run([sys.executable, *entry, "--bundle", str(bundle), "--output", str(output)],
                            cwd=ROOT if module_mode else tmp_path, env=env,
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    report = json.loads((output / "bundle-size.json").read_text(encoding="utf-8"))
    assert report["components_bytes"] == {"node": len(b"fixture")}
    assert report["files"][0]["path"] == "_internal/patchright/driver/node.exe"


def test_oversize_and_forbidden_inputs_still_write_diagnostics(tmp_path, monkeypatch):
    import desktop.bundle_report as reporter
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "CreatorHub.exe").write_bytes(b"MZmain")
    installer = tmp_path / "Setup.exe"
    installer.write_bytes(b"MZ" + b"x" * 20)
    monkeypatch.setattr(reporter, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="512 MiB"):
        reporter.write_report(bundle, tmp_path / "size-report", installer=installer)
    result = json.loads((tmp_path / "size-report/bundle-size.json").read_text())
    assert result["installer"]["bytes"] == 22 and result["installer_within_limit"] is False
    (bundle / "private.db").write_text("private")
    with pytest.raises(ValueError, match="Forbidden"):
        reporter.write_report(bundle, tmp_path / "bad-report")
    assert json.loads((tmp_path / "bad-report/bundle-size.json").read_text())["forbidden"] == ["private.db"]


def test_actual_driver_whitelist_contains_one_node_and_required_protocol():
    from desktop.bundle_policy import driver_data
    selected = [dest for _, dest in driver_data()]
    assert len([x for x in selected if x.endswith(("/node", "/node.exe"))]) == 1
    for name in ("cli.js", "package.json", "browsers.json", "lib/coreBundle.js", "lib/utilsBundle.js"):
        assert "patchright/driver/package/" + name in selected
    assert not any(x.endswith((".d.ts", ".map", "README.md", "SKILL.md")) for x in selected)
    assert any("license" in x.lower() or "notice" in x.lower() for x in selected)


def test_pruned_driver_loads_real_cli_without_browser_or_network(tmp_path):
    import shutil
    import subprocess
    import sys
    from desktop.bundle_policy import driver_data
    for source, dest in driver_data():
        target = tmp_path / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    driver = tmp_path / "patchright/driver"
    result = subprocess.run([
        str(driver / ("node.exe" if sys.platform == "win32" else "node")),
        str(driver / "package/cli.js"), "--version"],
        capture_output=True, text=True, check=True, timeout=30)
    manifest = json.loads((driver / "package/package.json").read_text())
    assert result.stdout.strip() == "Version " + manifest["version"]


def test_runtime_closure_excludes_build_tools_and_respects_extras(monkeypatch):
    from types import SimpleNamespace
    import desktop.bundle_policy as policy
    installed = {
        "web": SimpleNamespace(requires=['core', 'optional; extra == "full"',
                                         'wrong-platform; sys_platform == "never"']),
        "core": SimpleNamespace(requires=[]),
        "optional": SimpleNamespace(requires=['core']),
        "pytest": SimpleNamespace(requires=[]),
    }
    monkeypatch.setattr(policy.metadata, "distribution", lambda name: installed[name])
    assert set(policy.runtime_distributions(["web"])) == {"web", "core"}
    assert set(policy.runtime_distributions(["web[full] # release feature"])) == {"web", "core", "optional"}


@pytest.mark.parametrize("separator", ["/", "\\"])
def test_analysis_gate_rejects_unowned_code_and_records_omitted_private_data(tmp_path, monkeypatch, separator):
    from types import SimpleNamespace
    import sys
    import desktop.bundle_policy as policy
    root = tmp_path / "repository"
    root.mkdir()
    (root / "requirements.txt").write_text("")
    names = ["app/main.py", "app/web/mall.js", "docs/private.db", "app/web/preview.html",
             "build/analysis/base_library.zip", "docs/base_library.zip",
             "vendor/runtime/core.py", "vendor/runtime/tests/data.json", "vendor/runtime/native.dll",
             "vendor/undeclared/code.py"]
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    wheel = SimpleNamespace(files=[Path(n) for n in names if n.startswith("vendor/runtime/")],
                            locate_file=lambda name: root / name)
    monkeypatch.setattr(policy, "runtime_distributions", lambda _: {"runtime": wheel})
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace(__file__=str(tmp_path / "PyInstaller/__init__.py")))
    def entry(dest, source, kind):
        return dest.replace("/", separator), str(root / source), kind
    analysis = SimpleNamespace(
        tocfilename=str(root / "build/analysis/Analysis-00.toc"),
        pure=[("desktop", "-", "PYMODULE"), entry("app.main", "app/main.py", "PYMODULE"),
              entry("runtime.core", "vendor/runtime/core.py", "PYMODULE")],
        binaries=[entry("runtime/native.dll", "vendor/runtime/native.dll", "BINARY")],
        datas=[entry("app/web/mall.js", "app/web/mall.js", "DATA"),
               entry("base_library.zip", "build/analysis/base_library.zip", "DATA"),
               entry("base_library.zip", "docs/base_library.zip", "DATA"),
               entry("private.db", "docs/private.db", "DATA"),
               entry("app/web/preview.html", "app/web/preview.html", "DATA"),
               entry("runtime/tests/data.json", "vendor/runtime/tests/data.json", "DATA")])
    inputs = [(root / "app/web/mall.js", "app/web/mall.js")]
    policy.audit_analysis(analysis, root, inputs, tmp_path / "audit")
    assert len(analysis.pure) == 3 and len(analysis.binaries) == 1
    # Preserve native PyInstaller entries; only portable manifests normalize them.
    assert [item[0] for item in analysis.datas] == ["app/web/mall.js".replace("/", separator), "base_library.zip"]
    report = json.loads((tmp_path / "audit/analysis-policy.json").read_text())
    assert len(report["excluded"]) == 4
    assert all("\\" not in item["path"] for item in report["included"] + report["excluded"])
    assert {item["path"] for item in report["included"]} == {
        "desktop", "app.main", "runtime.core", "runtime/native.dll", "app/web/mall.js", "base_library.zip"}
    assert {item["path"] for item in report["excluded"]} == {
        "base_library.zip", "private.db", "app/web/preview.html", "runtime/tests/data.json"}
    analysis.pure.append(entry("undeclared.code", "vendor/undeclared/code.py", "PYMODULE"))
    with pytest.raises(ValueError, match="undeclared.code"):
        policy.audit_analysis(analysis, root, inputs, tmp_path / "failed-audit")
    assert json.loads((tmp_path / "failed-audit/analysis-policy.json").read_text())["errors"] == ["undeclared.code"]


def test_media_http_and_ffi_work_without_build_dependencies():
    import subprocess
    import sys
    from desktop.bundle_policy import DEVELOPMENT_MODULES
    script = '''
import sys, importlib.abc, json
excluded = json.loads(sys.argv[1])
class RuntimeOnly(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + '.') for name in excluded):
            raise ImportError('Excluded build-only module: ' + fullname)
sys.meta_path.insert(0, RuntimeOnly())
import numpy as np, cv2, httpx, curl_cffi
from cffi import FFI
ffi = FFI()
ffi.cdef('struct point { int x; int y; };')
point = ffi.new('struct point *', {'x': 3, 'y': 4})
assert point.x + point.y == 7
ok, png = cv2.imencode('.png', np.zeros((2, 3, 3), dtype=np.uint8))
assert ok and cv2.imdecode(png, cv2.IMREAD_COLOR).shape == (2, 3, 3)
assert httpx.Request('GET', 'https://example.invalid/').method == 'GET'
handle = curl_cffi.Curl()
handle.close()
print('runtime dependencies OK; no network requests')
'''
    result = subprocess.run([sys.executable, "-I", "-c", script, json.dumps(DEVELOPMENT_MODULES)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
