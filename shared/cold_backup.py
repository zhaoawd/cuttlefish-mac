"""导出已关机的 Linux CVD，并将备份校验、解包到新的数据目录。"""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cvd_host import CvdHost, detect_instance_num


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def export(run, dest):
    run = run.resolve(strict=True)
    dest = dest.resolve()
    if dest.is_relative_to(run) or dest.exists():
        raise ValueError("备份需要运行目录以外的新目录")
    if not (run / "cuttlefish/assembly/cuttlefish_config.json").is_file():
        raise ValueError("缺少已组装的实例配置")
    num = detect_instance_num(run)
    host = CvdHost(run, num)
    from cfctl import Device
    with ExitStack() as stack:
        for guard in (run / ".cfctl-control.lock", run / ".cf-shared/gateway.lock"):
            guard.parent.mkdir(exist_ok=True, mode=0o700)
            stream = stack.enter_context(guard.open("a"))
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        probe = Device.__new__(Device)
        probe.deadline = time.monotonic() + 20
        state = host.processes(probe)
        if state["host_running"] or state["conflict"] or state["owns_port"]:
            raise ValueError("关机备份要求独占且已停止的实例")
        with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
            result = Path(temp) / "backup"
            result.mkdir(mode=0o700)
            names, links = [], {}
            excluded = {".cf-shared", ".cfctl-control.lock", f"cuttlefish/instances/{host.cvd_id}/logs"}
            for parent, dirs, files in os.walk(run):
                for name in dirs[:] + files:
                    p = Path(parent) / name
                    rel = str(p.relative_to(run))
                    if rel in excluded:
                        if name in dirs:
                            dirs.remove(name)
                        continue
                    if p.is_symlink():
                        target = Path(os.path.normpath(p.parent / os.readlink(p)))
                        if target.is_relative_to(run):
                            links[rel] = os.path.relpath(target, p.parent)
                        elif not str(target).startswith(f"/tmp/cf_env_{os.getuid()}/"):
                            raise ValueError(f"意外的外部链接 {rel}")
                    elif p.is_file() or p.is_dir():
                        names.append(os.fsencode(rel))
            archive = result / "disk.tar.zst"
            gnu_tar = shutil.which("gtar") or "tar"
            subprocess.run([gnu_tar, "--sparse", "--hard-dereference", "--use-compress-program=zstd -T2 -3",
                            "-cf", archive, "-C", run, "--no-recursion", "--null", "-T", "-"],
                           input=b"\0".join(names) + b"\0", check=True)
            manifest = {"version": 1, "run": str(run), "instance_num": num,
                        "sha256": digest(archive), "links": links}
            (result / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
            if dest.exists():
                raise FileExistsError(dest)
            result.rename(dest)
    print(dest / "manifest.json")


def safe_relative(name):
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ValueError(f"无效的归档路径 {name}")
    return p


def restore(backup, dest):
    dest = dest.resolve()
    if dest.exists():
        raise FileExistsError(dest)
    archive = backup / "disk.tar.zst"
    manifest = json.loads((backup / "manifest.json").read_text())
    if manifest["version"] != 1 or digest(archive) != manifest["sha256"]:
        raise ValueError("备份版本或归档校验值不符")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        data = Path(temp) / "data"
        data.mkdir(mode=0o700)
        with subprocess.Popen(["zstd", "-dc", archive], stdout=subprocess.PIPE) as proc:
            try:
                with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                    for member in tar:
                        safe_relative(member.name)
                        if not (member.isfile() or member.isdir()):
                            raise ValueError("归档含有非普通文件或目录")
                        tar.extract(member, data, filter="data")
                # tar 逻辑结束标记之后仍可能有填充块。
                while proc.stdout.read(1 << 20):
                    pass
            finally:
                proc.stdout.close()
            if proc.wait():
                raise ValueError("归档解压失败")
        for name, target in manifest["links"].items():
            p = data / safe_relative(name)
            if Path(target).is_absolute() or not (p.parent / target).resolve().is_relative_to(data):
                raise ValueError(f"备份链接越界 {name}")
            p.symlink_to(target)
        if dest.exists():
            raise FileExistsError(dest)
        data.rename(dest)
    print(f"已恢复到 {dest}。启动时将此卷挂载于 {manifest['run']}。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    for mode in ("export", "restore"):
        sub = modes.add_parser(mode)
        sub.add_argument("source", type=Path)
        sub.add_argument("destination", type=Path)
        sub.add_argument("--report", type=Path, help="记录本次操作耗时、归档大小和结果，使用新的报告路径")
    opt = parser.parse_args()
    operation = export if opt.action == "export" else restore
    if opt.report is None:
        operation(opt.source, opt.destination)
    else:
        report_path = opt.report.resolve()
        if any(report_path.is_relative_to(path.resolve()) for path in (opt.source, opt.destination)):
            parser.error("报告需要位于源目录和目标目录以外")
        with report_path.open("x", encoding="utf-8") as stream:
            started = time.monotonic()
            result = {"action": opt.action, "ok": False}
            try:
                operation(opt.source, opt.destination)
                backup = opt.destination if opt.action == "export" else opt.source
                result.update(ok=True, archive_bytes=(backup / "disk.tar.zst").stat().st_size)
            except Exception as exc:
                result["error"] = str(exc)
                raise
            finally:
                result["elapsed_seconds"] = time.monotonic() - started
                json.dump(result, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
