"""一键检查 Mac/Linux 运行环境、引导或自动安装依赖、构建 Meta QEMU、下载镜像、生成 Cuttlefish.app 并组装直启实例。"""
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

from cf_paths import default_user_data_home, legacy_data_home
from desktop_windows import (
    MENUBAR_APP_NAME,
    find_binary,
    install_menubar_app,
    menubar_app,
    window_helper,
)
from instance_store import BUILTINS, LOCAL, devices, home, lock, register_instance, valid_name
from phone import QEMU, ROOT, disk_directory, persistent_disk, vm_running
from prepare_phone import prepare

DIST_MANIFEST_PATH = ROOT / "manifests/dist.json"


def load_dist_manifest(path=DIST_MANIFEST_PATH):
    return json.loads(Path(path).read_text(encoding="utf-8"))


_DIST = load_dist_manifest()
MIN_FREE_GIB = 16
# 构建 14781626 的压缩包约为 997.8 MiB。
GUEST_DOWNLOAD_GIB = int(_DIST["guest_image"].get("min_download_gib", 1))
PREBUILT_QEMU_GIB = 1
BREW_INSTALL_URL = "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"
SCRCPY_RELEASE_URL = "https://github.com/Genymobile/scrcpy/blob/v5.0.1/doc/macos.md"
QEMU_REPO = _DIST["qemu"]["repo"]
QEMU_COMMIT = _DIST["qemu"]["commit"]
QEMU_BUILD_FORMULAE = ("ninja", "pkgconf", "glib", "pixman")
DEFAULT_QEMU_ARCHIVE_FILENAME = _DIST["qemu"]["darwin_arm64"]["filename"]
DEFAULT_QEMU_ARCHIVE_SHA256 = _DIST["qemu"]["darwin_arm64"]["sha256"]
DEFAULT_QEMU_ARCHIVE_URLS = tuple(_DIST["qemu"]["darwin_arm64"]["urls"])
AOSP_TOOLS_TAG = _DIST["aosp_tools"]["tag"]
AOSP_TOOL_REPOS = tuple(
    (entry["rel"], entry["url"], entry["marker"]) for entry in _DIST["aosp_tools"]["repos"]
)
DEFAULT_AOSP_TOOLS_FILENAME = _DIST["aosp_tools"]["archive_filename"]
DEFAULT_AOSP_TOOLS_SHA256 = _DIST["aosp_tools"]["archive_sha256"]
DEFAULT_AOSP_TOOLS_URLS = tuple(_DIST["aosp_tools"]["archive_urls"])
DEFAULT_GUEST_BUILD = _DIST["guest_image"]["build"]
DEFAULT_GUEST_FILENAME = _DIST["guest_image"]["filename"]
DEFAULT_GUEST_URLS = tuple(_DIST["guest_image"]["urls"])
DEFAULT_GUEST_URL = DEFAULT_GUEST_URLS[0]
DEFAULT_GUEST_SHA256 = _DIST["guest_image"]["sha256"]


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


def _safe_extract_tar(archive_path, dest_dir):
    dest_root = Path(dest_dir).resolve()
    with tarfile.open(archive_path, "r:*") as tar:
        members = tar.getmembers()
        for member in members:
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise ValueError(f"压缩包包含非法路径：{member.name}")
            if member.isdev() or member.isfifo():
                raise ValueError(f"压缩包包含不支持的特殊文件：{member.name}")
            target = (dest_root / member_path).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise ValueError(f"压缩包路径越界：{member.name}")
            if member.issym() or member.islnk():
                link_base = target.parent if member.issym() else dest_root
                link_target = (link_base / member.linkname).resolve()
                if link_target != dest_root and dest_root not in link_target.parents:
                    raise ValueError(f"压缩包链接越界：{member.name} -> {member.linkname}")
        tar.extractall(dest_root, members=members, filter="data")


