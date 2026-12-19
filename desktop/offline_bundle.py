"""Build-time configuration/manifest validation; no tokens or admin API access."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import shutil

MAX_INSTALLER_BYTES = 512 * 1024 * 1024


def prepare_mall_config(source, destination, version):
    from app.mall.config import MallConfig
    raw = json.loads(Path(source).read_text(encoding="utf-8"))
    if set(raw) != set(MallConfig.__dataclass_fields__):
        raise ValueError("Mall bundle config must contain only the five public fields")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+)?", version):
        raise ValueError("Numeric build version required")
    raw["app_version"] = version
    config = MallConfig(**raw)
    if config.missing() or (config.software_code, config.software_id, config.client_code) != (
        "creatorhub", "f094f71c-e992-45a5-bedd-c7489d34f5f1", "creatorhub-desktop"
    ):
        raise ValueError("Unexpected or incomplete registered software configuration")
    Path(destination).write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def installer_manifest(path, version, commit):
    path = Path(path)
    size = path.stat().st_size
    if not 0 < size <= MAX_INSTALLER_BYTES:
        raise ValueError("Complete installer must be at most 512 MiB")
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Expected a Windows EXE")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(file_name=path.name, version=version, size_bytes=size,
                sha256=digest, source_commit=commit, platform="windows", arch="x64")


def collect_licenses(destination, distribution_names):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    inventory = []
    sources = []
    for dist in (importlib.metadata.distribution(name) for name in sorted(set(distribution_names))):
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", dist.metadata["Name"])
        target = destination / name
        target.mkdir(exist_ok=True)
        (target / "METADATA.txt").write_text(dist.read_text("METADATA") or "", encoding="utf-8")
        sources.append(target / "METADATA.txt")
        copied = []
        for file in dist.files or []:
            if any(token in file.name.lower() for token in ("license", "copying", "notice")):
                source = Path(dist.locate_file(file))
                if source.is_file():
                    dest = target / str(len(copied)) / file.name
                    dest.parent.mkdir(exist_ok=True)
                    shutil.copy2(source, dest)
                    copied.append(dest.relative_to(destination).as_posix())
                    sources.append(dest)
        inventory.append(dict(name=name, version=dist.version, license_files=copied))
    (destination / "inventory.json").write_text(json.dumps(inventory, indent=2), encoding="utf-8")
    return sources + [destination / "inventory.json"]


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("installer")
    p.add_argument("--version", required=True)
    p.add_argument("--commit", required=True)
    args = p.parse_args()
    result = installer_manifest(args.installer, args.version, args.commit)
    output = Path(args.installer).parent
    (output / "installer-manifest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (output / "SHA256.txt").write_text(f"{result['sha256']}  {result['file_name']}\n", encoding="ascii")
