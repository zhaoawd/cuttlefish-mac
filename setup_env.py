"""一键检查 Mac/Linux 运行环境、引导或自动安装 Homebrew 依赖、生成 Cuttlefish.app 并可选组装直启镜像。"""
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from desktop_windows import (
    MENUBAR_APP_NAME,
    find_binary,
    install_menubar_app,
    menubar_app,
    window_helper,
)
from instance_store import LOCAL, devices, home, register_instance, valid_name
from phone import QEMU, ROOT, disk_directory, persistent_disk
from prepare_phone import prepare

MIN_FREE_BYTES = 10 * 1024 ** 3
BREW_INSTALL_URL = "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"
SCRCPY_RELEASE_URL = "https://github.com/Genymobile/scrcpy/blob/v5.0.1/doc/macos.md"


def first_line(cmd, timeout=5):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    output = (proc.stdout or proc.stderr or "").strip().splitlines()
    if proc.returncode != 0:
        return None, output[0] if output else f"exit {proc.returncode}"
    return (output[0] if output else ""), None


def check_brew():
    if sys.platform != "darwin":
        return {"supported": False}
    binary = find_binary("brew")
    if not binary:
        return {
            "supported": True,
            "ok": False,
            "path": None,
            "error": "未找到 Homebrew (brew)",
            "hint": f'/bin/bash -c "$(curl -fsSL {BREW_INSTALL_URL})"',
        }
    version, err = first_line([binary, "--version"])
    if err:
        return {"supported": True, "ok": False, "path": binary, "error": err}
    return {"supported": True, "ok": True, "path": binary, "version": version}


def check_scrcpy():
    bundled = LOCAL / "tools/scrcpy-macos-aarch64-v5.0.1/scrcpy"
    binary = str(bundled) if bundled.is_file() else find_binary("scrcpy")
    if not binary:
        result = {
            "ok": False,
            "path": None,
            "error": "未找到 scrcpy，请通过 Homebrew 安装或解压官方包至 .local-cf/tools/",
        }
        if sys.platform == "darwin":
            result["brew_cmd"] = ["brew", "install", "scrcpy"]
            result["hint"] = f"brew install scrcpy（或下载官方 Apple Silicon 包：{SCRCPY_RELEASE_URL}）"
        return result
    version, err = first_line([binary, "--version"])
    if err:
        return {"ok": False, "path": binary, "error": err}
    try:
        help_text = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "path": binary, "version": version, "error": str(exc)}
    missing = [flag for flag in ("--new-display", "--flex-display") if flag not in help_text]
    is_bundled = binary == str(bundled)
    if missing:
        result = {
            "ok": False,
            "path": binary,
            "version": version,
            "bundled": is_bundled,
            "outdated": True,
            "error": f"scrcpy 版本过旧，缺少参数：{', '.join(missing)}",
        }
        if sys.platform == "darwin":
            if not is_bundled:
                result["brew_cmd"] = ["brew", "upgrade", "scrcpy"]
            result["hint"] = f"brew upgrade scrcpy（或解压官方 Apple Silicon 5.0.1 包至 .local-cf/tools/：{SCRCPY_RELEASE_URL}）"
        return result
    return {"ok": True, "path": binary, "version": version, "bundled": is_bundled}


def check_qemu():
    vm = QEMU / "qemu-system-aarch64"
    img = QEMU / "qemu-img"
    if not vm.is_file() or not img.is_file():
        return {
            "ok": False,
            "dir": str(QEMU),
            "error": f"缺少 qemu-system-aarch64 或 qemu-img（当前目录 {QEMU}）",
            "hint": "按 README 构建 Meta QEMU 9.2.3 至 .local-cf/qemu-install，或设置 QEMU_BINARY_DIR",
        }
    version, err = first_line([str(vm), "--version"])
    if err:
        return {"ok": False, "dir": str(QEMU), "error": err}
    return {"ok": True, "dir": str(QEMU), "version": version}


def check_adb():
    binary = find_binary("adb")
    if not binary:
        result = {"ok": False, "path": None, "error": "PATH 中未找到 adb"}
        if sys.platform == "darwin":
            result["brew_cmd"] = ["brew", "install", "--cask", "android-platform-tools"]
            result["hint"] = "brew install --cask android-platform-tools"
        return result
    version, err = first_line([binary, "version"])
    if err:
        return {"ok": False, "path": binary, "error": err}
    return {"ok": True, "path": binary, "version": version}


