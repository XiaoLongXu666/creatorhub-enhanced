"""Build-only provenance and dependency checks for Windows redistributable DLLs."""
from collections import deque
from pathlib import Path
import os
import re
import sys

from desktop.bundle_paths import posix_path

_VERSION = re.compile(r"\d+(?:\.\d+)+")
_UCRT = re.compile(r"(?:ucrtbase|api-ms-win-(?:crt|core)-[a-z0-9-]+)\.dll")
_VC = re.compile(r"(?:vcruntime|msvcp|msvcr|concrt|vccorlib|vcomp|vcamp)\d+(?:_[a-z0-9_]+)?\.dll")


def _registry_installations(key_name, name_matches):
    """Read machine-installed locations; never trust PATH or WindowsSdkDir overrides."""
    import winreg
    found = set()
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_name, 0, winreg.KEY_READ | view) as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name, value, kind = winreg.EnumValue(key, index)
                    if name_matches(name) and kind in {winreg.REG_SZ, winreg.REG_EXPAND_SZ} and isinstance(value, str):
                        if kind == winreg.REG_EXPAND_SZ:
                            value = winreg.ExpandEnvironmentStrings(value)
                        path = Path(value)
                        if path.is_absolute() and path.is_dir():
                            found.add(path.resolve())
        except OSError:
            continue
    return found


def installed_redist_roots():
    if sys.platform != "win32":
        return {"sdk": [], "vc": []}
    sdk = _registry_installations(r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
                                  lambda name: name.lower().startswith("kitsroot"))
    vc = _registry_installations(r"SOFTWARE\Microsoft\VisualStudio\SxS\VS7",
                                 lambda name: bool(_VERSION.fullmatch(name)))
    # Standard protected installation locations also cover SDKs/VS installations
    # absent from one registry view. Never scan arbitrary environment search paths.
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(name)
        if not value or not Path(value).is_absolute():
            continue
        base = Path(value).resolve()
        for path in (base / "Windows Kits").glob("*"):
            if re.fullmatch(r"\d+(?:\.\d+)*", path.name) and path.is_dir():
                if path.resolve().is_relative_to(base):
                    sdk.add(path.resolve())
        for path in (base / "Microsoft Visual Studio").glob("*/*"):
            if re.fullmatch(r"\d{4}", path.parent.name) and (path / "VC/Redist/MSVC").is_dir():
                if path.resolve().is_relative_to(base):
                    vc.add(path.resolve())
    return {"sdk": sorted(sdk), "vc": sorted(vc)}


def redist_origin(source, roots):
    """Match canonical installation + x64 redistributable layout + DLL family."""
    source = Path(source).resolve()
    name = source.name.lower()
    for root in roots.get("sdk", ()):
        root = Path(root).resolve()
        if not source.is_relative_to(root):
            continue
        parts = tuple(p.lower() for p in source.relative_to(root).parts)
        # SDKs use either Redist/ucrt/... or Redist/<SDK version>/ucrt/...
        if len(parts) == 6 and parts[0] == "redist" and _VERSION.fullmatch(parts[1]):
            parts = (parts[0], *parts[2:])
        if len(parts) == 5 and parts[:-1] == ("redist", "ucrt", "dlls", "x64") and _UCRT.fullmatch(name):
            return "windows-sdk-ucrt"
    for root in roots.get("vc", ()):
        root = Path(root).resolve()
        if not source.is_relative_to(root):
            continue
        parts = tuple(p.lower() for p in source.relative_to(root).parts)
        if len(parts) >= 4 and parts[:3] == ("vc", "redist", "msvc") and _VERSION.fullmatch(parts[3]):
            tail = parts[4:]
            if tail and tail[0] == "onecore":
                tail = tail[1:]
            if (len(tail) == 3 and tail[0] == "x64" and
                    re.fullmatch(r"microsoft\.vc\d+\.(?:crt|openmp|cxxamp)", tail[1]) and _VC.fullmatch(name)):
                return "visual-cpp-runtime"
    return None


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
    # pefile is already a Windows PyInstaller build dependency, never an added
    # application dependency. Read imports/forwarders without loading the DLL.
    import pefile
    pe = pefile.PE(str(source), fast_load=True)
    try:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY[name] for name in (
            "IMAGE_DIRECTORY_ENTRY_IMPORT", "IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT", "IMAGE_DIRECTORY_ENTRY_EXPORT")],
            forwarded_exports_only=True, import_dllnames_only=True)
        imports = set()
        for attribute in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
            for item in getattr(pe, attribute, ()):
                imports.add(item.dll.decode("ascii").lower())
        for symbol in getattr(getattr(pe, "DIRECTORY_ENTRY_EXPORT", None), "symbols", ()):
            if symbol.forwarder:
                imports.add(symbol.forwarder.decode("ascii").split(".", 1)[0].lower() + ".dll")
        return {"machine": pe.FILE_HEADER.Machine, "is_dll": bool(pe.FILE_HEADER.Characteristics & 0x2000),
                "imports": imports}
    finally:
        pe.close()


def approve_redist_dependencies(candidates, trusted_binaries, roots, inspector=None):
    """Approve only AMD64 SDK/VC DLLs reachable from already trusted PE inputs."""
    inspector = inspector or inspect_pe
    approved, rejected, by_name, inspected = {}, {}, {}, {}

    def read(path):
        if path not in inspected:
            inspected[path] = inspector(path)
        return inspected[path]

    for source in sorted({Path(p).resolve() for p in candidates}):
        origin = redist_origin(source, roots)
        if not origin:
            continue
        try:
            pe = read(source)
            if pe["machine"] != 0x8664 or not pe["is_dll"]:
                rejected[source] = "redistributable-must-be-an-amd64-dll"
                continue
        except Exception as error:
            rejected[source] = "invalid-redistributable-pe:" + type(error).__name__
            continue
        by_name.setdefault(source.name.lower(), []).append((source, origin))
        rejected[source] = "no-dependency-from-trusted-runtime"
    if not by_name:
        return approved, rejected
    queue = deque(sorted({Path(p).resolve() for p in trusted_binaries}))
    visited = set()
    while queue:
        parent = queue.popleft()
        if parent in visited:
            continue
        visited.add(parent)
        try:
            dependencies = read(parent)["imports"]
        except Exception:
            # An unreadable seed cannot authorize additional inputs.
            continue
        for name in sorted(dependencies):
            for source, origin in by_name.get(name.lower(), ()):
                if source not in approved:
                    approved[source] = {"component": origin, "required_by": posix_path(parent).as_posix()}
                    rejected.pop(source, None)
                    queue.append(source)
    return approved, rejected
