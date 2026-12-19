"""Release-only inputs. Never copy a repository, environment or browser cache wholesale."""
from pathlib import Path
from importlib import metadata
import json
import os
import sysconfig

from desktop.bundle_paths import posix_path, relative_resource_path
from desktop.windows_runtime_policy import approve_collected_runtimes, system_binary_origin

APP_ASSETS = (
    "appearance.js", "mall.js", "workbench-licenses.txt", "appearance.css",
    "chaoshu-tokens.css", "workbench.js", "workbench.css", "app.js",
    "workspace-ui.js", "index.html", "workbench.js.LEGAL.txt", "engine-settings.js",
    "submissions.js", "login-view.js", "tiktok-login-scroll.js", "douyin-earth.webp",
    "interactions.js", "chaoshu.css",
)
DESKTOP_ASSETS = ("app.css", "THIRD-PARTY-NOTICES.txt", "icons.svg",
                  "app.js.LEGAL.txt", "index.html", "app.js")
BUSINESS_DATA = ("app/browser/xhs_native_envelope.js",
                 "app/platforms/xhs/static/xhs_rap.js",
                 "app/platforms/xhs/static/xhs_main_260411.js",
                 "app/platforms/xhs/static/xhs_creator_260411.js")
EXCLUDED_ROOTS = ("artifacts", "tests", "docs", "preview", "frontend", ".git",
                  ".venv", "profiles", "data", "logs", "backups", ".aws")
DEVELOPMENT_MODULES = ("pytest", "_pytest", "IPython", "notebook", "jupyter",
                       "matplotlib", "pandas", "scipy", "torch", "tensorflow",
                       "playwright", "cloakbrowser", "PyQt5", "PyQt6", "PySide2",
                       "PySide6", "gi", "wx", "tests", "unittest.test",
                       "numpy.tests", "numpy.testing", "numpy.f2py", "numpy.distutils", "cv2.tests",
                       "PyInstaller", "altgraph", "setuptools", "pkg_resources", "_distutils_hack",
                       "httpx._main", "pygments", "cffi.ffiplatform", "cffi.recompiler",
                       "cffi.verifier", "cffi.vengine_cpy", "cffi.vengine_gen", "cffi._shimmed_dist_utils")
DEVELOPMENT_PARTS = {"tests", "test", "__pycache__", ".pytest_cache", ".git",
                     "examples", "docs", "doc", "__tests__", "testdata", "__pyinstaller", "_pyinstaller"}


def repository_resources(root):
    names = ["config.example.yaml", *BUSINESS_DATA,
             *("app/web/" + name for name in APP_ASSETS),
             *("desktop/web/" + name for name in DESKTOP_ASSETS),
             "desktop/licenses/CreatorHub-LICENSE.upstream.txt",
             "desktop/languages/ChineseSimplified-LICENSE.txt"]
    result = []
    for name in names:
        source = root / name
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"Missing/non-regular release asset: {name}")
        destination = ("desktop/licenses/ChineseSimplified-LICENSE.txt"
                       if name == "desktop/languages/ChineseSimplified-LICENSE.txt" else name)
        result.append((source, relative_resource_path(destination).as_posix()))
    return result