def check_lz4():
    binary = find_binary("lz4")
    if not binary:
        result = {"ok": False, "path": None, "error": "PATH 中未找到 lz4（组装设备镜像必需）"}
        if sys.platform == "darwin":
            result["brew_cmd"] = ["brew", "install", "lz4"]
            result["hint"] = "brew install lz4"
        return result
    version, err = first_line([binary, "--version"])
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


def _choose_app_device(args, instances):
    if getattr(args, "name", None):
        return args.name
    if getattr(args, "device", None):
        return args.device
    for item in instances:
        if item["ready"]:
            return item["name"]
    return None


def precompile_helpers(check_only=False, device_name=None, install_app=False, app_dir=None):
    if sys.platform != "darwin":
        return {"supported": False}
    if not shutil.which("xcrun"):
        return {
            "supported": True,
            "ok": False,
            "error": "缺少 Xcode Command Line Tools (xcrun)",
            "hint": "xcode-select --install",
        }
    default_app = LOCAL / "tools" / f"{MENUBAR_APP_NAME}.app"
    if check_only:
        info = {"supported": True, "ok": True, "skipped": True}
        if default_app.is_dir():
            info["menubar_app"] = str(default_app)
        return info
    compiled = {}
    try:
        compiled["windowctl"] = str(window_helper())
    except (OSError, subprocess.SubprocessError) as exc:
        return {"supported": True, "ok": False, "compiled": compiled, "error": f"windowctl 编译失败：{exc}"}
    try:
        app_path = menubar_app(device_name=device_name)
        compiled["menubar_app"] = str(app_path)
        compiled["menubar"] = str(app_path / "Contents/MacOS" / MENUBAR_APP_NAME)
        if install_app:
            installed = install_menubar_app(app_dir=app_dir, device_name=device_name)
            compiled["installed_app"] = str(installed)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"supported": True, "ok": False, "compiled": compiled, "error": f"Cuttlefish.app 生成失败：{exc}"}
    return {"supported": True, "ok": True, "compiled": compiled}


def install_missing_deps(brew, adb, scrcpy, lz4):
    if sys.platform != "darwin":
        raise ValueError("--install-deps 仅支持 macOS（通过 Homebrew 安装依赖）")
    if not brew.get("ok"):
        raise RuntimeError(f"无法自动安装依赖：{brew.get('error', '未找到 Homebrew')}。请先执行：{brew.get('hint', '')}")
    brew_bin = brew["path"]
    plan = []
    for name, check in (("adb", adb), ("scrcpy", scrcpy), ("lz4", lz4)):
        if check.get("ok"):
            continue
        brew_cmd = check.get("brew_cmd")
        if brew_cmd:
            plan.append((name, [brew_bin, *brew_cmd[1:]]))
    results = []
    for name, cmd in plan:
        print(f"[setup] 正在安装 {name}: {shlex.join(cmd)}", file=sys.stderr, flush=True)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            results.append({"dependency": name, "command": cmd, "ok": False, "error": str(exc)})
            continue
        entry = {"dependency": name, "command": cmd, "ok": proc.returncode == 0}
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            entry["error"] = tail[-1] if tail else f"exit {proc.returncode}"
        results.append(entry)
    return results


def _build_remediations(brew, checks, ready_instances, image_requested):
    remediations = []
    if brew.get("supported") and not brew.get("ok"):
        remediations.append({
            "check": "brew",
            "error": brew["error"],
            "command": brew.get("hint", ""),
            "auto_installable": False,
        })
    for key in ("adb", "scrcpy", "lz4", "qemu", "helpers"):
        item = checks.get(key)
        if not isinstance(item, dict):
            continue
        if item.get("supported") is False or item.get("ok", True):
            continue
        if key == "lz4" and not image_requested and ready_instances:
            continue
        brew_cmd = item.get("brew_cmd")
        entry = {
            "check": key,
            "error": item.get("error", ""),
            "command": shlex.join(brew_cmd) if brew_cmd else item.get("hint", ""),
            "auto_installable": bool(brew_cmd) and bool(brew.get("ok")),
        }
        if item.get("hint"):
            entry["hint"] = item["hint"]
        remediations.append(entry)
    return remediations


