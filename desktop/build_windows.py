"""Build a self-contained Windows directory; Inno Setup wraps it afterwards."""
from pathlib import Path
import argparse
import subprocess
import sys
import json
import platform
import os
import shutil
from importlib.metadata import version as package_version

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from preview.build_preview import build_guide


def run_logged(command, log_file):
    """Keep the complete PyInstaller log, including failures before the audit."""
    with Path(log_file).open("w", encoding="utf-8") as log:
        with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace") as process:
            for line in process.stdout:
                log.write(line)
                log.flush()
                print(line, end="", flush=True)
            returncode = process.wait()
    if returncode:
        raise subprocess.CalledProcessError(returncode, command)


def copy_verified_webview(staging, destination):
    """Copy exactly the manifest produced from the pinned Microsoft archive."""
    from desktop.bundle_paths import relative_resource_path
    from desktop.bundle_report import digest
    spec = json.loads((ROOT / "desktop/webview2-fixed.public.json").read_text(encoding="utf-8"))
    manifest = json.loads((staging / "webview2-runtime.json").read_text(encoding="utf-8-sig"))
    if any(manifest.get(key) != spec[key] for key in ("version", "sha256", "architecture")):
        raise ValueError("WebView2 manifest does not match the pinned distribution")
    source = staging / "webview2"
    records = [(relative_resource_path(row["path"]), row) for row in manifest["files"]]
    actual = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}
    if actual != {path.as_posix() for path, _ in records} or any(p.is_symlink() for p in source.rglob("*")):
        raise ValueError("WebView2 directory differs from the verified file manifest")
    for relative, record in records:
        path = source.joinpath(*relative.parts)
        if path.stat().st_size != record["size_bytes"] or digest(path) != record["sha256"]:
            raise ValueError(f"WebView2 file changed after verification: {relative}")
    if not (source / "msedgewebview2.exe").is_file():
        raise ValueError("Complete WebView2 runtime is missing")
    shutil.copytree(source, destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="0.2.5")
    parser.add_argument("--dist-dir", default="dist/windows", help="Repository-local output directory")
    parser.add_argument("--analysis-only", action="store_true",
                        help="Run the real application Analysis and resource audit, without a full installer")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Windows executable builds must run on Windows.")
    if platform.machine().lower() not in {"amd64", "x86_64"}:
        raise SystemExit("Windows x64 build host required")
    import re
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+)?", args.version):
        raise SystemExit("Version must be numeric: 1.2.3 or 1.2.3.4")
    staging = ROOT / "build" / "windows"
    staging.mkdir(parents=True, exist_ok=True)
    from desktop.offline_bundle import prepare_mall_config, collect_licenses
    from desktop.bundle_policy import (repository_resources, runtime_distributions, driver_data,
                                       browser_directories, DEVELOPMENT_MODULES)
    from desktop.bundle_report import write_report
    from desktop.bundle_paths import relative_resource_path
    reports = ROOT / "artifacts/windows-build-diagnostics"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "preflight.json").unlink(missing_ok=True)
    prepare_mall_config(ROOT / "desktop/mall-client.public.json", staging / "mall-client.json", args.version)
    browsers = staging / "browsers"
    runtime = runtime_distributions((ROOT / "requirements.txt").read_text().splitlines() + ["pystray", "pywebview"])
    license_files = collect_licenses(staging / "third-party-licenses", [*runtime, "pyinstaller"])
    dist_root = (ROOT / args.dist_dir).resolve()
    output = (dist_root / "CreatorHub").resolve()
    if not output.is_relative_to(ROOT.resolve()):
        raise SystemExit("Build output must remain inside the repository")
    from desktop.ui import brand_image
    brand_image(256).save(staging / "CreatorHub.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])
    build_guide(staging / "desktop-guide")
    (staging / "desktop-version.txt").write_text(args.version, encoding="utf-8")
    (staging / "build-runtime.json").write_text(json.dumps({
        "python": platform.python_version(), "architecture": platform.machine(),
        "pyinstaller": package_version("pyinstaller"), "update_protocol": 1,
    }, sort_keys=True), encoding="utf-8")
    # Independent updater survives replacement of the main onedir bundle.
    helper_dir = staging / "updater"
    run_logged([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed", "--log-level", "DEBUG",
                    "--name", "CreatorHubUpdater", "--paths", str(ROOT), "--distpath", str(helper_dir),
                    "--workpath", str(staging / "updater-work"), "--specpath", str(staging),
                    *(arg for module in DEVELOPMENT_MODULES for arg in ("--exclude-module", module)),
                    str(ROOT / "desktop" / "update_helper.py")], reports / "pyinstaller-updater.log")
    helper = helper_dir / "CreatorHubUpdater.exe"
    subprocess.run([str(helper), "--self-test"], check=True, timeout=30,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    # Business resources are named individually; never collect app/repository data recursively.
    inputs = repository_resources(ROOT) + driver_data()
    for file in license_files:
        inputs.append((file, "third-party-licenses/" + file.relative_to(staging / "third-party-licenses").as_posix()))
    from preview.build_preview import GUIDE_IMAGES
    guide_files = ["index.html", "guide.css", "chaoshu-tokens.css",
                   *("images/" + name for name in GUIDE_IMAGES),
                   *(name + "/index.html" for name in ("douyin", "xhs", "kuaishou", "shipinhao"))]
    inputs += [(staging / "desktop-guide" / name, "desktop-guide/" + name) for name in guide_files]
    # crypto-js is the sole Node application dependency; omit README/docs/tests.
    node_module = ROOT / "node_modules/crypto-js"
    inputs += [(file, "node_modules/crypto-js/" + file.name) for file in sorted(node_module.iterdir())
               if file.is_file() and (file.suffix == ".js" or file.name in {"package.json", "LICENSE"})]
    inputs += [(helper, "desktop/CreatorHubUpdater.exe"),
               (staging / "mall-client.json", "mall-client.json"),
               (staging / "desktop-version.txt", "desktop-version.txt"),
               (staging / "build-runtime.json", "build-runtime.json")]
    inputs = [(source, relative_resource_path(dest).as_posix()) for source, dest in inputs]
    if any(not source.is_file() or source.is_symlink() for source, _ in inputs):
        raise SystemExit("Missing or non-regular whitelist input")
    resource_file = staging / "release-resources.json"
    resource_file.write_text(json.dumps([(str(src), dest) for src, dest in inputs]), encoding="utf-8")
    from desktop.bundle_policy import EXCLUDED_ROOTS
    (reports / "release-inputs.json").write_text(json.dumps({
        "included": [{"destination": dest, "bytes": src.stat().st_size} for src, dest in inputs],
        "excluded_repository_roots": list(EXCLUDED_ROOTS),
        "excluded_python_modules": list(DEVELOPMENT_MODULES),
        "excluded_patterns": ["*.db", "*.sqlite*", "*.qcow2", "*.img", "*.vhd*", "*.log", ".env*", "*.map", "*.pdb"],
        "not_copied": ["development mall-client.json", "config.yaml", "root preview HTML", "test manuals/reports", "historical installers", "browser cache revisions other than the pinned runtime"],
    }, indent=2), encoding="utf-8")
    spec = staging / "CreatorHub.spec"
    spec.write_text(f"""
from pathlib import Path, PurePosixPath
import sys, json
root = Path({str(ROOT)!r})
sys.path.insert(0, str(root))
from PyInstaller.utils.hooks import collect_submodules, collect_dynamic_libs
from desktop.bundle_policy import audit_analysis, DEVELOPMENT_MODULES, DEVELOPMENT_PARTS
inputs = json.loads(Path({str(resource_file)!r}).read_text(encoding='utf-8'))
hidden = ['pystray._win32', 'clr']
for package in ('app', 'uvicorn', 'xhshow', 'curl_cffi', 'imageio_ffmpeg', 'jwt', 'filelock', 'webview', 'clr_loader', 'pythonnet'):
    hidden += collect_submodules(package, filter=lambda name: not set(name.split('.')) & DEVELOPMENT_PARTS and
        (not name.startswith('webview.platforms.') or name.rsplit('.', 1)[-1] in ('winforms', 'edgechromium', 'mshtml')))
a = Analysis([str(root / 'desktop/launcher.py')], pathex=[str(root)],
    binaries=collect_dynamic_libs('curl_cffi'),
    datas=[(src, PurePosixPath(dest).parent.as_posix()) for src, dest in inputs],
    hiddenimports=hidden, hookspath=[str(root / 'desktop/hooks')],
    excludes=list(DEVELOPMENT_MODULES))
Path({str(reports / 'native-inputs.json')!r}).write_text(json.dumps([
    {{'destination': dest.replace('\\\\', '/'), 'source': Path(src).as_posix(), 'type': kind}}
    for dest, src, kind in a.binaries], indent=2), encoding='utf-8')
audit_analysis(a, root, inputs, Path({str(reports)!r}))
if not {args.analysis_only!r}:
    pyz = PYZ(a.pure)
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='CreatorHub',
              console=False, strip=False, upx=False, icon={str(staging / 'CreatorHub.ico')!r})
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='CreatorHub')
""", encoding="utf-8")
    run_logged([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "DEBUG",
                "--distpath", str(dist_root), "--workpath", str(staging / "work"), str(spec)],
               reports / "pyinstaller-application.log")
    if args.analysis_only:
        (reports / "preflight.json").write_text(json.dumps({
            "version": args.version, "analysis_and_audit": "passed",
            "full_installer_built": False,
        }, indent=2), encoding="utf-8")
        print("Application dependency analysis and resource audit passed; installer not built.")
        return
    # Download the large browser payload only after dependency analysis succeeds.
    subprocess.run([sys.executable, "-m", "patchright", "install", "chromium"],
                   env={**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(browsers)}, check=True)
    if not list(browsers.glob("chromium-*/chrome-win*/chrome.exe")):
        raise SystemExit("Complete Windows Chromium runtime is missing")
    from importlib.util import find_spec
    descriptors = Path(find_spec("patchright").origin).parent / "driver/package/browsers.json"
    # The two browser executables have different headless/headed behavior. Keep
    # both; identical runtime contents are merged by the generated Inno manifest.
    for directory in browser_directories(browsers, descriptors):
        shutil.copytree(directory, output / "_internal/browsers" / directory.name,
                        dirs_exist_ok=True, ignore=shutil.ignore_patterns(".links", "*.pdb", "*.zip"))
    copy_verified_webview(staging, output / "_internal/webview2")
    write_report(output, reports, webview=staging / "WebView2-FixedRuntime-x64.cab",
                 inno=staging / "installer-files.iss")
    print("Built:", output / "CreatorHub.exe")


if __name__ == "__main__":
    main()