def runtime_distributions(requirements):
    """Installed runtime requirement closure, respecting Windows markers and extras."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    pending = [Requirement(line.split("#", 1)[0].strip()) for line in requirements
               if line.split("#", 1)[0].strip()]
    seen, distributions = set(), {}
    while pending:
        req = pending.pop()
        if req.marker and not req.marker.evaluate():
            continue
        name = canonicalize_name(req.name)
        key = (name, tuple(sorted(req.extras)))
        if key in seen:
            continue
        seen.add(key)
        dist = metadata.distribution(name)
        distributions[name] = dist
        for value in dist.requires or []:
            child = Requirement(value)
            if not child.marker or any(child.marker.evaluate({"extra": extra})
                                       for extra in ("", *req.extras)):
                child.marker = None  # Already evaluated against the parent's extras.
                pending.append(child)
    return distributions


def driver_data():
    """Only wheel-owned Patchright runtime data, with a single vendor Node."""
    dist = metadata.distribution("patchright")
    selected = []
    for file in dist.files or []:
        rel = posix_path(file)
        if rel.parts[:2] != ("patchright", "driver"):
            continue
        parts = set(rel.parts)
        license_file = any(x in rel.name.lower() for x in ("license", "notice"))
        runtime = (rel.name in {"node.exe", "node"} or
                   ("package" in parts and rel.suffix in {".js", ".json", ".exe", ".dll",
                                                          ".wasm", ".png", ".css", ".html", ".svg"}))
        if (license_file or runtime) and not (parts & DEVELOPMENT_PARTS) and not (
            parts & {"vite", "tools"}):
            source = Path(dist.locate_file(file))
            if source.is_file():
                selected.append((source, relative_resource_path(rel).as_posix()))
    return selected


def browser_directories(cache, descriptors):
    """Retain exactly the revisions required by this Patchright, not old cache entries."""
    descriptors = json.loads(Path(descriptors).read_text())
    result = []
    for item in descriptors["browsers"]:
        if item["name"] not in {"chromium", "chromium-headless-shell", "ffmpeg", "winldd"}:
            continue
        directory = Path(cache) / f"{item['name'].replace('-', '_')}-{item['revision']}"
        if not directory.is_dir():
            raise ValueError(f"Missing offline browser dependency: {directory.name}")
        result.append(directory)
    return result


def excluded_resource(path):
    path = posix_path(path)
    return (bool(set(p.lower() for p in path.parts) & DEVELOPMENT_PARTS) or
            path.suffix.lower() in {".pyc", ".pyo", ".map", ".pdb", ".db", ".sqlite",
                                   ".sqlite3", ".qcow2", ".img", ".vhd", ".vhdx", ".log"} or
            path.name.lower().startswith(("test_", ".env")))


def audit_analysis(analysis, root, resource_inputs, reports):
    """Gate auto-hook output against installed runtime wheels/stdlib and explicit data.

    Unneeded data is omitted with an audit trail. Unexpected Python/native code
    fails the build rather than silently removing a potentially required module.
    """
    root = Path(root).resolve()
    reports = Path(reports)
    reports.mkdir(parents=True, exist_ok=True)
    runtime = runtime_distributions((root / "requirements.txt").read_text().splitlines() +
                                    ["pystray", "pywebview"])
    wheel_files = {}
    for name, dist in runtime.items():
        for file in dist.files or []:
            wheel_files[Path(dist.locate_file(file)).resolve()] = name
    explicit = {Path(source).resolve() for source, _ in resource_inputs}
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    prefix = Path(sysconfig.get_config_var("installed_base")).resolve()
    winroot = Path(os.environ.get("SystemRoot", "C:/Windows")).resolve()
    import PyInstaller
    loader = Path(PyInstaller.__file__).resolve().parent / "loader"
    generated_stdlib = (Path(analysis.tocfilename).parent / "base_library.zip").resolve() if getattr(
        analysis, "tocfilename", None) else None
    rejected, included, pending_binaries = [], [], []
    for kind in ("pure", "binaries", "datas"):
        accepted = []
        for entry in getattr(analysis, kind):
            dest, source, _ = entry
            destination = str(dest) if kind == "pure" else posix_path(dest).as_posix()
            if kind == "pure" and source in {None, "", "-"}:
                accepted.append(entry)
                included.append({"path": destination, "component": "python-namespace", "bytes": 0, "kind": kind})
                continue
            path = Path(source).resolve()
            distribution = wheel_files.get(path)
            component = None
            if path in explicit:
                component = "explicit-resource"
            elif kind == "datas" and destination == "base_library.zip" and path == generated_stdlib:
                component = "generated-python-stdlib"
            elif path.is_relative_to(root / "app") and kind == "pure":
                component = "business-python"
            elif path.is_relative_to(root / "desktop") and kind == "pure":
                if path.name not in {"build_windows.py", "bundle_paths.py", "bundle_policy.py", "bundle_report.py",
                                     "windows_runtime_policy.py",
                                     "offline_bundle.py", "release.py", "smoke_windows.py",
                                     "smoke_update_windows.py"}:
                    component = "desktop-python"
            elif distribution and not excluded_resource(destination if kind == "datas" else path.parent):
                component = distribution
            elif path.is_relative_to(loader):
                component = "pyinstaller-runtime-support"
            elif kind == "binaries":
                component = system_binary_origin(path, prefix, winroot)
            elif ((path.is_relative_to(stdlib) and "site-packages" not in {p.lower() for p in path.parts}) or
                  path.is_relative_to(prefix / "DLLs") or path.parent == prefix or
                  path.is_relative_to(prefix / "tcl")):
                component = "python-system-runtime"
            # Extra Patchright hook data must also pass the explicit driver list.
            if kind == "datas" and distribution == "patchright" and path not in explicit:
                component = None
            if kind == "datas" and excluded_resource(destination) and path not in explicit:
                component = None
            record = {"path": destination, "source": path.as_posix(), "component": component,
                      "bytes": path.stat().st_size if path.is_file() else 0, "kind": kind}
            if component:
                accepted.append(entry)
                included.append(record)
            else:
                rejected.append({**record, "reason": "outside-release-allowlist"})
                if kind == "binaries":
                    pending_binaries.append((entry, path, rejected[-1]))
        setattr(analysis, kind, accepted)
    # Analysis has already resolved native dependencies using PyInstaller's
    # Windows resolver. Authenticate external redistributables by publisher,
    # without duplicating that resolver or assuming an SDK installation layout.
    # An undeclared repository file can never use this external-runtime rule.
    approved, reasons = approve_collected_runtimes(
        [entry for entry, path, _ in pending_binaries
         if not path.is_relative_to(root) and not excluded_resource(path)
         and not excluded_resource(entry[0])], reports)
    for entry, source, record in pending_binaries:
        if source in approved:
            rejected.remove(record)
            record.pop("reason", None)
            record.update(approved[source])
            included.append(record)
            analysis.binaries.append(entry)
        elif source in reasons:
            record["reason"] = reasons[source]
    errors = [record["path"] for record in rejected if record["kind"] != "datas"]
    (reports / "analysis-policy.json").write_text(json.dumps({
        "runtime_distributions": sorted(runtime), "included": included,
        "excluded": rejected, "errors": errors,
        "excluded_repository_roots": list(EXCLUDED_ROOTS),
        "native_dependency_collector": "PyInstaller.Analysis",
    }, indent=2), encoding="utf-8")
    if errors:
        raise ValueError("Unexpected runtime code outside whitelist: " + ", ".join(errors[:12]))
