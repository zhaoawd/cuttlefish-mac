#!/usr/bin/env python3
"""将已安装的 Apple Silicon Meta QEMU 9.2.3 打包为零 Homebrew 运行依赖、保留 HVF 权限签名的可重定位 tar.gz。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cf_paths import data_home  # noqa: E402

SYSTEM_LIB_PREFIXES = ("/usr/lib/", "/System/Library/")
FORBIDDEN_DYLIB_PREFIXES = ("libsdl2", "libsdl3")
KEEP_BINARIES = ("qemu-system-aarch64", "qemu-img")
# Direct-boot + optional EFI ARM64 所需固件与键位表；剔除非 ARM64 架构的大型 EDK2/BIOS 镜像以控制包体。
DROP_SHARE_PREFIXES = (
    "edk2-arm-",
    "edk2-i386-",
    "edk2-x86_64-",
    "edk2-loongarch64-",
    "edk2-riscv-",
    "bios",
    "vgabios",
    "pxe-",
    "seabios",
    "s390-",
    "slof.bin",
    "skiboot.lid",
    "openbios-",
    "opensbi-",
    "palcode-",
    "hppa-",
    "petalogix-",
    "bamboo.dtb",
    "canyonlands.dtb",
    "QEMU,",
    "vof",
    "npcm",
)

HVF_ENTITLEMENTS_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "https://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>com.apple.security.cs.allow-jit</key><true/>
  <key>com.apple.security.device.audio-input</key><true/>
  <key>com.apple.security.device.camera</key><true/>
  <key>com.apple.security.hypervisor</key><true/>
</dict>
</plist>
"""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_otool_deps(output: str) -> list[str]:
    deps = []
    for line in output.splitlines()[1:]:
        stripped = line.strip()
        if not stripped:
            continue
        dep = stripped.split(" (", 1)[0].strip()
        if dep:
            deps.append(dep)
    return deps


def otool_deps(binary: Path) -> list[str]:
    proc = subprocess.run(["otool", "-L", str(binary)], capture_output=True, text=True, check=True)
    return parse_otool_deps(proc.stdout)


def parse_otool_minos(output: str) -> str | None:
    in_build = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("cmd "):
            in_build = stripped == "cmd LC_BUILD_VERSION"
            continue
        if in_build and stripped.startswith("minos "):
            return stripped.split(None, 1)[1].strip()
    return None


def version_tuple(ver: str) -> tuple[int, ...]:
    return tuple(int(part) for part in ver.split(".") if part.isdecimal())


def max_tree_minos(targets: list[Path]) -> str | None:
    highest = None
    for target in targets:
        proc = subprocess.run(["otool", "-l", str(target)], capture_output=True, text=True, check=True)
        minos = parse_otool_minos(proc.stdout)
        if minos and (highest is None or version_tuple(minos) > version_tuple(highest)):
            highest = minos
    return highest


def parse_otool_rpaths(output: str) -> list[str]:
    rpaths = []
    in_rpath = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("cmd "):
            in_rpath = stripped == "cmd LC_RPATH"
            continue
        if in_rpath and stripped.startswith("path "):
            path_val = stripped.removeprefix("path ").rsplit(" (offset ", 1)[0].strip()
            if path_val:
                rpaths.append(path_val)
    return rpaths


def otool_rpaths(binary: Path) -> list[str]:
    proc = subprocess.run(["otool", "-l", str(binary)], capture_output=True, text=True, check=True)
    return parse_otool_rpaths(proc.stdout)


def is_forbidden_dylib(name: str) -> bool:
    return name.lower().startswith(FORBIDDEN_DYLIB_PREFIXES)


def is_external_rpath(rpath: str) -> bool:
    if rpath in ("@loader_path", "@executable_path"):
        return False
    if rpath.startswith("/"):
        directory = Path(os.path.normpath(rpath))
        return not any(directory.is_relative_to(root) for root in SYSTEM_LIB_PREFIXES)
    for token in ("@loader_path/", "@executable_path/"):
        if rpath.startswith(token):
            depth = 0
            for part in rpath.removeprefix(token).split("/"):
                if not part or part == ".":
                    continue
                depth += -1 if part == ".." else 1
                if depth < -1:
                    return True
            return False
    return True


def is_system_lib(dep: str) -> bool:
    return dep.startswith(SYSTEM_LIB_PREFIXES)


def resolve_dep_path(dep: str, referencing_binary: Path, prefix: Path, search_dirs: list[Path]) -> Path:
    if dep.startswith("@executable_path/"):
        rel = dep.removeprefix("@executable_path/")
        cand = (prefix / "bin" / rel).resolve()
        if cand.is_file():
            return cand
    if dep.startswith("@loader_path/"):
        rel = dep.removeprefix("@loader_path/")
        cand = (referencing_binary.parent / rel).resolve()
        if cand.is_file():
            return cand
    if dep.startswith("@rpath/"):
        name = Path(dep.removeprefix("@rpath/")).name
        for directory in search_dirs:
            cand = (directory / name).resolve()
            if cand.is_file():
                return cand
    direct = Path(dep)
    if direct.is_file():
        return direct.resolve()
    name = Path(dep).name
    for directory in search_dirs:
        cand = (directory / name).resolve()
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"无法定位动态库依赖：{dep}（引用自 {referencing_binary}）")


