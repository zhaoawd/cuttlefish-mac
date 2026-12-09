"""一键检查 Mac/Linux 运行环境、预编译原生助手并可选组装直启镜像。"""
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

from desktop_windows import menubar_helper, window_helper
from instance_store import LOCAL, devices, home, register_instance, valid_name
from phone import QEMU, ROOT, disk_directory, persistent_disk
from prepare_phone import prepare

MIN_FREE_BYTES = 10 * 1024 ** 3


def first_line(cmd, timeout=5):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    output = (proc.stdout or proc.stderr or "").strip().splitlines()
    if proc.returncode != 0:
        return None, output[0] if output else f"exit {proc.returncode}"
    return (output[0] if output else ""), None


def check_scrcpy():
    bundled = LOCAL / "tools/scrcpy-macos-aarch64-v5.0.1/scrcpy"
    binary = str(bundled) if bundled.is_file() else shutil.which("scrcpy")
    if not binary:
        return {"ok": False, "path": None, "error": "未找到 scrcpy，请解压官方包至 .local-cf/tools/ 或加入 PATH"}
    version, err = first_line([binary, "--version"])
    if err:
        return {"ok": False, "path": binary, "error": err}
    try:
        help_text = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "path": binary, "version": version, "error": str(exc)}
    missing = [flag for flag in ("--new-display", "--flex-display") if flag not in help_text]
    if missing:
        return {"ok": False, "path": binary, "version": version,
                "error": f"scrcpy 版本过旧，缺少参数：{', '.join(missing)}"}
    return {"ok": True, "path": binary, "version": version, "bundled": binary == str(bundled)}


def check_qemu():
    vm = QEMU / "qemu-system-aarch64"
    img = QEMU / "qemu-img"
    if not vm.is_file() or not img.is_file():
        return {"ok": False, "dir": str(QEMU),
                "error": f"缺少 qemu-system-aarch64 或 qemu-img（当前目录 {QEMU}）"}
    version, err = first_line([str(vm), "--version"])
    if err:
        return {"ok": False, "dir": str(QEMU), "error": err}
    return {"ok": True, "dir": str(QEMU), "version": version}


def check_adb():
    binary = shutil.which("adb")
    if not binary:
        return {"ok": False, "path": None, "error": "PATH 中未找到 adb"}
    version, err = first_line([binary, "version"])
    if err:
        return {"ok": False, "path": binary, "error": err}
    return {"ok": True, "path": binary, "version": version}


def inspect_instances():
    results = []
    for name, (directory, port) in devices().items():
        ready = False
        if directory.is_dir():
            try:
                disks = disk_directory(directory)
                persist, _ = persistent_disk(disks)
                ready = all((disks / f).is_file() for f in (
                    "kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", persist.name
                ))
            except (OSError, ValueError):
                ready = False
        results.append({"name": name, "directory": str(directory), "port": port, "ready": ready})
    return results


def precompile_helpers(check_only=False):
    if sys.platform != "darwin":
        return {"supported": False}
    if not shutil.which("xcrun"):
        return {"supported": True, "ok": False, "error": "缺少 Xcode Command Line Tools (xcrun)"}
    if check_only:
        return {"supported": True, "ok": True, "skipped": True}
    compiled = {}
    for label, builder in (("windowctl", window_helper), ("menubar", menubar_helper)):
        try:
            compiled[label] = str(builder())
        except (OSError, subprocess.SubprocessError) as exc:
            return {"supported": True, "ok": False, "compiled": compiled, "error": f"{label} 编译失败：{exc}"}
    return {"supported": True, "ok": True, "compiled": compiled}


def run_setup(args):
    issues = []
    py_ok = sys.version_info >= (3, 12)
    if not py_ok:
        issues.append(f"Python 版本过低：{platform.python_version()}（需要 >= 3.12）")

    qemu = check_qemu()
    if not qemu["ok"]:
        issues.append(qemu["error"])

    adb = check_adb()
    if not adb["ok"]:
        issues.append(adb["error"])

    scrcpy = check_scrcpy()
    if sys.platform == "darwin" and not scrcpy["ok"]:
        issues.append(scrcpy["error"])

    helpers = precompile_helpers(check_only=args.check_only)
    if helpers.get("supported") and not helpers.get("ok"):
        issues.append(helpers["error"])

    probe_dir = LOCAL if LOCAL.exists() else ROOT
    free_bytes = shutil.disk_usage(probe_dir).free
    disk_ok = free_bytes >= MIN_FREE_BYTES
    if not disk_ok:
        issues.append(f"可用磁盘空间不足 10 GiB（当前 {free_bytes // (1024 ** 3)} GiB）")

    prepared = None
    if args.image is not None:
        if args.check_only:
            raise ValueError("--check-only 不能与 --image 同时使用")
        if args.name and args.dest:
            raise ValueError("--name 与 --dest 只能二选一")
        if not args.name and not args.dest:
            raise ValueError("使用 --image 时须指定 --name（注册为实例）或 --dest（目标目录）")
        archive = args.image.resolve(strict=True)
        aosp = (args.aosp or (LOCAL / "aosp-volume/aosp")).resolve()
        unpacker = (args.unpack_bootimg or (aosp / "system/tools/mkbootimg/unpack_bootimg.py")).resolve()
        qemu_img = (QEMU / "qemu-img").resolve()
        if args.name:
            name = valid_name(args.name)
            root = home()
            dest = root / name
            if name in ("darwin-1", "linux-1") or name in devices() or dest.exists():
                raise ValueError(f"实例已存在：{name}")
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as tmp:
                stage = Path(tmp) / "data"
                prepare(archive, aosp, stage, unpacker, qemu_img, args.sha256)
                port = register_instance(root, stage, name, args.port, time.monotonic() + args.timeout)
            prepared = {"name": name, "directory": str(dest), "serial": f"127.0.0.1:{port}"}
        else:
            dest = args.dest.resolve()
            if dest.exists():
                raise ValueError(f"目标目录已存在：{dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            prepare(archive, aosp, dest, unpacker, qemu_img, args.sha256)
            prepared = {"directory": str(dest)}

    instances = inspect_instances()
    ready_instances = [item["name"] for item in instances if item["ready"]]
    if not ready_instances:
        issues.append("尚未发现已准备好的直启实例，可使用 cfctl setup --image <ZIP> --name <实例名> 组装镜像")

    report = {
        "ready": len(issues) == 0,
        "platform": {"system": sys.platform, "machine": platform.machine(), "python": platform.python_version()},
        "checks": {
            "python": {"ok": py_ok, "version": platform.python_version()},
            "qemu": qemu,
            "adb": adb,
            "scrcpy": scrcpy,
            "helpers": helpers,
            "disk": {"ok": disk_ok, "free_bytes": free_bytes, "path": str(probe_dir)},
        },
        "instances": instances,
        "issues": issues,
    }
    if prepared is not None:
        report["prepared"] = prepared
    if args.strict and not report["ready"]:
        raise RuntimeError("环境检查未通过：" + "；".join(issues))
    return report
