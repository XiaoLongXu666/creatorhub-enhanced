"""Build-only checks for native dependencies already collected by PyInstaller.

The collector owns dependency resolution (including PATH). Project assets and
wheel ownership are checked separately in bundle_policy; external Microsoft
redistributables are authenticated by Windows, not guessed from SDK directories.
"""
from pathlib import Path
import json
import re
import subprocess
import sys

_UCRT = re.compile(r"(?:ucrtbase|api-ms-win-(?:crt|core)-[a-z0-9-]+)\.dll")


def system_binary_origin(source, python_prefix, windows_root):
    """Native runtime locations only; Windows/Temp and arbitrary subtrees are not trusted."""
    source = Path(source).resolve()
    prefix = Path(python_prefix).resolve()
    windows = Path(windows_root).resolve()
    if source.suffix.lower() not in {".dll", ".pyd"}:
        return None
    if source.parent in {prefix, prefix / "DLLs"}:
        return "python-system-runtime"
    if not source.is_relative_to(windows) or source.suffix.lower() != ".dll":
        return None
    parts = tuple(p.lower() for p in source.relative_to(windows).parts)
    if len(parts) == 2 and parts[0] == "system32":
        return "windows-system-runtime"
    if len(parts) == 3 and parts[:2] == ("system32", "downlevel") and _UCRT.fullmatch(parts[-1]):
        return "windows-system-runtime"
    if len(parts) == 3 and parts[0] == "winsxs" and parts[1].startswith("amd64_"):
        return "windows-system-runtime"
    if (len(parts) == 4 and parts[:2] == ("microsoft.net", "framework64") and
            re.fullmatch(r"v\d+(?:\.\d+)+", parts[2])):
        return "windows-system-runtime"
    return None


def inspect_pe(source):
    """Read real PE metadata without loading native code; no custom import walker."""
    import pefile
    with pefile.PE(str(source), fast_load=True) as pe:
        return {"machine": pe.FILE_HEADER.Machine,
                "is_dll": bool(pe.FILE_HEADER.Characteristics & 0x2000)}


def verify_signatures(paths, reports):
    """Batch WinTrust verification. Failure never falls back to trusting a filename."""
    if sys.platform != "win32":
        raise RuntimeError("External Windows DLL verification requires Windows")
    request = Path(reports) / "runtime-signature-inputs.json"
    result = Path(reports) / "runtime-signatures.json"
    request.write_text(json.dumps([str(path) for path in paths]), encoding="utf-8")
    result.unlink(missing_ok=True)
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", str(Path(__file__).with_name("verify_runtime_signatures.ps1")),
                    "-InputFile", str(request), "-OutputFile", str(result)], check=True, timeout=180)
    return {Path(record["source"]).resolve(): record
            for record in json.loads(result.read_text(encoding="utf-8-sig"))}


def approve_collected_runtimes(entries, reports):
    """Authenticate additional DLLs from Analysis.binaries, without recollecting.

    Python/wheel-owned inputs, including managed WebView2 DLLs and vendor EXEs,
    have their own provenance rules. This exception admits only x64 DLLs with a
    valid Microsoft signature. It does not scan or trust an entire JDK/SDK/PATH.
    """
    approved, rejected, metadata = {}, {}, {}
    for dest, source, kind in entries:
        path = Path(source).resolve()
        if kind != "BINARY" or path.suffix.lower() != ".dll" or Path(dest).suffix.lower() != ".dll":
            rejected[path] = "external-runtime-must-be-a-collected-dll"
            continue
        try:
            pe = inspect_pe(path)
            if pe["machine"] != 0x8664 or not pe["is_dll"]:
                rejected[path] = "external-runtime-must-be-an-amd64-dll"
                continue
            metadata[path] = pe
        except Exception as error:
            rejected[path] = "invalid-runtime-pe:" + type(error).__name__
    if metadata:
        try:
            signatures = verify_signatures(sorted(metadata), reports)
        except Exception as error:
            for path in metadata:
                rejected[path] = "signature-verification-failed:" + type(error).__name__
            return approved, rejected
        for path, pe in metadata.items():
            signature = signatures.get(path, {})
            subject = signature.get("subject", "")
            if (signature.get("status") != "Valid" or
                    not re.search(r"(?:^|,\s*)O=Microsoft Corporation(?:,|$)", subject)):
                rejected[path] = "external-runtime-requires-valid-microsoft-signature"
                continue
            approved[path] = {"component": "microsoft-signed-runtime",
                              "collected_by": "PyInstaller.Analysis", **pe,
                              "signature": {**signature, "source": path.as_posix()}}
    return approved, rejected