def should_keep_share_entry(name: str) -> bool:
    if name in ("keymaps", "edk2-licenses.txt"):
        return True
    if name.startswith("edk2-aarch64") or name.startswith("efi-virtio"):
        return True
    return not any(name.startswith(prefix) for prefix in DROP_SHARE_PREFIXES)


def bundle_and_rewrite_macho(stage: Path, prefix: Path) -> list[str]:
    bin_dir = stage / "bin"
    lib_dir = stage / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    search_dirs = [prefix / "lib", Path("/opt/homebrew/lib"), Path("/usr/local/lib")]

    # Map basename -> staged Path; queue of (staged_binary, original_source_binary, is_bin)
    bundled: dict[str, Path] = {}
    queue: list[tuple[Path, Path, bool]] = [
        (bin_dir / name, prefix / "bin" / name, True) for name in KEEP_BINARIES
    ]
    processed: set[Path] = set()

    while queue:
        staged_target, orig_source, is_bin = queue.pop(0)
        if staged_target in processed:
            continue
        processed.add(staged_target)
        staged_target.chmod(staged_target.stat().st_mode | 0o200)
        deps = otool_deps(orig_source)
        # Skip first entry for dylibs if it equals the dylib's own install name
        rewrites: list[tuple[str, str]] = []
        for idx, dep in enumerate(deps):
            if is_system_lib(dep):
                continue
            if not is_bin and idx == 0 and Path(dep).name == staged_target.name:
                continue
            dep_name = Path(dep).name
            if is_forbidden_dylib(dep_name):
                raise RuntimeError(
                    f"打包校验失败：{staged_target.name} 链接了 SDL 动态库 {dep_name}（{dep}）。"
                    "请使用 --disable-sdl --disable-sdl-image 重新编译 Meta QEMU。"
                    "setup --build-qemu 会复用已通过版本检查的安装。请在仓库根目录使用空数据目录重新构建并打包：\n"
                    'qemu_build_home=$(mktemp -d) &&\n'
                    'env -u QEMU_BINARY_DIR CF_DATA_HOME="$qemu_build_home" python3 -B cfctl.py setup --build-qemu &&\n'
                    'python3 -B scripts/package_qemu.py --prefix "$qemu_build_home/qemu-install" '
                    '--out "$qemu_build_home/qemu.tar.gz"'
                )
            resolved = resolve_dep_path(dep, orig_source, prefix, search_dirs)
            staged_lib = lib_dir / dep_name
            if dep_name not in bundled:
                shutil.copy2(resolved, staged_lib)
                staged_lib.chmod(0o755)
                bundled[dep_name] = staged_lib
                queue.append((staged_lib, resolved, False))
            new_ref = f"@loader_path/../lib/{dep_name}" if is_bin else f"@loader_path/{dep_name}"
            if dep != new_ref:
                rewrites.append((dep, new_ref))

        if not is_bin:
            subprocess.run(
                ["install_name_tool", "-id", f"@loader_path/{staged_target.name}", str(staged_target)],
                check=True,
                capture_output=True,
            )
        for old_ref, new_ref in rewrites:
            subprocess.run(
                ["install_name_tool", "-change", old_ref, new_ref, str(staged_target)],
                check=True,
                capture_output=True,
            )
        for rpath in otool_rpaths(staged_target):
            if is_external_rpath(rpath):
                subprocess.run(
                    ["install_name_tool", "-delete_rpath", rpath, str(staged_target)],
                    check=True,
                    capture_output=True,
                )

    # Verify zero non-system / non-@loader_path dependencies and zero external rpaths remain.
    for target in [*(bin_dir / n for n in KEEP_BINARIES), *bundled.values()]:
        for dep in otool_deps(target):
            if is_system_lib(dep) or dep.startswith("@loader_path/"):
                continue
            raise RuntimeError(f"打包校验失败：{target.name} 仍包含外部绝对依赖 {dep}")
        for rpath in otool_rpaths(target):
            if is_external_rpath(rpath):
                raise RuntimeError(f"打包校验失败：{target.name} 仍包含外部 LC_RPATH {rpath}")

    return sorted(bundled)


def codesign_staged_tree(stage: Path):
    bin_dir = stage / "bin"
    lib_dir = stage / "lib"
    with tempfile.NamedTemporaryFile("w", suffix=".plist", delete=False, encoding="utf-8") as pf:
        pf.write(HVF_ENTITLEMENTS_PLIST)
        entitlements = Path(pf.name)
    try:
        for dylib in sorted(lib_dir.glob("*.dylib")):
            subprocess.run(["codesign", "--force", "--sign", "-", str(dylib)], check=True, capture_output=True)
        subprocess.run(["codesign", "--force", "--sign", "-", str(bin_dir / "qemu-img")], check=True, capture_output=True)
        subprocess.run(
            ["codesign", "--force", "--sign", "-", "--entitlements", str(entitlements),
             str(bin_dir / "qemu-system-aarch64")],
            check=True,
            capture_output=True,
        )
        for binary in (bin_dir / "qemu-system-aarch64", bin_dir / "qemu-img"):
            subprocess.run(["codesign", "--verify", "--strict", str(binary)], check=True, capture_output=True)
    finally:
        entitlements.unlink(missing_ok=True)