def _download_file_from_urls(urls, part_path, *, expected_sha256, label, timeout=1800):
    curl_bin = find_binary("curl")
    if not curl_bin:
        raise RuntimeError(f"缺少 curl，无法自动下载{label}")
    expected = expected_sha256.lower() if expected_sha256 else None
    part = Path(part_path)
    last_error = None
    for index, url in enumerate(urls):
        has_more = index + 1 < len(urls)
        resuming = part.is_file() and part.stat().st_size > 0
        if resuming:
            print(f"[setup] 继续断点下载{label}（已下载 {part.stat().st_size // (1024 ** 2)} MiB）: {url}",
                  file=sys.stderr, flush=True)
        else:
            print(f"[setup] 正在下载{label}: {url}", file=sys.stderr, flush=True)
        cmd = [curl_bin, "-fL", "--retry", "2", "-o", str(part), url]
        if resuming:
            cmd[2:2] = ["-C", "-"]
        try:
            proc = subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr, timeout=timeout)
            if proc.returncode == 33 and resuming:
                print("[setup] 服务器不支持断点续传或临时文件偏移无效，改为重新完整下载...", file=sys.stderr, flush=True)
                part.unlink(missing_ok=True)
                resuming = False
                proc = subprocess.run(
                    [curl_bin, "-fL", "--retry", "2", "-o", str(part), url],
                    stdout=sys.stderr,
                    stderr=sys.stderr,
                    timeout=timeout,
                )
        except subprocess.TimeoutExpired as exc:
            last_error = RuntimeError(f"下载{label}超时：{url}，已保留临时文件以便续传")
            if has_more:
                print(f"[setup] {last_error}，切换备用源...", file=sys.stderr, flush=True)
                continue
            raise last_error from exc
        if proc.returncode != 0:
            last_error = RuntimeError(
                f"下载{label}失败（curl 退出码 {proc.returncode}）；已保留未完成文件 {part}，再次运行可断点续传"
            )
            if has_more:
                if proc.returncode == 22:
                    part.unlink(missing_ok=True)
                print(f"[setup] 当前镜像源失败（exit {proc.returncode}），切换备用源...", file=sys.stderr, flush=True)
                continue
            raise last_error
        actual = sha256_file(part)
        if expected is not None and actual != expected:
            part.unlink(missing_ok=True)
            last_error = ValueError(f"下载的{label} SHA-256 不符：期望 {expected}，实际 {actual}")
            if has_more:
                print("[setup] 当前镜像源校验不符，切换备用源...", file=sys.stderr, flush=True)
                continue
            raise last_error
        return actual, url, resuming
    raise last_error or RuntimeError(f"没有可用的{label}下载地址")


def ensure_aosp_tools(aosp_dir=None, *, archive_urls=None, archive_sha256=None):
    base = (Path(aosp_dir) if aosp_dir is not None else (LOCAL / "aosp-volume/aosp")).resolve()
    missing = []
    results = []
    for rel, repo_url, marker in AOSP_TOOL_REPOS:
        target = base / rel
        if (target / marker).is_file():
            results.append({"component": rel, "path": str(target), "downloaded": False})
            continue
        if target.exists():
            raise RuntimeError(f"AOSP 工具目录已存在但缺少 {marker}：{target}，请清理后重试或通过 --aosp 指定有效目录")
        missing.append((rel, repo_url, marker, target))
    if not missing:
        return results

    if archive_urls is not None:
        mirror_urls = list(archive_urls)
    else:
        mirror_urls = []
        env_url = os.environ.get("CF_AOSP_TOOLS_URL", "").strip()
        if env_url:
            mirror_urls.append(env_url)
        mirror_urls.extend(DEFAULT_AOSP_TOOLS_URLS)
    mirror_sha = archive_sha256 or os.environ.get("CF_AOSP_TOOLS_SHA256", "").strip() or DEFAULT_AOSP_TOOLS_SHA256

    if mirror_urls and mirror_sha:
        base.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".aosp-tools-", dir=base))
        try:
            archive_part = stage / f".{DEFAULT_AOSP_TOOLS_FILENAME}.part"
            _download_file_from_urls(
                mirror_urls,
                archive_part,
                expected_sha256=mirror_sha,
                label=f" AOSP 组装工具包 ({AOSP_TOOLS_TAG})",
                timeout=300,
            )
            extract_dir = stage / "extract"
            extract_dir.mkdir()
            _safe_extract_tar(archive_part, extract_dir)
            for rel, _, marker, target in missing:
                src_comp = extract_dir / rel
                if not (src_comp / marker).is_file():
                    raise RuntimeError(f"AOSP 组装工具镜像包缺少 {rel}/{marker}")
            for rel, _, _, target in missing:
                target.parent.mkdir(parents=True, exist_ok=True)
                (extract_dir / rel).rename(target)
                results.append({"component": rel, "path": str(target), "downloaded": True, "source": "archive"})
            return results
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
            print(f"[setup] AOSP 工具镜像包获取失败（{exc}），回退到 git 浅克隆...", file=sys.stderr, flush=True)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    git_bin = find_binary("git")
    if not git_bin:
        raise RuntimeError("缺少 git，无法自动拉取 AOSP 组装工具（external/avb、system/tools/mkbootimg）")
    for rel, repo_url, marker, target in missing:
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


