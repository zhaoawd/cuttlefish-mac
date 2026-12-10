"""一键检查 Mac/Linux 运行环境、引导或自动安装依赖、构建 Meta QEMU、下载镜像、生成 Cuttlefish.app 并组装直启实例。"""
import hashlib
import os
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
from instance_store import BUILTINS, LOCAL, devices, home, register_instance, valid_name
from phone import QEMU, ROOT, disk_directory, persistent_disk
from prepare_phone import prepare

MIN_FREE_GIB = 16
# 构建 14781626 的压缩包约为 997.8 MiB。
GUEST_DOWNLOAD_GIB = 1
BREW_INSTALL_URL = "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"
SCRCPY_RELEASE_URL = "https://github.com/Genymobile/scrcpy/blob/v5.0.1/doc/macos.md"
QEMU_REPO = "https://github.com/facebookincubator/qemu-wearables.git"
QEMU_COMMIT = "5bcef396b9e1fed3da3f7c296dd3853ea1e0dc8a"
QEMU_BUILD_FORMULAE = ("ninja", "pkgconf", "glib", "pixman")
AOSP_TOOLS_TAG = "android-16.0.0_r1"
AOSP_TOOL_REPOS = (
    ("external/avb", "https://android.googlesource.com/platform/external/avb", "avbtool.py"),
    ("system/tools/mkbootimg", "https://android.googlesource.com/platform/system/tools/mkbootimg", "unpack_bootimg.py"),
)
DEFAULT_GUEST_BUILD = "14781626"
DEFAULT_GUEST_FILENAME = f"aosp_cf_arm64_only_phone-img-{DEFAULT_GUEST_BUILD}.zip"
DEFAULT_GUEST_URL = (
    f"https://ci.android.com/builds/submitted/{DEFAULT_GUEST_BUILD}"
    f"/aosp_cf_arm64_only_phone-userdebug/latest/raw/{DEFAULT_GUEST_FILENAME}"
)
DEFAULT_GUEST_SHA256 = "e6bdd6ec3a3e20112bccc477a24b397fec3cb78e8aef5390bdddc8f12f77467b"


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
        hint = (
            "python3 -B cfctl.py setup --install-deps --build-qemu"
            if sys.platform == "darwin"
            else "按 README 构建 Meta QEMU 9.2.3 至 .local-cf/qemu-install，或设置 QEMU_BINARY_DIR"
        )
        return {
            "ok": False,
            "dir": str(QEMU),
            "error": f"缺少 qemu-system-aarch64 或 qemu-img（当前目录 {QEMU}）",
            "hint": hint,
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
        if name in BUILTINS and not directory.is_dir():
            continue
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


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_aosp_tools(aosp_dir=None):
    base = (Path(aosp_dir) if aosp_dir is not None else (LOCAL / "aosp-volume/aosp")).resolve()
    results = []
    for rel, repo_url, marker in AOSP_TOOL_REPOS:
        target = base / rel
        if (target / marker).is_file():
            results.append({"component": rel, "path": str(target), "downloaded": False})
            continue
        if target.exists():
            raise RuntimeError(f"AOSP 工具目录已存在但缺少 {marker}：{target}，请清理后重试或通过 --aosp 指定有效目录")
        git_bin = find_binary("git")
        if not git_bin:
            raise RuntimeError("缺少 git，无法自动拉取 AOSP 组装工具（external/avb、system/tools/mkbootimg）")
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=f".{target.name}-", dir=target.parent))
        clone_dir = stage / target.name
        try:
            print(f"[setup] 正在拉取 AOSP 组装工具 {rel} ({AOSP_TOOLS_TAG})...", file=sys.stderr, flush=True)
            proc = subprocess.run(
                [git_bin, "clone", "--depth", "1", "--branch", AOSP_TOOLS_TAG, repo_url, str(clone_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=180,
            )
            if proc.returncode != 0:
                tail = (proc.stderr or "").strip().splitlines()
                raise RuntimeError(f"拉取 {rel} 失败：{tail[-1] if tail else f'exit {proc.returncode}'}")
            if not (clone_dir / marker).is_file():
                raise RuntimeError(f"拉取的 {rel} 缺少 {marker}")
            clone_dir.rename(target)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        results.append({"component": rel, "path": str(target), "downloaded": True})
    return results


def download_guest_image(dest_dir=None, url=DEFAULT_GUEST_URL, filename=DEFAULT_GUEST_FILENAME,
                         expected_sha256=DEFAULT_GUEST_SHA256):
    expected = expected_sha256.lower()
    guest_dir = (Path(dest_dir) if dest_dir is not None else (LOCAL / "guest")).resolve()
    guest_dir.mkdir(parents=True, exist_ok=True)
    target = guest_dir / filename
    if target.is_file():
        actual = sha256_file(target)
        if actual == expected:
            print(f"[setup] 复用已缓存 Android 镜像: {target}", file=sys.stderr, flush=True)
            return target, {
                "path": str(target),
                "build": DEFAULT_GUEST_BUILD,
                "sha256": actual,
                "cached": True,
                "bytes": target.stat().st_size,
            }
        print(f"[setup] 缓存镜像校验值不匹配（{actual}），重新下载...", file=sys.stderr, flush=True)
    _require_disk_space(_check_disk(guest_dir, GUEST_DOWNLOAD_GIB), "下载镜像")
    curl_bin = find_binary("curl")
    if not curl_bin:
        raise RuntimeError("缺少 curl，无法自动下载 Android 镜像")
    part = guest_dir / f".{filename}.part"
    resuming = part.is_file() and part.stat().st_size > 0
    if resuming:
        print(f"[setup] 继续断点下载 Android 16 CI 镜像（已下载 {part.stat().st_size // (1024 ** 2)} MiB）: {url}",
              file=sys.stderr, flush=True)
    else:
        print(f"[setup] 正在下载 Android 16 CI 镜像（构建 {DEFAULT_GUEST_BUILD}）: {url}",
              file=sys.stderr, flush=True)
    cmd = [curl_bin, "-fL", "--retry", "2", "-o", str(part), url]
    if resuming:
        cmd[2:2] = ["-C", "-"]
    proc = subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr, timeout=1800)
    if proc.returncode == 33 and resuming:
        print("[setup] 服务器不支持断点续传或临时文件偏移无效，改为重新完整下载...", file=sys.stderr, flush=True)
        part.unlink(missing_ok=True)
        resuming = False
        proc = subprocess.run(
            [curl_bin, "-fL", "--retry", "2", "-o", str(part), url],
            stdout=sys.stderr,
            stderr=sys.stderr,
            timeout=1800,
        )
    if proc.returncode != 0:
        raise RuntimeError(
            f"下载 Android 镜像失败（curl 退出码 {proc.returncode}）；已保留未完成文件 {part}，再次运行可断点续传"
        )
    actual = sha256_file(part)
    if actual != expected:
        part.unlink(missing_ok=True)
        raise ValueError(f"下载的镜像 SHA-256 不符：期望 {expected}，实际 {actual}")
    part.replace(target)
    return target, {
        "path": str(target),
        "build": DEFAULT_GUEST_BUILD,
        "sha256": actual,
        "cached": False,
        "resumed": resuming,
        "bytes": target.stat().st_size,
    }


def _missing_qemu_build_formulae():
    missing = []
    if not find_binary("ninja"):
        missing.append("ninja")
    pkg = find_binary("pkg-config") or find_binary("pkgconf")
    if not pkg:
        missing.extend(["pkgconf", "glib", "pixman"])
        return missing
    for formula, pc_name in (("glib", "glib-2.0"), ("pixman", "pixman-1")):
        try:
            ok = subprocess.run([pkg, "--exists", pc_name], capture_output=True, timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            missing.append(formula)
    return missing


def apply_patch_file(patch_bin, src, patch_file, timeout=60):
    """非交互地检查并幂等应用补丁（避免 macOS/BSD patch 在 -R 时交互询问导致卡死）。"""
    patch_arg = str(patch_file)
    already = subprocess.run(
        [patch_bin, "-d", str(src), "-p1", "--dry-run", "-R", "-s", "-f", "-i", patch_arg],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
    ).returncode == 0
    if already:
        return False
    subprocess.run(
        [patch_bin, "-d", str(src), "-p1", "-N", "-f", "-i", patch_arg],
        stdin=subprocess.DEVNULL,
        check=True,
        stdout=sys.stderr,
        stderr=sys.stderr,
        timeout=timeout,
    )
    return True


def build_meta_qemu(brew, install_deps=False, keep_build=False, *, current=None):
    if sys.platform != "darwin":
        raise ValueError("--build-qemu 仅支持 macOS")
    if current is None:
        current = check_qemu()
    if current.get("ok"):
        return {
            "ok": True,
            "skipped": True,
            "dir": current["dir"],
            "version": current.get("version"),
        }
    if not shutil.which("xcrun"):
        raise RuntimeError("构建 Meta QEMU 需要 Xcode Command Line Tools (xcrun)，请先执行 xcode-select --install")
    git_bin = find_binary("git")
    make_bin = find_binary("make")
    patch_bin = find_binary("patch")
    for name, binary in (("git", git_bin), ("make", make_bin), ("patch", patch_bin)):
        if not binary:
            raise RuntimeError(f"构建 Meta QEMU 缺少基础工具：{name}")
    missing = _missing_qemu_build_formulae()
    installed_build_deps = []
    if missing:
        if not install_deps:
            raise RuntimeError(
                f"构建 Meta QEMU 缺少构建依赖：{', '.join(missing)}。"
                f"请先执行 brew install {' '.join(missing)} 或追加 --install-deps"
            )
        if not brew.get("ok"):
            raise RuntimeError(f"无法自动安装 QEMU 构建依赖：{brew.get('error', '未找到 Homebrew')}")
        cmd = [brew["path"], "install", *missing]
        print(f"[setup] 正在安装 QEMU 构建依赖: {shlex.join(cmd)}", file=sys.stderr, flush=True)
        proc = subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr, timeout=600)
        if proc.returncode != 0:
            raise RuntimeError(f"安装 QEMU 构建依赖失败（exit {proc.returncode}）")
        installed_build_deps = list(missing)

    prefix = QEMU.parent if QEMU.name == "bin" else QEMU
    src = LOCAL / "qemu-src"
    build = LOCAL / "qemu-build"
    patch_file = ROOT / "patches/qemu-cocoa-quit-trace.patch"

    LOCAL.mkdir(parents=True, exist_ok=True)
    need_fetch = True
    if (src / ".git").is_dir():
        head, err = first_line([git_bin, "-C", str(src), "rev-parse", "HEAD"])
        if not err and head == QEMU_COMMIT:
            need_fetch = False
    if need_fetch:
        print(f"[setup] 正在拉取 Meta QEMU 9.2.3 源码 ({QEMU_COMMIT[:12]})...", file=sys.stderr, flush=True)
        src.mkdir(parents=True, exist_ok=True)
        subprocess.run([git_bin, "init", str(src)], check=True, stdout=subprocess.DEVNULL, stderr=sys.stderr)
        subprocess.run(
            [git_bin, "-C", str(src), "fetch", "--depth", "1", QEMU_REPO, QEMU_COMMIT],
            check=True,
            stdout=sys.stderr,
            stderr=sys.stderr,
            timeout=600,
        )
        subprocess.run(
            [git_bin, "-C", str(src), "checkout", "--detach", "FETCH_HEAD"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=sys.stderr,
        )

    if patch_file.is_file():
        apply_patch_file(patch_bin, src, patch_file)

    shutil.rmtree(build, ignore_errors=True)
    build.mkdir(parents=True, exist_ok=True)
    configure_cmd = [
        str(src / "configure"),
        f"--python={sys.executable}",
        f"--prefix={prefix}",
        "--target-list=aarch64-softmmu",
        "--enable-hvf",
        "--enable-cocoa",
        "--enable-vhost-user",
        "--enable-slirp",
        "--enable-tools",
        "--enable-fdt=internal",
        "--disable-docs",
    ]
    print(f"[setup] 正在配置 Meta QEMU 9.2.3 → {prefix}", file=sys.stderr, flush=True)
    subprocess.run(configure_cmd, cwd=build, check=True, stdout=sys.stderr, stderr=sys.stderr, timeout=600)
    jobs = str(max(1, os.cpu_count() or 4))
    print(f"[setup] 正在编译并安装 Meta QEMU 9.2.3 (-j{jobs})...", file=sys.stderr, flush=True)
    subprocess.run([make_bin, f"-j{jobs}"], cwd=build, check=True, stdout=sys.stderr, stderr=sys.stderr, timeout=1800)
    subprocess.run([make_bin, "install"], cwd=build, check=True, stdout=sys.stderr, stderr=sys.stderr, timeout=300)
    if not keep_build:
        shutil.rmtree(build, ignore_errors=True)

    verified = check_qemu()
    if not verified.get("ok"):
        raise RuntimeError(f"Meta QEMU 安装后校验失败：{verified.get('error', '未知错误')}")
    return {
        "ok": True,
        "skipped": False,
        "dir": verified["dir"],
        "version": verified.get("version"),
        "installed_build_deps": installed_build_deps,
    }


def _build_next_steps(remediations, helpers, ready_instances):
    steps = []
    if any(item["auto_installable"] for item in remediations):
        steps.append("python3 -B cfctl.py setup --install-deps")
    for item in remediations:
        if not item["auto_installable"] and item.get("command"):
            steps.append(item["command"])
    if not ready_instances:
        if sys.platform == "darwin":
            steps.append(
                "python3 -B cfctl.py setup --install-deps --build-qemu --download-image --name my-phone --install-app --strict"
            )
        else:
            steps.append("python3 -B cfctl.py setup --strict --image <ANDROID_CI_ZIP> --name my-phone --sha256 <SHA256>")
    compiled = helpers.get("compiled") if isinstance(helpers, dict) else None
    if isinstance(compiled, dict):
        if compiled.get("installed_app"):
            steps.append(f"open {shlex.quote(compiled['installed_app'])}")
        elif compiled.get("menubar_app"):
            steps.append(f"open {shlex.quote(compiled['menubar_app'])}")
            steps.append("python3 -B cfctl.py setup --install-app")
    return steps


def _check_disk(path, min_gib=MIN_FREE_GIB):
    current = Path(path).resolve()
    while not current.exists() and current.parent != current:
        current = current.parent
    free = shutil.disk_usage(current).free
    minimum = min_gib * 1024 ** 3
    return {"ok": free >= minimum, "free_bytes": free, "min_free_bytes": minimum, "path": str(current)}


def _require_disk_space(disk, operation):
    if not disk["ok"]:
        raise RuntimeError(
            f"{operation}需要至少 {disk['min_free_bytes'] // 1024 ** 3} GiB 可用空间"
            f"（{disk['path']} 当前仅 {disk['free_bytes'] // 1024 ** 3} GiB），请清理空间后重试"
        )


def run_setup(args):
    install_deps = bool(getattr(args, "install_deps", False))
    build_qemu_flag = bool(getattr(args, "build_qemu", False))
    download_image_flag = bool(getattr(args, "download_image", False))
    app_dir = getattr(args, "app_dir", None)
    install_app = bool(getattr(args, "install_app", False)) or app_dir is not None

    if args.check_only and args.image is not None:
        raise ValueError("--check-only 不能与 --image 同时使用")
    if args.check_only and install_deps:
        raise ValueError("--check-only 不能与 --install-deps 同时使用")
    if args.check_only and install_app:
        raise ValueError("--check-only 不能与 --install-app / --app-dir 同时使用")
    if args.check_only and build_qemu_flag:
        raise ValueError("--check-only 不能与 --build-qemu 同时使用")
    if args.check_only and download_image_flag:
        raise ValueError("--check-only 不能与 --download-image 同时使用")
    if download_image_flag and args.image is not None:
        raise ValueError("--download-image 不能与 --image 同时使用")
    if install_deps and sys.platform != "darwin":
        raise ValueError("--install-deps 仅支持 macOS（通过 Homebrew 安装依赖）")
    if build_qemu_flag and sys.platform != "darwin":
        raise ValueError("--build-qemu 仅支持 macOS")
    if install_app and sys.platform != "darwin":
        raise ValueError("--install-app 仅支持 macOS")

    image_requested = args.image is not None or download_image_flag
    if image_requested:
        if args.name and args.dest:
            raise ValueError("--name 与 --dest 只能二选一")
        if not args.name and not args.dest:
            raise ValueError("使用 --image / --download-image 时须指定 --name（注册为实例）或 --dest（目标目录）")
        if args.name:
            name = valid_name(args.name)
            dest = home() / name
            if name in ("darwin-1", "linux-1") or name in devices() or dest.exists():
                raise ValueError(f"实例已存在：{name}")
        else:
            dest = args.dest.resolve()
            if dest.exists():
                raise ValueError(f"目标目录已存在：{dest}")

    issues = []
    py_ok = sys.version_info >= (3, 12)
    if not py_ok:
        issues.append(f"Python 版本过低：{platform.python_version()}（需要 >= 3.12）")

    qemu = check_qemu()
    needs_build = build_qemu_flag and not qemu["ok"]
    if needs_build:
        disk = _check_disk(LOCAL)
        _require_disk_space(disk, "构建 QEMU")
    if image_requested:
        disk = _check_disk(dest)
        _require_disk_space(disk, "组装镜像")
    elif not needs_build:
        disk = _check_disk(LOCAL, 0 if build_qemu_flag else MIN_FREE_GIB)

    brew = check_brew()
    adb = check_adb()
    scrcpy = check_scrcpy()
    lz4 = check_lz4()

    installed_deps = None
    if install_deps:
        installed_deps = install_missing_deps(brew, adb, scrcpy, lz4)
        adb = check_adb()
        scrcpy = check_scrcpy()
        lz4 = check_lz4()

    qemu_build_info = None
    if build_qemu_flag:
        qemu_build_info = build_meta_qemu(brew, install_deps=install_deps, current=qemu)
        qemu = check_qemu()

    if not qemu["ok"]:
        issues.append(qemu["error"])
    if not adb["ok"]:
        issues.append(adb["error"])
    if sys.platform == "darwin" and not scrcpy["ok"]:
        issues.append(scrcpy["error"])
    if not disk["ok"]:
        issues.append(f"可用磁盘空间不足 {MIN_FREE_GIB} GiB（当前 {disk['free_bytes'] // 1024 ** 3} GiB）")

    downloaded_image = None
    fetched_aosp_tools = None
    prepared = None
    if image_requested:
        expected_sha256 = args.sha256
        if download_image_flag:
            expected_sha256 = expected_sha256 or DEFAULT_GUEST_SHA256
            archive, downloaded_image = download_guest_image(expected_sha256=expected_sha256)
        else:
            archive = args.image.resolve(strict=True)
        aosp = (args.aosp or (LOCAL / "aosp-volume/aosp")).resolve()
        if (download_image_flag or install_deps) and args.aosp is None and args.unpack_bootimg is None:
            fetched_aosp_tools = ensure_aosp_tools(aosp)
        unpacker = (args.unpack_bootimg or (aosp / "system/tools/mkbootimg/unpack_bootimg.py")).resolve()
        qemu_img = (QEMU / "qemu-img").resolve()
        lz4_kwargs = {"lz4_bin": lz4["path"]} if lz4.get("path") else {}
        if args.name:
            name = valid_name(args.name)
            root = home()
            dest = root / name
            if name in ("darwin-1", "linux-1") or name in devices() or dest.exists():
                raise ValueError(f"实例已存在：{name}")
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as tmp:
                stage = Path(tmp) / "data"
                prepare(archive, aosp, stage, unpacker, qemu_img, expected_sha256, **lz4_kwargs)
                port = register_instance(root, stage, name, args.port, time.monotonic() + args.timeout)
            prepared = {"name": name, "directory": str(dest), "serial": f"127.0.0.1:{port}"}
        else:
            dest = args.dest.resolve()
            if dest.exists():
                raise ValueError(f"目标目录已存在：{dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            prepare(archive, aosp, dest, unpacker, qemu_img, expected_sha256, **lz4_kwargs)
            prepared = {"directory": str(dest)}

    instances = inspect_instances()
    ready_instances = [item["name"] for item in instances if item["ready"]]
    if not ready_instances:
        issues.append("尚未发现已准备好的直启实例，可使用 cfctl setup --image <ZIP> --name <实例名> 组装镜像")
    if not lz4["ok"] and (image_requested or not ready_instances):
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
        "disk": disk,
    }
    if brew.get("supported"):
        checks["brew"] = brew

    remediations = _build_remediations(brew, checks, ready_instances, image_requested)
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
    if qemu_build_info is not None:
        report["qemu_build"] = qemu_build_info
    if downloaded_image is not None:
        report["downloaded_image"] = downloaded_image
    if fetched_aosp_tools is not None:
        report["aosp_tools"] = fetched_aosp_tools
    if prepared is not None:
        report["prepared"] = prepared
    if args.strict and not report["ready"]:
        raise RuntimeError("环境检查未通过：" + "；".join(issues))
    return report