def package_qemu(prefix: Path, output: Path, *, commit: str, version: str = "9.2.3",
                 patch_file: Path | None = None, max_minos: str | None = None):
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise RuntimeError("当前仅支持在 Apple Silicon macOS 上打包 darwin-arm64 Meta QEMU")
    prefix = prefix.resolve()
    for name in KEEP_BINARIES:
        if not (prefix / "bin" / name).is_file():
            raise FileNotFoundError(f"缺少 QEMU 二进制：{prefix / 'bin' / name}")

    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cf-qemu-pkg-") as tmp:
        stage = Path(tmp) / "qemu-install"
        (stage / "bin").mkdir(parents=True)
        (stage / "lib").mkdir(parents=True)
        for name in KEEP_BINARIES:
            shutil.copy2(prefix / "bin" / name, stage / "bin" / name)

        share_src = prefix / "share/qemu"
        if share_src.is_dir():
            share_dst = stage / "share/qemu"
            share_dst.mkdir(parents=True)
            for item in sorted(share_src.iterdir()):
                if not should_keep_share_entry(item.name):
                    continue
                dst = share_dst / item.name
                if item.is_dir():
                    shutil.copytree(item, dst)
                else:
                    shutil.copy2(item, dst)

        bundled_libs = bundle_and_rewrite_macho(stage, prefix)
        all_macho = [*(stage / "bin" / n for n in KEEP_BINARIES), *(stage / "lib" / lib for lib in bundled_libs)]
        min_macos = max_tree_minos(all_macho)
        if max_minos and min_macos and version_tuple(min_macos) > version_tuple(max_minos):
            raise RuntimeError(
                f"打包校验失败：产物最低 macOS 要求为 {min_macos}，超出允许上限 {max_minos}（请改在 macOS {max_minos} 宿主构建）"
            )
        codesign_staged_tree(stage)

        # Smoke-test the completely self-contained binaries from the temp dir.
        vm_ver = subprocess.run([str(stage / "bin/qemu-system-aarch64"), "--version"],
                                capture_output=True, text=True, check=True).stdout.splitlines()[0]
        img_ver = subprocess.run([str(stage / "bin/qemu-img"), "--version"],
                                 capture_output=True, text=True, check=True).stdout.splitlines()[0]

        patch_sha = sha256_file(patch_file) if patch_file and patch_file.is_file() else None
        metadata = {
            "version": version,
            "commit": commit,
            "patch_sha256": patch_sha,
            "arch": "darwin-arm64",
            "min_macos": min_macos,
            "qemu_version_line": vm_ver,
            "qemu_img_version_line": img_ver,
            "bundled_dylibs": bundled_libs,
            "license": "GPL-2.0-only (QEMU) + bundled LGPL/BSD/MIT libraries; source commit pinned in metadata",
        }
        (stage / "BUILD_INFO.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        part = output.with_name(output.name + ".tmp")
        try:
            with tarfile.open(part, "w:gz") as tar:
                for path in sorted(stage.rglob("*")):
                    tar.add(path, arcname=path.relative_to(stage), recursive=False)
            part.replace(output)
        finally:
            part.unlink(missing_ok=True)

    digest = sha256_file(output)
    manifest = {
        **metadata,
        "filename": output.name,
        "sha256": digest,
        "bytes": output.stat().st_size,
    }
    manifest_path = output.with_suffix(output.suffix + ".json")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest, manifest_path


def main():
    dist = json.loads((ROOT / "manifests/dist.json").read_text(encoding="utf-8"))
    qemu_meta = dist["qemu"]
    default_prefix = data_home(root=ROOT) / "qemu-install"
    default_out = Path(qemu_meta["darwin_arm64"]["filename"])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=default_prefix, help="已安装的 Meta QEMU 前缀目录")
    parser.add_argument("--out", type=Path, default=default_out, help="输出 tar.gz 路径")
    parser.add_argument("--commit", default=qemu_meta["commit"], help="QEMU 源码固定提交")
    parser.add_argument("--version", default=qemu_meta["version"], help="QEMU 版本号")
    parser.add_argument("--patch", type=Path, default=ROOT / "patches/qemu-cocoa-quit-trace.patch")
    parser.add_argument("--max-minos", default=None, help="可选：限制产物允许的最高 minos（如 15.9）")
    args = parser.parse_args()
    manifest, manifest_path = package_qemu(
        args.prefix, args.out, commit=args.commit, version=args.version,
        patch_file=args.patch, max_minos=args.max_minos,
    )
    print(json.dumps({"manifest": manifest, "manifest_path": str(manifest_path)}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