def download_guest_image(dest_dir=None, url=None, filename=DEFAULT_GUEST_FILENAME,
                         expected_sha256=DEFAULT_GUEST_SHA256, *, urls=None):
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
    if urls is not None:
        candidate_urls = list(urls)
    elif url is not None:
        candidate_urls = [url]
    else:
        candidate_urls = []
        env_url = os.environ.get("CF_GUEST_IMAGE_URL", "").strip()
        if env_url:
            candidate_urls.append(env_url)
        candidate_urls.extend(DEFAULT_GUEST_URLS)
    part = guest_dir / f".{filename}.part"
    actual, used_url, resuming = _download_file_from_urls(
        candidate_urls,
        part,
        expected_sha256=expected,
        label=f" Android 16 CI 镜像（构建 {DEFAULT_GUEST_BUILD}）",
        timeout=1800,
    )
    part.replace(target)
    return target, {
        "path": str(target),
        "build": DEFAULT_GUEST_BUILD,
        "sha256": actual,
        "cached": False,
        "resumed": resuming,
        "url": used_url,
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
    LOCAL.mkdir(parents=True, exist_ok=True)
    if any(c.isspace() or c == ":" for c in str(LOCAL)):
        _require_disk_space(_check_disk(Path("/tmp")), "构建 QEMU")
        workspace = tempfile.TemporaryDirectory(prefix="cf-qemu-", dir="/tmp", delete=not keep_build)
    else:
        workspace = nullcontext(LOCAL)
    with workspace as workdir:
        _compile_qemu(Path(workdir), prefix, git_bin, patch_bin, make_bin, keep_build)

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


def _compile_qemu(workspace, prefix, git_bin, patch_bin, make_bin, keep_build):
    src = workspace / "qemu-src"
    build = workspace / "qemu-build"
    patch_file = ROOT / "patches/qemu-cocoa-quit-trace.patch"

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
        "--disable-sdl",
        "--disable-sdl-image",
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


def install_prebuilt_qemu(*, archive=None, urls=None, expected_sha256=None, current=None):
    """从本地或远端可重定位 tar.gz 安装预编译 Meta QEMU 9.2.3（带 SHA-256 校验与原子切换）。"""
    if sys.platform != "darwin":
        raise ValueError("预编译 Meta QEMU 当前仅支持 Apple Silicon macOS")
    if current is None:
        current = check_qemu()
    if current.get("ok"):
        return {
            "ok": True,
            "skipped": True,
            "prebuilt": True,
            "dir": current["dir"],
            "version": current.get("version"),
        }

    prefix = LOCAL / "qemu-install"
    if QEMU.absolute() != prefix / "bin":
        raise RuntimeError(f"QEMU_BINARY_DIR 指定的外部目录缺少可用的 QEMU：{QEMU}。"
                           f"请修复该目录，或取消设置后安装到 {prefix}")
    _require_disk_space(_check_disk(LOCAL, PREBUILT_QEMU_GIB), "安装预编译 QEMU")
    LOCAL.mkdir(parents=True, exist_ok=True)
    with lock(LOCAL / ".install-qemu.lock"):
        return _install_qemu_archive(prefix, archive, urls, expected_sha256)


def _install_qemu_archive(prefix, archive, urls, expected_sha256):
    sha_expected = (
        expected_sha256
        or os.environ.get("CF_QEMU_ARCHIVE_SHA256", "").strip()
        or DEFAULT_QEMU_ARCHIVE_SHA256
    ).lower()

    if archive is not None:
        archive_path = Path(archive).resolve(strict=True)
        actual_sha = sha256_file(archive_path)
        if sha_expected and actual_sha != sha_expected:
            raise ValueError(f"预编译 QEMU 压缩包 SHA-256 不符：期望 {sha_expected}，实际 {actual_sha}")
        source_desc = str(archive_path)
    else:
        candidate_urls = list(urls) if urls else []
        if not candidate_urls:
            env_url = os.environ.get("CF_QEMU_ARCHIVE_URL", "").strip()
            if env_url:
                candidate_urls.append(env_url)
            candidate_urls.extend(DEFAULT_QEMU_ARCHIVE_URLS)
        if not candidate_urls:
            raise RuntimeError(
                "尚未配置预编译 QEMU 下载地址：请传入 --qemu-archive / --qemu-url（或设置 CF_QEMU_ARCHIVE_URL），"
                "或改用 --build-qemu 本机编译"
            )
        if not sha_expected:
            raise ValueError("从远端下载预编译 QEMU 必须提供 SHA-256 校验值（--qemu-sha256 或 manifests/dist.json）")
        cache_dir = LOCAL / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        archive_path = cache_dir / DEFAULT_QEMU_ARCHIVE_FILENAME
        if archive_path.is_file() and sha256_file(archive_path) == sha_expected:
            actual_sha = sha_expected
            source_desc = str(archive_path)
        else:
            part = cache_dir / f".{DEFAULT_QEMU_ARCHIVE_FILENAME}.part"
            actual_sha, source_desc, _ = _download_file_from_urls(
                candidate_urls,
                part,
                expected_sha256=sha_expected,
                label="预编译 Meta QEMU 9.2.3",
                timeout=600,
            )
            part.replace(archive_path)

    tmp = Path(tempfile.mkdtemp(prefix=".stage-qemu-", dir=prefix.parent))
    backup = tmp / "previous-qemu"
    committed = False
    try:
        stage = tmp / "qemu-install"
        stage.mkdir()
        _safe_extract_tar(archive_path, stage)
        staged_vm = stage / "bin/qemu-system-aarch64"
        staged_img = stage / "bin/qemu-img"
        if not staged_vm.is_file() or not staged_img.is_file():
            raise RuntimeError("预编译 QEMU 压缩包缺少 bin/qemu-system-aarch64 或 bin/qemu-img")
        xattr_bin = shutil.which("xattr")
        if xattr_bin:
            subprocess.run([xattr_bin, "-dr", "com.apple.quarantine", str(stage)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        vm_ver, vm_err = first_line([str(staged_vm), "--version"], timeout=10)
        if vm_err:
            raise RuntimeError(f"预编译 qemu-system-aarch64 启动校验失败：{vm_err}")
        _, img_err = first_line([str(staged_img), "--version"], timeout=10)
        if img_err:
            raise RuntimeError(f"预编译 qemu-img 启动校验失败：{img_err}")

        had_existing = prefix.exists() or prefix.is_symlink()
        if had_existing:
            os.replace(prefix, backup)
        try:
            os.replace(stage, prefix)
            verified = check_qemu()
            if not verified.get("ok"):
                raise RuntimeError(f"预编译 QEMU 安装后校验失败：{verified.get('error', '未知错误')}")
            committed = True
        except BaseException:
            if not stage.exists():
                os.replace(prefix, stage)
            if had_existing:
                os.replace(backup, prefix)
            raise
    finally:
        # 恢复旧前缀也可能失败，此时保留其备份供恢复。
        if committed or not os.path.lexists(backup):
            shutil.rmtree(tmp)

    return {
        "ok": True,
        "skipped": False,
        "prebuilt": True,
        "dir": verified["dir"],
        "version": verified.get("version") or vm_ver,
        "sha256": actual_sha,
        "source": source_desc,
    }


def _check_migration_tree(legacy):
    def report_error(exc):
        raise exc

    if sys.platform.startswith("linux"):
        # 同卷 bind mount 无法通过 st_dev 或 ismount 识别。
        for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
            mount = line.split()[4]
            for escaped, value in ((br"\040", b" "), (br"\011", b"\t"), (br"\012", b"\n"), (br"\134", b"\\")):
                mount = mount.replace(escaped, value)
            if Path(os.fsdecode(mount)).is_relative_to(legacy):
                raise RuntimeError(f"请先卸载旧运行目录中的挂载点：{os.fsdecode(mount)}")
    for directory, _, files in os.walk(legacy, onerror=report_error):
        path = Path(directory)
        if path.is_mount():
            raise RuntimeError(f"请先卸载旧运行目录中的挂载点：{path}")
        if (path.parent == legacy and path.name in ("run-darwin", "run-linux")
                or path.name == "assembly" and "cuttlefish_config.json" in files):
            raise RuntimeError(f"旧目录包含 Cuttlefish 宿主运行目录：{path}。请先停机并单独迁移该宿主实例")


def migrate_legacy_data(src=None, dst=None):
    """安全将旧版仓库内 .local-cf 运行数据迁出至系统用户数据目录（如 ~/Library/Application Support/CuttlefishMac）。"""
    legacy = legacy_data_home(ROOT) if src is None else Path(src)
    target = default_user_data_home() if dst is None else Path(dst)
    if legacy.is_symlink():
        raise RuntimeError(f"旧运行目录是软链接（{legacy} -> {legacy.resolve()}），请手动处理后再迁移")
    if not legacy.exists():
        return {"migrated": False, "reason": "legacy_not_found", "source": str(legacy), "destination": str(target)}
    if legacy.resolve() == target.resolve():
        return {"migrated": False, "reason": "already_at_destination", "source": str(legacy), "destination": str(target)}

    legacy, target = legacy.resolve(), target.resolve()
    if target.is_relative_to(legacy) or legacy.is_relative_to(target):
        raise RuntimeError("迁移源目录与目标目录不能互相包含")
    _check_migration_tree(legacy)
    candidate_instance_dirs = [
        legacy / "aosp-volume/phone",
        legacy / "phone-recovered",
    ]
    instances_root = legacy / "instances"
    if instances_root.is_dir():
        candidate_instance_dirs.extend(p for p in instances_root.iterdir() if p.is_dir())
    for inst_dir in candidate_instance_dirs:
        if inst_dir.is_dir() and ((inst_dir / "qemu.pid").exists() or vm_running(inst_dir)):
            raise RuntimeError(f"实例仍在运行或存在残留 qemu.pid，请先正常关机后再迁移：{inst_dir}")

    entries = sorted(legacy.iterdir(), key=lambda p: p.name)
    if target.exists():
        conflicts = [item.name for item in entries if os.path.lexists(target / item.name)]
        if conflicts:
            raise RuntimeError(f"目标目录 {target} 已存在同名条目：{', '.join(conflicts)}，已取消迁移以避免覆盖")

    target.parent.mkdir(parents=True, exist_ok=True)
    if legacy.stat().st_dev != (target if target.exists() else target.parent).stat().st_dev:
        raise RuntimeError("自动迁移需要源目录和目标目录位于同一卷；跨卷请离线复制并验证数据")
    if not target.exists():
        legacy.rename(target)
    else:
        moved = []
        try:
            for item in entries:
                item.rename(target / item.name)
                moved.append(item)
            legacy.rmdir()
        except BaseException:
            for item in reversed(moved):
                (target / item.name).rename(item)
            raise
    return {
        "migrated": True,
        "source": str(legacy),
        "destination": str(target),
        "moved": [item.name for item in entries],
        "next_step": "python3 -B cfctl.py setup --install-app",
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
    prebuilt_qemu_flag = bool(getattr(args, "prebuilt_qemu", False))
    qemu_archive = getattr(args, "qemu_archive", None)
    qemu_url = getattr(args, "qemu_url", None)
    qemu_sha256 = getattr(args, "qemu_sha256", None)
    use_prebuilt_qemu = prebuilt_qemu_flag or qemu_archive is not None or qemu_url is not None
    download_image_flag = bool(getattr(args, "download_image", False))
    image_url = getattr(args, "image_url", None)
    migrate_data_flag = bool(getattr(args, "migrate_data", False))
    app_dir = getattr(args, "app_dir", None)
    install_app = bool(getattr(args, "install_app", False)) or app_dir is not None

    if migrate_data_flag:
        if any((args.check_only, install_deps, build_qemu_flag, use_prebuilt_qemu, download_image_flag,
                args.image is not None, install_app)):
            raise ValueError("--migrate-data 请单独执行，迁移完成后再运行 setup --install-app")
        return migrate_legacy_data()

    if args.check_only and args.image is not None:
        raise ValueError("--check-only 不能与 --image 同时使用")
    if args.check_only and install_deps:
        raise ValueError("--check-only 不能与 --install-deps 同时使用")
    if args.check_only and install_app:
        raise ValueError("--check-only 不能与 --install-app / --app-dir 同时使用")
    if args.check_only and build_qemu_flag:
        raise ValueError("--check-only 不能与 --build-qemu 同时使用")
    if args.check_only and use_prebuilt_qemu:
        raise ValueError("--check-only 不能与 --prebuilt-qemu / --qemu-archive / --qemu-url 同时使用")
    if args.check_only and download_image_flag:
        raise ValueError("--check-only 不能与 --download-image 同时使用")
    if build_qemu_flag and use_prebuilt_qemu:
        raise ValueError("--build-qemu 不能与 --prebuilt-qemu / --qemu-archive / --qemu-url 同时使用")
    if qemu_archive is not None and qemu_url is not None:
        raise ValueError("--qemu-archive 与 --qemu-url 不能同时使用")
    if download_image_flag and args.image is not None:
        raise ValueError("--download-image 不能与 --image 同时使用")
    if install_deps and sys.platform != "darwin":
        raise ValueError("--install-deps 仅支持 macOS（通过 Homebrew 安装依赖）")
    if build_qemu_flag and sys.platform != "darwin":
        raise ValueError("--build-qemu 仅支持 macOS")
    if use_prebuilt_qemu and sys.platform != "darwin":
        raise ValueError("预编译 QEMU 当前仅支持 Apple Silicon macOS")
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
    needs_prebuilt = use_prebuilt_qemu and not qemu["ok"]
    if needs_build:
        disk = _check_disk(LOCAL)
        _require_disk_space(disk, "构建 QEMU")
    if image_requested:
        disk = _check_disk(dest)
        _require_disk_space(disk, "组装镜像")
    elif not needs_build:
        disk = _check_disk(LOCAL, PREBUILT_QEMU_GIB if needs_prebuilt else (0 if (build_qemu_flag or use_prebuilt_qemu) else MIN_FREE_GIB))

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
    elif use_prebuilt_qemu:
        qemu_build_info = install_prebuilt_qemu(
            archive=qemu_archive,
            urls=[qemu_url] if qemu_url else None,
            expected_sha256=qemu_sha256,
            current=qemu,
        )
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
            dl_kwargs = {"expected_sha256": expected_sha256}
            if image_url:
                dl_kwargs["urls"] = [image_url, *DEFAULT_GUEST_URLS]
            archive, downloaded_image = download_guest_image(**dl_kwargs)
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
        "data_home": str(LOCAL),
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
