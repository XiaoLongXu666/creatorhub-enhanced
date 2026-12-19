"""Windows runtime provenance regressions; no DLL execution or real accounts."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys

import pytest

from desktop import windows_runtime_policy as native


@pytest.fixture
def roots(tmp_path):
    return {"sdk": [tmp_path / "Windows Kits/10"], "vc": [tmp_path / "Visual Studio/2022/Enterprise"]}


@pytest.mark.parametrize("folder", ["Redist/ucrt/DLLs/x64", "Redist/10.0.26100.0/ucrt/DLLs/x64"])
@pytest.mark.parametrize("name", ["api-ms-win-crt-runtime-l1-1-0.dll", "api-ms-win-crt-convert-l1-1-0.dll",
                                 "api-ms-win-core-synch-l1-2-0.dll", "ucrtbase.dll"])
def test_sdk_layouts_accept_runtime_families(roots, folder, name):
    assert native.redist_origin(roots["sdk"][0] / folder / name, roots) == "windows-sdk-ucrt"


@pytest.mark.parametrize("assembly,name", [("Microsoft.VC143.CRT", "vcruntime140.dll"),
                                           ("Microsoft.VC143.CRT", "vcruntime140_1.dll"),
                                           ("Microsoft.VC143.CRT", "msvcp140_atomic_wait.dll"),
                                           ("Microsoft.VC143.CRT", "concrt140.dll"),
                                           ("Microsoft.VC143.OpenMP", "vcomp140.dll")])
@pytest.mark.parametrize("variant", ["", "onecore/"])
def test_visual_cpp_runtime_layouts(roots, assembly, name, variant):
    source = roots["vc"][0] / f"VC/Redist/MSVC/14.44.35211/{variant}x64/{assembly}/{name}"
    assert native.redist_origin(source, roots) == "visual-cpp-runtime"


@pytest.mark.parametrize("relative", ["Redist/ucrt/DLLs/x86/api-ms-win-crt-runtime-l1-1-0.dll",
                                     "Redist/ucrt/DLLs/arm64/ucrtbase.dll",
                                     "bin/x64/ucrtbase.dll", "Redist/ucrt/DLLs/x64/custom.dll",
                                     "Redist/ucrt/DLLs/x64/tests/ucrtbase.dll",
                                     "Redist/development/ucrt/DLLs/x64/ucrtbase.dll",
                                     "Redist/ucrt/DLLs/x64/ucrtbase.dll.backup"])
def test_sdk_development_wrong_architecture_and_unrelated_files_are_not_trusted(roots, relative):
    assert native.redist_origin(roots["sdk"][0] / relative, roots) is None


def test_same_runtime_name_outside_installed_roots_is_rejected(roots, tmp_path):
    for path in [tmp_path / "Downloads/api-ms-win-crt-runtime-l1-1-0.dll",
                 tmp_path / "fake Windows Kits/10/Redist/ucrt/DLLs/x64/ucrtbase.dll",
                 roots["sdk"][0] / "../elsewhere/Redist/ucrt/DLLs/x64/ucrtbase.dll",
                 roots["vc"][0] / "VC/Redist/MSVC/14.44.35211/x64/Microsoft.VC143.CRT/vcruntime140d.dll"]:
        assert native.redist_origin(path, roots) is None


@pytest.mark.parametrize("owner,relative,expected", [
    ("python", "python311.dll", "python-system-runtime"),
    ("python", "DLLs/_sqlite3.pyd", "python-system-runtime"),
    ("python", "DLLs/libcrypto-3.dll", "python-system-runtime"),
    ("windows", "System32/ucrtbase.dll", "windows-system-runtime"),
    ("windows", "System32/vcruntime140.dll", "windows-system-runtime"),
    ("windows", "System32/downlevel/api-ms-win-crt-runtime-l1-1-0.dll", "windows-system-runtime"),
    ("windows", "WinSxS/amd64_microsoft.vc140.crt_1.0/vcruntime140.dll", "windows-system-runtime"),
    ("windows", "Microsoft.NET/Framework64/v4.0.30319/clr.dll", "windows-system-runtime"),
    ("windows", "Temp/ucrtbase.dll", None),
    ("windows", "SysWOW64/vcruntime140.dll", None),
    ("windows", "System32/tests/ucrtbase.dll", None),
    ("python", "Lib/site-packages/unregistered/vcruntime140.dll", None),
    ("python", "DLLs/tests/ucrtbase.dll", None),
    ("python", "config.yaml", None),
])
def test_system_and_python_native_locations_are_bounded(tmp_path, owner, relative, expected):
    python, windows = tmp_path / "Python", tmp_path / "Windows"
    source = {"python": python, "windows": windows}[owner] / relative
    assert native.system_binary_origin(source, python, windows) == expected


def test_machine_installation_discovery_ignores_user_search_path_overrides(tmp_path, monkeypatch):
    program_files = tmp_path / "Program Files"
    sdk = program_files / "Windows Kits/10"
    vs = program_files / "Microsoft Visual Studio/2022/Enterprise"
    sdk.mkdir(parents=True)
    (vs / "VC/Redist/MSVC").mkdir(parents=True)
    registered_sdk = tmp_path / "machine registered SDK"
    registered_sdk.mkdir()
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(native, "_registry_installations", lambda key, _: {registered_sdk} if "Windows Kits" in key else set())
    for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ProgramFiles", str(program_files))
    monkeypatch.setenv("WindowsSdkDir", str(tmp_path / "untrusted SDK"))
    monkeypatch.setenv("VCINSTALLDIR", str(tmp_path / "untrusted VC"))
    assert native.installed_redist_roots() == {"sdk": sorted([sdk, registered_sdk]), "vc": [vs]}


def test_registry_discovery_reads_machine_views_and_validates_installation_values(tmp_path, monkeypatch):
    from contextlib import nullcontext
    sdk = tmp_path / "SDK"
    sdk.mkdir()
    values = [("KitsRoot10", str(sdk), 1), ("KitsRoot11", "%TEST_SDK%", 2),
              ("KitsRoot12", "relative/not-installed", 1), ("Other", str(sdk), 1)]
    calls = []
    def open_key(hive, key, reserved, access):
        calls.append((hive, key, access))
        return nullcontext("key")
    monkeypatch.setitem(sys.modules, "winreg", SimpleNamespace(
        HKEY_LOCAL_MACHINE="HKLM", KEY_WOW64_64KEY=0x100, KEY_WOW64_32KEY=0x200,
        KEY_READ=0x1, REG_SZ=1, REG_EXPAND_SZ=2, OpenKey=open_key,
        QueryInfoKey=lambda key: (0, len(values), 0), EnumValue=lambda key, index: values[index],
        ExpandEnvironmentStrings=lambda value: str(sdk)))
    key = r"SOFTWARE\Microsoft\Windows Kits\Installed Roots"
    assert native._registry_installations(key, lambda name: name.startswith("KitsRoot")) == {sdk}
    assert calls == [("HKLM", key, 0x101), ("HKLM", key, 0x201)]


def pe(*imports, machine=0x8664, is_dll=True):
    return {"machine": machine, "is_dll": is_dll, "imports": set(imports)}


def test_sdk_and_vc_runtime_require_reachable_dependencies(roots, tmp_path):
    seed = tmp_path / "Python/python311.dll"
    api = roots["sdk"][0] / "Redist/ucrt/DLLs/x64/api-ms-win-crt-runtime-l1-1-0.dll"
    ucrt = api.parent / "ucrtbase.dll"
    vc = roots["vc"][0] / "VC/Redist/MSVC/14.44.35211/x64/Microsoft.VC143.CRT/vcruntime140.dll"
    unused = api.parent / "api-ms-win-crt-unused-l1-1-0.dll"
    foreign = tmp_path / "Downloads/ucrtbase.dll"
    metadata = {seed: pe(api.name, vc.name), api: pe(ucrt.name), ucrt: pe(), vc: pe(), unused: pe()}
    approved, rejected = native.approve_redist_dependencies(
        [api, ucrt, vc, unused, foreign], [seed], roots, inspector=lambda path: metadata[path])
    assert set(approved) == {api, ucrt, vc}
    assert approved[api]["required_by"] == seed.as_posix()
    assert approved[ucrt]["required_by"] == api.as_posix()
    assert approved[vc]["component"] == "visual-cpp-runtime"
    assert rejected[unused] == "no-dependency-from-trusted-runtime"
    assert foreign not in approved  # Even though its basename is imported.
    assert native.approve_redist_dependencies([api, ucrt], [], roots, inspector=lambda path: metadata[path])[0] == {}


@pytest.mark.parametrize("metadata", [pe(machine=0x14c), pe(machine=0xAA64), pe(is_dll=False), ValueError("invalid PE")])
def test_name_and_sdk_location_alone_cannot_authorize_bad_binaries(roots, tmp_path, metadata):
    source = roots["sdk"][0] / "Redist/ucrt/DLLs/x64/ucrtbase.dll"
    seed = tmp_path / "Python/python311.dll"
    def inspect(path):
        if path == seed:
            return pe(source.name)
        if isinstance(metadata, Exception):
            raise metadata
        return metadata
    approved, rejected = native.approve_redist_dependencies([source], [seed], roots, inspector=inspect)
    assert not approved and source in rejected


def test_pe_reader_checks_normal_delay_and_forwarded_imports(monkeypatch):
    calls = []
    image = SimpleNamespace(
        FILE_HEADER=SimpleNamespace(Machine=0x8664, Characteristics=0x2000),
        DIRECTORY_ENTRY_IMPORT=[SimpleNamespace(dll=b"VCRUNTIME140.dll")],
        DIRECTORY_ENTRY_DELAY_IMPORT=[SimpleNamespace(dll=b"api-ms-win-crt-runtime-l1-1-0.dll")],
        DIRECTORY_ENTRY_EXPORT=SimpleNamespace(symbols=[SimpleNamespace(forwarder=b"ucrtbase.memcpy")]),
        parse_data_directories=lambda **kw: calls.append(kw), close=lambda: calls.append("closed"))
    monkeypatch.setitem(sys.modules, "pefile", SimpleNamespace(
        PE=lambda filename, fast_load: image,
        DIRECTORY_ENTRY={"IMAGE_DIRECTORY_ENTRY_IMPORT": 1, "IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT": 13,
                         "IMAGE_DIRECTORY_ENTRY_EXPORT": 0}))
    result = native.inspect_pe(Path("fixture.dll"))
    assert result == pe("vcruntime140.dll", "api-ms-win-crt-runtime-l1-1-0.dll", "ucrtbase.dll")
    assert calls[0]["directories"] == [1, 13, 0] and calls[-1] == "closed"


def test_analysis_preserves_runtime_inputs_but_rejects_foreign_dlls_and_private_data(tmp_path, monkeypatch, roots):
    from desktop import bundle_policy as policy
    root, wheel_root = tmp_path / "repository", tmp_path / "site-packages"
    root.mkdir()
    (root / "requirements.txt").write_text("", encoding="utf-8")
    files = ["webview/lib/Microsoft.Web.WebView2.Core.dll", "webview/lib/runtimes/win-x64/native/WebView2Loader.dll",
             "pythonnet/runtime/Python.Runtime.dll", "imageio_ffmpeg/binaries/ffmpeg-win-x86_64.exe"]
    explicit_names = ["patchright/driver/node.exe", "browsers/chromium-1228/chrome-win64/chrome.exe"]
    explicit = [(root / name, name) for name in explicit_names]
    sdk_dll = roots["sdk"][0] / "Redist/10.0.26100.0/ucrt/DLLs/x64/api-ms-win-crt-runtime-l1-1-0.dll"
    foreign = tmp_path / "Downloads/vcruntime140.dll"
    private = root / "data/private.db"
    windows_temp = tmp_path / "Windows/Temp/not-a-runtime.dll"
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    for path in [*(wheel_root / name for name in files), *(path for path, _ in explicit), sdk_dll, foreign, private, windows_temp]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"unit-test fixture; not executable")
    wheel = SimpleNamespace(files=[Path(name) for name in files], locate_file=lambda file: wheel_root / file)
    monkeypatch.setattr(policy, "runtime_distributions", lambda _: {"runtime-wheel": wheel})
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace(__file__=str(tmp_path / "PyInstaller/__init__.py")))
    monkeypatch.setattr(policy, "installed_redist_roots", lambda: roots)
    monkeypatch.setattr(native, "inspect_pe", lambda path: pe() if path == sdk_dll else pe(sdk_dll.name, foreign.name))
    binaries = [(name, str(wheel_root / name), "BINARY") for name in files]
    binaries += [(name, str(path), "BINARY") for path, name in explicit]
    binaries += [(sdk_dll.name, str(sdk_dll), "BINARY"), (foreign.name, str(foreign), "BINARY")]
    analysis = SimpleNamespace(pure=[], binaries=binaries, datas=[("private.db", str(private), "DATA"),
                                                               (windows_temp.name, str(windows_temp), "DATA")])
    report_dir = tmp_path / "diagnostics"
    with pytest.raises(ValueError, match="vcruntime140.dll"):
        policy.audit_analysis(analysis, root, explicit, report_dir)
    report = json.loads((report_dir / "analysis-policy.json").read_text(encoding="utf-8"))
    assert report["errors"] == [foreign.name]
    assert {r["path"] for r in report["included"]} == {*files, *explicit_names, sdk_dll.name}
    assert {r["path"] for r in report["excluded"]} == {foreign.name, "private.db", windows_temp.name}
    sdk_record = next(r for r in report["included"] if r["path"] == sdk_dll.name)
    assert sdk_record["source"] == sdk_dll.as_posix()
    assert sdk_record["component"] == "windows-sdk-ucrt" and sdk_record["required_by"]
    # The same legitimate inputs pass once the unrelated file is removed; no
    # policy bypass or fallback is needed for the SDK runtime.
    policy.audit_analysis(analysis, root, explicit, report_dir)
    assert json.loads((report_dir / "analysis-policy.json").read_text(encoding="utf-8"))["errors"] == []
