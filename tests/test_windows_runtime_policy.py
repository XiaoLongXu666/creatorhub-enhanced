"""Unit safety contracts; real PE/WinTrust acceptance runs in Windows preflight."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys

import pytest

from desktop import windows_runtime_policy as native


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



def entry(path, kind="BINARY"):
    return path.name, str(path), kind


def microsoft(path, status="Valid", subject="CN=Microsoft Corporation, O=Microsoft Corporation, C=US"):
    return {"source": str(path), "status": status, "subject": subject}


@pytest.mark.parametrize("folder", ["Java_Temurin-Hotspot_jdk/17.0.21-100000002/x64/bin",
                                    "Windows Kits/10/Redist/ucrt/DLLs/x64", "vendor runtime"])
def test_collected_microsoft_dll_uses_identity_not_installation_layout(tmp_path, monkeypatch, folder):
    dll = tmp_path / folder / "api-ms-win-crt-runtime-l1-1-0.dll"
    monkeypatch.setattr(native, "inspect_pe", lambda _: {"machine": 0x8664, "is_dll": True})
    monkeypatch.setattr(native, "verify_signatures", lambda paths, reports: {dll: microsoft(dll)})
    approved, rejected = native.approve_collected_runtimes([entry(dll)], tmp_path)
    assert not rejected and set(approved) == {dll}
    assert approved[dll]["collected_by"] == "PyInstaller.Analysis"
    assert approved[dll]["component"] == "microsoft-signed-runtime"


@pytest.mark.parametrize("status,subject", [
    ("NotSigned", "O=Microsoft Corporation"), ("HashMismatch", "O=Microsoft Corporation"),
    ("NotTrusted", "O=Microsoft Corporation"), ("UnknownError", "O=Microsoft Corporation"),
    ("Valid", "CN=Microsoft Corporation, O=Unrelated Publisher"),
    ("Valid", "O=Microsoft Corporation Impersonator"), ("Valid", "O=Microsoft Corporation Ltd"),
])
def test_external_unsigned_modified_or_untrusted_publishers_are_rejected(tmp_path, monkeypatch, status, subject):
    dll = tmp_path / "ucrtbase.dll"
    monkeypatch.setattr(native, "inspect_pe", lambda _: {"machine": 0x8664, "is_dll": True})
    monkeypatch.setattr(native, "verify_signatures", lambda paths, reports: {dll: microsoft(dll, status, subject)})
    approved, rejected = native.approve_collected_runtimes([entry(dll)], tmp_path)
    assert not approved and rejected[dll] == "external-runtime-requires-valid-microsoft-signature"


@pytest.mark.parametrize("pe", [{"machine": 0x14c, "is_dll": True}, {"machine": 0xAA64, "is_dll": True},
                                 {"machine": 0x8664, "is_dll": False}, ValueError("invalid PE")])
def test_external_wrong_architecture_executables_and_invalid_pe_fail_closed(tmp_path, monkeypatch, pe):
    dll = tmp_path / "ucrtbase.dll"
    def inspect(_):
        if isinstance(pe, Exception):
            raise pe
        return pe
    monkeypatch.setattr(native, "inspect_pe", inspect)
    monkeypatch.setattr(native, "verify_signatures", lambda *_: pytest.fail("Invalid PE reached signature verifier"))
    approved, rejected = native.approve_collected_runtimes([entry(dll)], tmp_path)
    assert not approved and dll in rejected


@pytest.mark.parametrize("name,kind", [("payload.exe", "BINARY"), ("ucrtbase.dll", "DATA"), ("private.db", "BINARY")])
def test_non_dll_entries_cannot_use_external_runtime_exception(tmp_path, name, kind):
    path = tmp_path / name
    approved, rejected = native.approve_collected_runtimes([entry(path, kind)], tmp_path)
    assert not approved and rejected[path] == "external-runtime-must-be-a-collected-dll"


@pytest.mark.parametrize("failure", [False, True])
def test_missing_signature_evidence_and_verifier_failures_do_not_allow_dlls(tmp_path, monkeypatch, failure):
    dll = tmp_path / "ucrtbase.dll"
    monkeypatch.setattr(native, "inspect_pe", lambda _: {"machine": 0x8664, "is_dll": True})
    def verify(*_):
        if failure:
            raise TimeoutError("WinTrust unavailable")
        return {}
    monkeypatch.setattr(native, "verify_signatures", verify)
    approved, rejected = native.approve_collected_runtimes([entry(dll)], tmp_path)
    assert not approved and dll in rejected


def test_analysis_keeps_wheel_runtimes_separate_from_project_assets(tmp_path, monkeypatch):
    from desktop import bundle_policy as policy
    root, wheel_root = tmp_path / "repository", tmp_path / "site-packages"
    root.mkdir()
    (root / "requirements.txt").write_text("", encoding="utf-8")
    files = ["webview/lib/Microsoft.Web.WebView2.Core.dll", "webview/lib/runtimes/win-x64/native/WebView2Loader.dll",
             "pythonnet/runtime/Python.Runtime.dll", "imageio_ffmpeg/binaries/ffmpeg-win-x86_64.exe",
             "patchright/driver/node.exe"]
    explicit_names = ["browsers/chromium-1228/chrome-win64/chrome.exe"]
    explicit = [(root / name, name) for name in explicit_names]
    external = tmp_path / "Java/bin/api-ms-win-crt-runtime-l1-1-0.dll"
    project = root / "backups/ucrtbase.dll"
    foreign = tmp_path / "Downloads/payload.dll"
    development = tmp_path / "vendor/tests/development.dll"
    private = root / "data/private.db"
    for path in [*(wheel_root / name for name in files), *(path for path, _ in explicit), external, project, foreign, development, private]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"unit-test fixture; not executable")
    wheel = SimpleNamespace(files=[Path(name) for name in files], locate_file=lambda file: wheel_root / file)
    monkeypatch.setattr(policy, "runtime_distributions", lambda _: {"runtime-wheel": wheel})
    monkeypatch.setitem(sys.modules, "PyInstaller", SimpleNamespace(__file__=str(tmp_path / "PyInstaller/__init__.py")))
    checked = []
    def approve(entries, reports):
        checked.extend(Path(source) for _, source, _ in entries)
        return {external: {"component": "microsoft-signed-runtime"}}, {foreign: "invalid-runtime-pe"}
    monkeypatch.setattr(policy, "approve_collected_runtimes", approve)
    binaries = [(name, str(wheel_root / name), "BINARY") for name in files]
    binaries += [(name, str(path), "BINARY") for path, name in explicit]
    binaries += [entry(path) for path in (external, project, foreign, development)]
    analysis = SimpleNamespace(pure=[], binaries=binaries, datas=[("private.db", str(private), "DATA")])
    with pytest.raises(ValueError, match="Unexpected runtime code"):
        policy.audit_analysis(analysis, root, explicit, tmp_path / "audit")
    assert set(checked) == {external, foreign}  # Project DLL cannot use publisher exception.
    kept = {Path(source) for _, source, _ in analysis.binaries}
    assert kept == {*(wheel_root / name for name in files), *(path for path, _ in explicit), external}
    assert not analysis.datas
    report = json.loads((tmp_path / "audit/analysis-policy.json").read_text())
    assert set(report["errors"]) == {project.name, foreign.name, development.name}
    assert any(r["path"] == "private.db" for r in report["excluded"])


@pytest.mark.parametrize("module_key", ["PSModulePath", "psmodulepath"])
def test_verifier_uses_native_executable_and_child_only_module_environment(tmp_path, monkeypatch, module_key):
    windows = tmp_path / "Windows"
    executable = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32", maxsize=2**63 - 1))
    monkeypatch.setenv("SystemRoot", str(windows))
    monkeypatch.setenv(module_key, "PowerShell7/modules;incompatible/modules")
    monkeypatch.setenv("PSModuleAnalysisCachePath", "PowerShell7/cache")
    original = dict(os.environ)
    def run(command, **kwargs):
        assert command[0] == str(executable)
        assert "-NoProfile" in command and "-NonInteractive" in command
        env = kwargs["env"]
        assert {k: v for k, v in env.items() if k.upper() == "PSMODULEPATH"} == {
            "PSModulePath": str(executable.parent / "Modules")}
        assert not any(k.upper() == "PSMODULEANALYSISCACHEPATH" for k in env)
        assert env.get("PATH") == original.get("PATH")
        assert kwargs["check"] is True and kwargs["timeout"] == 180
        output = Path(command[command.index("-OutputFile") + 1])
        output.write_text(json.dumps([microsoft(tmp_path / "runtime.dll")]))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(native.subprocess, "run", run)
    result = native.verify_signatures([tmp_path / "runtime.dll"], tmp_path)
    assert result[tmp_path / "runtime.dll"]["status"] == "Valid"
    assert dict(os.environ) == original
    launch = json.loads((tmp_path / "runtime-signature-launch.json").read_text())
    assert launch["returncode"] == 0
    assert next(v for k, v in launch["inherited_module_environment"].items()
                if k.upper() == "PSMODULEPATH") == "PowerShell7/modules;incompatible/modules"


def test_verifier_failure_keeps_diagnostics_and_cannot_reuse_stale_results(tmp_path, monkeypatch):
    import subprocess
    executable = tmp_path / "System32/WindowsPowerShell/v1.0/powershell.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32", maxsize=2**63 - 1))
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    (tmp_path / "runtime-signatures.json").write_text('[{"status":"Valid"}]')
    def run(command, **kwargs):
        kwargs["stdout"].write("Security module failed: CouldNotAutoloadMatchingModule")
        raise subprocess.CalledProcessError(1, command)
    monkeypatch.setattr(native.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="runtime-signature-process.log"):
        native.verify_signatures([tmp_path / "runtime.dll"], tmp_path)
    assert not (tmp_path / "runtime-signatures.json").exists()
    assert "CouldNotAutoloadMatchingModule" in (tmp_path / "runtime-signature-process.log").read_text()
    assert json.loads((tmp_path / "runtime-signature-launch.json").read_text())["error_type"] == "CalledProcessError"


# Native integration cases are defined only on Windows. Linux unit results are
# never used as evidence that PE loading or WinTrust passed on the CI runner.
if sys.platform == "win32":
    @pytest.mark.parametrize("module_environment", ["inherited", "incompatible", "absent"])
    def test_real_installed_microsoft_dll_and_modified_copy(tmp_path, monkeypatch, module_environment):
        import shutil
        if module_environment == "incompatible":
            # Real PowerShell manifests that 5.1 cannot load. The actual DLL and
            # native signature verifier remain real for every environment case.
            for name in ("Microsoft.PowerShell.Security", "Microsoft.PowerShell.Utility", "Microsoft.PowerShell.Management"):
                module = tmp_path / "foreign-modules" / name
                module.mkdir(parents=True)
                (module / f"{name}.psd1").write_text("@{ ModuleVersion = '99.0'; PowerShellVersion = '99.0' }")
            monkeypatch.setenv("PSModulePath", str(tmp_path / "foreign-modules"))
            monkeypatch.setenv("PSModuleAnalysisCachePath", str(tmp_path / "foreign-cache"))
        elif module_environment == "absent":
            monkeypatch.delenv("PSModulePath", raising=False)
        original_environment = dict(os.environ)
        # CI artifacts must survive assertions failing before app Analysis starts.
        reports = Path(os.environ.get("CREATORHUB_WINDOWS_TEST_REPORTS", str(tmp_path))) / module_environment
        reports.mkdir(parents=True, exist_ok=True)
        source = Path(sys.base_prefix) / "vcruntime140.dll"
        assert source.is_file(), "The pinned Windows x64 CPython runtime must include VC Runtime"
        clean, modified = tmp_path / "clean.dll", tmp_path / "modified.dll"
        shutil.copyfile(source, clean)
        shutil.copyfile(source, modified)
        # Change a real executable section byte; keep the PE header parseable.
        import pefile
        with pefile.PE(str(modified), fast_load=True) as pe:
            offset = pe.sections[0].PointerToRawData
        with modified.open("r+b") as stream:
            stream.seek(offset)
            value = stream.read(1)[0]
            stream.seek(offset)
            stream.write(bytes([value ^ 1]))
        approved, rejected = native.approve_collected_runtimes([entry(clean), entry(modified)], reports)
        assert dict(os.environ) == original_environment
        assert set(approved) == {clean}, rejected
        assert modified in rejected
        signatures = json.loads((reports / "runtime-signatures.json").read_text(encoding="utf-8-sig"))
        assert len(signatures) == 2 and all(isinstance(r["source"], str) for r in signatures)
        assert next(r for r in signatures if Path(r["source"]) == clean)["status"] == "Valid"
        assert next(r for r in signatures if Path(r["source"]) == modified)["status"] == "HashMismatch"
        diagnostics = json.loads((reports / "runtime-signature-environment.json").read_text(encoding="utf-8-sig"))
        assert diagnostics["edition"] == "Desktop" and diagnostics["is_64bit"] is True
        assert diagnostics["error"] is None
        assert diagnostics["command"]["module"] == "Microsoft.PowerShell.Security"
        assert all(Path(m["manifest"]).is_relative_to(Path(diagnostics["ps_home"]) / "Modules")
                   for m in diagnostics["modules"])
        # Also exercise the single-result JSON contract with the same real file.
        single = native.verify_signatures([clean], reports / "single")
        assert len(single) == 1 and single[clean]["status"] == "Valid"
