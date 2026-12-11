#!/usr/bin/env python3
"""将 AOSP 镜像组装工具（external/avb 与 system/tools/mkbootimg）打包为微型 tar.gz 镜像分发包。"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tarfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cf_paths import data_home  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_aosp_tools(aosp_dir: Path, output: Path, *, tag: str, repos: list[dict]):
    aosp_dir = aosp_dir.resolve()
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    for entry in repos:
        target = aosp_dir / entry["rel"] / entry["marker"]
        if not target.is_file():
            raise FileNotFoundError(f"缺少 AOSP 组装工具：{target}")

    part = output.with_name(output.name + ".tmp")
    included = []
    try:
        with tarfile.open(part, "w:gz") as tar:
            for entry in repos:
                base = aosp_dir / entry["rel"]
                for path in sorted(base.rglob("*")):
                    rel_parts = path.relative_to(base).parts
                    if ".git" in rel_parts or "__pycache__" in rel_parts:
                        continue
                    arcname = str(Path(entry["rel"]) / path.relative_to(base))
                    tar.add(path, arcname=arcname, recursive=False)
                    if path.is_file():
                        included.append(arcname)
        part.replace(output)
    finally:
        part.unlink(missing_ok=True)

    manifest = {
        "tag": tag,
        "filename": output.name,
        "sha256": sha256_file(output),
        "bytes": output.stat().st_size,
        "files_count": len(included),
    }
    manifest_path = output.with_suffix(output.suffix + ".json")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest, manifest_path


def main():
    dist = json.loads((ROOT / "manifests/dist.json").read_text(encoding="utf-8"))
    tools_meta = dist["aosp_tools"]
    default_aosp = data_home(root=ROOT) / "aosp-volume/aosp"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--aosp", type=Path, default=default_aosp, help="AOSP 组装工具根目录")
    parser.add_argument("--out", type=Path, default=Path(tools_meta["archive_filename"]), help="输出 tar.gz 路径")
    args = parser.parse_args()
    manifest, manifest_path = package_aosp_tools(
        args.aosp, args.out, tag=tools_meta["tag"], repos=tools_meta["repos"]
    )
    print(json.dumps({"manifest": manifest, "manifest_path": str(manifest_path)}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