def _build_next_steps(remediations, helpers, ready_instances):
    steps = []
    if any(item["auto_installable"] for item in remediations):
        steps.append("python3 -B cfctl.py setup --install-deps")
    for item in remediations:
        if not item["auto_installable"] and item.get("command"):
            steps.append(item["command"])
    if not ready_instances:
        steps.append("python3 -B cfctl.py setup --strict --image <ANDROID_CI_ZIP> --name my-phone --sha256 <SHA256>")
    compiled = helpers.get("compiled") if isinstance(helpers, dict) else None
    if isinstance(compiled, dict):
        if compiled.get("installed_app"):
            steps.append(f"open {shlex.quote(compiled['installed_app'])}")
        elif compiled.get("menubar_app"):
            steps.append(f"open {shlex.quote(compiled['menubar_app'])}")
            steps.append("python3 -B cfctl.py setup --install-app")
    return steps


def run_setup(args):
    install_deps = bool(getattr(args, "install_deps", False))
    app_dir = getattr(args, "app_dir", None)
    install_app = bool(getattr(args, "install_app", False)) or app_dir is not None

    if args.check_only and args.image is not None:
        raise ValueError("--check-only 不能与 --image 同时使用")
    if args.check_only and install_deps:
        raise ValueError("--check-only 不能与 --install-deps 同时使用")
    if args.check_only and install_app:
        raise ValueError("--check-only 不能与 --install-app / --app-dir 同时使用")
    if install_deps and sys.platform != "darwin":
        raise ValueError("--install-deps 仅支持 macOS（通过 Homebrew 安装依赖）")
    if install_app and sys.platform != "darwin":
        raise ValueError("--install-app 仅支持 macOS")

    issues = []
    py_ok = sys.version_info >= (3, 12)
    if not py_ok:
        issues.append(f"Python 版本过低：{platform.python_version()}（需要 >= 3.12）")

    brew = check_brew()
    qemu = check_qemu()
    adb = check_adb()
    scrcpy = check_scrcpy()
    lz4 = check_lz4()

    installed_deps = None
    if install_deps:
        installed_deps = install_missing_deps(brew, adb, scrcpy, lz4)
        adb = check_adb()
        scrcpy = check_scrcpy()
        lz4 = check_lz4()

    if not qemu["ok"]:
        issues.append(qemu["error"])
    if not adb["ok"]:
        issues.append(adb["error"])
    if sys.platform == "darwin" and not scrcpy["ok"]:
        issues.append(scrcpy["error"])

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
    if not lz4["ok"] and (args.image is not None or not ready_instances):
        issues.append(lz4["error"])

    app_device = _choose_app_device(args, instances)
    helpers = precompile_helpers(
        check_only=args.check_only,
        device_name=app_device,
        install_app=install_app,
        app_dir=app_dir,
    )
    if helpers.get("supported") and not helpers.get("ok"):
        issues.append(helpers["error"])

    checks = {
        "python": {"ok": py_ok, "version": platform.python_version()},
        "qemu": qemu,
        "adb": adb,
        "scrcpy": scrcpy,
        "lz4": lz4,
        "helpers": helpers,
        "disk": {"ok": disk_ok, "free_bytes": free_bytes, "path": str(probe_dir)},
    }
    if brew.get("supported"):
        checks["brew"] = brew

    remediations = _build_remediations(brew, checks, ready_instances, args.image is not None)
    next_steps = _build_next_steps(remediations, helpers, ready_instances)

    report = {
        "ready": len(issues) == 0,
        "platform": {"system": sys.platform, "machine": platform.machine(), "python": platform.python_version()},
        "checks": checks,
        "instances": instances,
        "issues": issues,
        "remediations": remediations,
        "next_steps": next_steps,
    }
    if installed_deps is not None:
        report["installed_deps"] = installed_deps
    if prepared is not None:
        report["prepared"] = prepared
    if args.strict and not report["ready"]:
        raise RuntimeError("环境检查未通过：" + "；".join(issues))
    return report
