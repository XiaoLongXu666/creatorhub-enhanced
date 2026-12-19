"""Inventory and content-deduplicated Inno input, including failure diagnostics."""
import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath
import sys

if __package__:
    from .bundle_paths import posix_path, relative_resource_path
else:  # Also run directly as `python desktop/bundle_report.py` in Actions.
    from bundle_paths import posix_path, relative_resource_path

MAX_BYTES = 512 * 1024 * 1024


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def component(name):
    name = posix_path(name).as_posix().removeprefix("_internal/")
    if name.startswith("browsers/"):
        return "browser/" + name.split("/")[1]
    if name.startswith("patchright/driver/"):
        return "node" if name.endswith(("/node.exe", "/node")) else "patchright-driver"
    if name.startswith("app/"):
        return "business-assets"
    if name.startswith("desktop/web/"):
        return "desktop-frontend"
    if name.startswith("desktop-guide/"):
        return "user-guide"
    if name.startswith("desktop/CreatorHubUpdater"):
        return "standalone-updater"
    if "licenses/" in name or "license" in name.lower() or "notice" in name.lower():
        return "licenses"
    if name.startswith(("imageio_ffmpeg/", "cv2/", "numpy/", "numpy.libs/")):
        return name.split("/")[0]
    if name.startswith(("python", "base_library", "_tkinter", "_tcl", "_tk_data")):
        return "python-runtime"
    return name.split("/")[0] if "/" in name else "application-and-native-runtime"


def inventory(bundle):
    bundle = Path(bundle)
    files, groups, hashes, forbidden = [], {}, {}, []
    for path in sorted(bundle.rglob("*"), key=lambda p: p.relative_to(bundle).as_posix()) if bundle.exists() else []:
        rel = relative_resource_path(path.relative_to(bundle))
        relative = rel.as_posix()
        if path.is_symlink():
            forbidden.append(relative)
            continue
        if not path.is_file():
            continue
        size, sha = path.stat().st_size, digest(path)
        part = component(relative)
        record = dict(path=relative, bytes=size, sha256=sha, component=part)
        files.append(record)
        groups[part] = groups.get(part, 0) + size
        hashes.setdefault((size, sha), []).append(relative)
        pieces = {p.lower() for p in rel.parts}
        if (pieces & {"tests", "artifacts", "profiles", ".git", "__pycache__", "backups", "logs"} or
            path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".qcow2", ".img", ".vhd", ".vhdx", ".log", ".pyc", ".map", ".pdb"} or
            path.name.lower() in {"config.yaml", ".env", "cookies.json", "storage_state.json"}):
            forbidden.append(relative)
    duplicates = [dict(bytes=size, sha256=sha, paths=paths,
                       saved_uncompressed_bytes=size * (len(paths) - 1))
                  for (size, sha), paths in hashes.items() if len(paths) > 1]
    return dict(files=files, components_bytes=groups, forbidden=forbidden,
                total_bytes=sum(groups.values()),
                unique_content_bytes=sum(size for size, _ in hashes), duplicates=duplicates)


def quote(value):
    # Literal braces must not become Inno constants; app is added separately.
    return str(value).replace('"', '""').replace('{', '{{')


def write_installer_files(bundle, output, report):
    """Same content -> same physical source entry; all original destination paths remain."""
    if report["forbidden"] or not report["files"]:
        raise ValueError("Release contains forbidden inputs or is empty")
    bundle = Path(bundle).resolve()
    canonical, lines = {}, ["; Generated from audited release files. No recursive wildcards."]
    # Measured with the real Windows images: keeping shared browser code close
    # improves solid compression. Only archive order changes, never file bytes.
    cores = ("chrome-headless-shell.exe", "chrome.dll", "msedge_renderer.dll", "msedge.dll")
    def order(item):
        rel = relative_resource_path(item["path"])
        vendor = rel.parts[:2] in (("_internal", "browsers"), ("_internal", "webview2"))
        return (cores.index(rel.name) if vendor and rel.name in cores else len(cores), rel.as_posix())
    for item in sorted(report["files"], key=order):
        rel = relative_resource_path(item["path"])
        source = canonical.setdefault((item["bytes"], item["sha256"]), bundle.joinpath(*rel.parts))
        folder = str(PureWindowsPath(rel.parent))
        dest = "{app}" + ("\\" + quote(folder) if folder != "." else "")
        lines.append(f'Source: "{quote(source)}"; DestDir: "{dest}"; '
                     f'DestName: "{quote(rel.name)}"; Flags: ignoreversion')
    Path(output).write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def write_report(bundle, output, installer=None, webview=None, *, inno=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    report = inventory(bundle)
    report["installer_limit_bytes"] = MAX_BYTES
    for label, path in (("installer", installer), ("webview2_source_archive", webview)):
        path = Path(path) if path else None
        report[label] = (dict(file_name=path.name, bytes=path.stat().st_size, sha256=digest(path))
                         if path and path.is_file() else None)
    report["installer_within_limit"] = (0 < report["installer"]["bytes"] <= MAX_BYTES
                                       if report["installer"] else None)
    # Write diagnostics before enforcing policy or size, even on failure.
    (output / "bundle-size.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rows = ["# 发行包组件体积", "", "以下是实际文件字节数；未生成安装器时不填写最终压缩体积。", "",
            "| 组件 | MiB（未压缩） |", "| --- | ---: |"]
    rows += [f"| {name} | {size / 1024**2:.2f} |" for name, size in
             sorted(report["components_bytes"].items(), key=lambda x: -x[1])]
    rows += ["", f"安装目录：{report['total_bytes'] / 1024**2:.2f} MiB；按内容去重后：{report['unique_content_bytes'] / 1024**2:.2f} MiB。",
             "Inno 对相同内容只压缩一次，安装时恢复所有原始路径，保留有头/无头浏览器行为。"]
    for label in ("webview2_source_archive", "installer"):
        item = report[label]
        rows += ["", f"{label}: " + (f"{item['bytes']} bytes，SHA-256 `{item['sha256']}`" if item else "尚未生成")]
    rows += ["", "WebView2 源 CAB 不放入安装包；仅打包经校验的完整解包内容。",
             "完整排除清单见 analysis-policy.json、release-inputs.json；文件及重复内容明细见 bundle-size.json。"]
    (output / "bundle-size.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
    if inno:
        write_installer_files(bundle, inno, report)
    if report["forbidden"]:
        raise ValueError("Forbidden release files: " + ", ".join(report["forbidden"][:10]))
    if report["installer_within_limit"] is False:
        raise ValueError("Complete installer exceeds 512 MiB; see retained diagnostics")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", default="dist/windows/CreatorHub")
    parser.add_argument("--output", default="artifacts/windows-build-diagnostics")
    parser.add_argument("--installer")
    parser.add_argument("--webview", default="build/windows/WebView2-FixedRuntime-x64.cab")
    parser.add_argument("--inno")
    args = parser.parse_args()
    try:
        write_report(args.bundle, args.output, args.installer, args.webview, inno=args.inno)
    except Exception as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
