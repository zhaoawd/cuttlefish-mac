"""上传缺少的 Release 资产，并保留已有名称对应的内容。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.parse import quote


def upload_assets(tag, paths):
    endpoint = "repos/{owner}/{repo}/releases"
    release_id = subprocess.check_output(
        ["gh", "api", f"{endpoint}/tags/{quote(tag, safe='')}", "--jq", ".id"], text=True
    ).strip()
    pages = json.loads(subprocess.check_output(
        ["gh", "api", f"{endpoint}/{release_id}/assets", "--paginate", "--slurp"], text=True
    ))
    existing = {asset["name"]: asset.get("digest") for page in pages for asset in page}
    pending = []
    for path in paths:
        if path.name not in existing:
            pending.append(str(path))
            continue
        with path.open("rb") as stream:
            digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != existing[path.name]:
            raise ValueError(f"{tag}/{path.name} 的已有摘要与本地文件不符或缺失，请使用新文件名或新标签")
    if pending:
        subprocess.run(["gh", "release", "upload", "--", tag, *pending], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    upload_assets(args.tag, args.paths)
