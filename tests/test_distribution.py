import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import cf_paths
import cfctl
import desktop_windows
import setup_env

ROOT = Path(cfctl.__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
import package_aosp_tools  # noqa: E402
import package_qemu  # noqa: E402
import upload_dist_assets  # noqa: E402


def make_tar_gz(path: Path, files: dict[str, bytes], *, symlinks: dict[str, str] | None = None):
    with tarfile.open(path, "w:gz") as tar:
        for rel, content in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(content)
            info.mode = 0o755 if rel.startswith("bin/") else 0o644
            tar.addfile(info, io.BytesIO(content))
        for rel, linkname in (symlinks or {}).items():
            info = tarfile.TarInfo(name=rel)
            info.type = tarfile.SYMTYPE
            info.linkname = linkname
            tar.addfile(info)


class DistributionAndDataHomeTests(unittest.TestCase):
    def test_darwin_shell_and_host_find_the_same_qemu(self):
        from cvd_host import CvdHost
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = dict(os.environ, CF_DATA_HOME=str(root / "data home"))
            env.pop("QEMU_BINARY_DIR", None)
            qbin = cf_paths.qemu_bin_dir(env=env)
            qbin.mkdir(parents=True)
            vm = qbin / "qemu-system-aarch64"
            vm.write_text('#!/bin/sh\nprintf "%s" "$0"\n')
            vm.chmod(0o755)
            output = subprocess.check_output([str(ROOT / "cf.sh"), "hvf"], env=env, text=True)
            self.assertEqual(output, str(vm))
            host = CvdHost(root / "run-darwin")
            with patch("cvd_host.platform.system", return_value="Darwin"), patch("cvd_host.QEMU", qbin):
                child_env = host.environment()
            self.assertEqual(child_env["HOME"], str(host.run))
            self.assertEqual(child_env["QEMU_BINARY_DIR"], str(qbin))

    def test_data_home_precedence_override_legacy_and_os_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo_clean = root / "clean-repo"
            repo_clean.mkdir()
            fake_home = root / "user-home"
            fake_home.mkdir()

            # Fresh checkout without .local-cf defaults to OS standard data dir.
            self.assertEqual(
                cf_paths.data_home(root=repo_clean, platform="darwin", env={}, home_dir=fake_home),
                (fake_home / "Library/Application Support/CuttlefishMac").resolve(),
            )
            self.assertEqual(
                cf_paths.data_home(root=repo_clean, platform="linux", env={}, home_dir=fake_home),
                (fake_home / ".local/share/cuttlefish-mac").resolve(),
            )
            xdg_dir = root / "custom-xdg"
            self.assertEqual(
                cf_paths.data_home(
                    root=repo_clean, platform="linux", env={"XDG_DATA_HOME": str(xdg_dir)}, home_dir=fake_home
                ),
                (xdg_dir / "cuttlefish-mac").resolve(),
            )

            # Existing .local-cf stays automatically active for backwards compatibility.
            legacy = repo_clean / ".local-cf"
            legacy.mkdir()
            self.assertEqual(
                cf_paths.data_home(root=repo_clean, platform="darwin", env={}, home_dir=fake_home),
                legacy.resolve(),
            )

            # Explicit CF_DATA_HOME always wins even when .local-cf exists.
            explicit = root / "explicit-data"
            self.assertEqual(
                cf_paths.data_home(
                    root=repo_clean, platform="darwin", env={"CF_DATA_HOME": str(explicit)}, home_dir=fake_home
                ),
                explicit.resolve(),
            )

            # Menubar config propagates CF_DATA_HOME so Finder launches see the same data dir.
            with patch.dict(os.environ, {"CF_DATA_HOME": str(explicit)}):
                cfg = desktop_windows._menubar_config("my-phone")
            self.assertEqual(cfg["env"]["CF_DATA_HOME"], str(explicit))

    def test_migrate_legacy_data_moves_safely_and_guards_running_or_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "repo/.local-cf"
            dst = root / "user-data/CuttlefishMac"
            (src / "instances/my-phone").mkdir(parents=True)
            (src / "instances/my-phone/instance.json").write_text('{"port": 16523}\n')
            (src / "guest").mkdir()
            (src / "guest/cache.zip").write_bytes(b"zip")

            # Running VM (qemu.pid) must block migration.
            pidfile = src / "instances/my-phone/qemu.pid"
            pidfile.write_text("99999")
            with self.assertRaisesRegex(RuntimeError, "仍在运行|qemu.pid"):
                setup_env.migrate_legacy_data(src=src, dst=dst)
            pidfile.unlink()

            # Destination conflict must block migration without partial moves.
            (dst / "guest").mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, "已存在同名条目"):
                setup_env.migrate_legacy_data(src=src, dst=dst)
            self.assertTrue((src / "instances/my-phone/instance.json").is_file())
            (dst / "guest").rmdir()

            # Clean migration moves entries and removes empty legacy dir.
            result = setup_env.migrate_legacy_data(src=src, dst=dst)
            self.assertTrue(result["migrated"])
            self.assertEqual(sorted(result["moved"]), ["guest", "instances"])
            self.assertFalse(src.exists())
            self.assertTrue((dst / "instances/my-phone/instance.json").is_file())
            self.assertTrue((dst / "guest/cache.zip").is_file())

            # Second run when legacy dir is gone returns migrated=False cleanly.
            again = setup_env.migrate_legacy_data(src=src, dst=dst)
            self.assertFalse(again["migrated"])
            self.assertEqual(again["reason"], "legacy_not_found")

            # Symlink legacy directory is refused.
            link = root / "repo/.local-cf-link"
            link.symlink_to(dst)
            with self.assertRaisesRegex(RuntimeError, "软链接"):
                setup_env.migrate_legacy_data(src=link, dst=root / "other")

            # CLI rejects combining --migrate-data with other setup flags.
            with self.assertRaisesRegex(ValueError, "--migrate-data"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--migrate-data", "--check-only"]))

    def test_dist_manifest_and_guest_image_mirror_failover(self):
        manifest = setup_env.load_dist_manifest()
        self.assertEqual(manifest["guest_image"]["build"], setup_env.DEFAULT_GUEST_BUILD)
        self.assertEqual(manifest["guest_image"]["sha256"], setup_env.DEFAULT_GUEST_SHA256)
        self.assertEqual(manifest["qemu"]["commit"], setup_env.QEMU_COMMIT)

        payload = b"valid-guest-image-bytes"
        expected = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            guest_dir = Path(tmp) / "guest"
            seen_urls = []

            def fake_curl(cmd, **kwargs):
                url = cmd[-1]
                out = Path(cmd[cmd.index("-o") + 1])
                seen_urls.append(url)
                if url == "https://mirror-1.example/img.zip":
                    out.write_bytes(b"404")
                    return MagicMock(returncode=22)
                if url == "https://mirror-2.example/img.zip":
                    out.write_bytes(b"corrupt-payload")
                    return MagicMock(returncode=0)
                out.write_bytes(payload)
                return MagicMock(returncode=0)

            with patch("setup_env.find_binary", return_value="/usr/bin/curl"), \
                    patch("setup_env.shutil.disk_usage", return_value=MagicMock(free=2 * 1024 ** 3)), \
                    patch("setup_env.subprocess.run", side_effect=fake_curl):
                target, info = setup_env.download_guest_image(
                    dest_dir=guest_dir,
                    expected_sha256=expected,
                    urls=[
                        "https://mirror-1.example/img.zip",
                        "https://mirror-2.example/img.zip",
                        "https://upstream.example/img.zip",
                    ],
                )
            self.assertEqual(seen_urls, [
                "https://mirror-1.example/img.zip",
                "https://mirror-2.example/img.zip",
                "https://upstream.example/img.zip",
            ])
            self.assertEqual(target.read_bytes(), payload)
            self.assertEqual(info["url"], "https://upstream.example/img.zip")

    def test_migration_preflight_preserves_mounts_and_cvd_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp).resolve() / ".local-cf", Path(tmp) / "new"
            (src / "guest").mkdir(parents=True)
            mount = src / "volumes/aosp-volume"
            mount.mkdir(parents=True)
            with patch.object(Path, "is_mount", lambda p: p == mount):
                with self.assertRaisesRegex(RuntimeError, "卸载"):
                    setup_env.migrate_legacy_data(src, dst)
            self.assertFalse(dst.exists())
            self.assertTrue(mount.is_dir())
            for name in ("run-darwin", "run-linux", "custom/cuttlefish/assembly"):
                with self.subTest(name=name):
                    runtime = src / name
                    runtime.mkdir(parents=True)
                    config = runtime / "cuttlefish_config.json"
                    config.write_text(str(runtime))
                    with self.assertRaisesRegex(RuntimeError, "宿主"):
                        setup_env.migrate_legacy_data(src, dst)
                    self.assertEqual(config.read_text(), str(runtime))
                    self.assertTrue((src / "guest").is_dir())
                    self.assertFalse(dst.exists())
                    config.unlink()
                    runtime.rmdir()

    def test_failed_migration_restores_previous_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / ".local-cf", Path(tmp) / "target"
            src.mkdir()
            dst.mkdir()
            for name in ("a", "b"):
                (src / name).write_text(name)
            rename = Path.rename
            def fail_second(path, target):
                if path.name == "b":
                    raise OSError("rename failed")
                return rename(path, target)
            with patch.object(Path, "rename", fail_second), self.assertRaises(OSError):
                setup_env.migrate_legacy_data(src, dst)
            self.assertEqual(list(dst.iterdir()), [])
            self.assertEqual([p.read_text() for p in sorted(src.iterdir())], ["a", "b"])

    def test_migration_rejects_linux_bind_mount_and_cross_volume_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp).resolve() / "old data", Path(tmp).resolve() / "new"
            src.mkdir()
            dst.mkdir()
            data = src / "guest"
            data.write_text("keep")
            bind = os.fsencode(src / "volume").replace(b" ", br"\040")
            mountinfo = b"42 21 8:1 /source " + bind + b" rw - ext4 /dev/test rw\n"
            with patch.object(sys, "platform", "linux"), patch.object(Path, "read_bytes", return_value=mountinfo):
                with self.assertRaisesRegex(RuntimeError, "挂载点"):
                    setup_env.migrate_legacy_data(src, dst)
            stat = Path.stat

            def other_volume(path, *args, **kwargs):
                result = stat(path, *args, **kwargs)
                if path == dst:
                    return MagicMock(st_mode=result.st_mode, st_dev=result.st_dev + 1)
                return result

            with patch.object(Path, "stat", other_volume), self.assertRaisesRegex(RuntimeError, "同一卷"):
                setup_env.migrate_legacy_data(src, dst)
            self.assertEqual(data.read_text(), "keep")
            self.assertEqual(list(dst.iterdir()), [])

    def test_ensure_aosp_tools_uses_mirror_archive_and_falls_back_to_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "aosp-tools.tar.gz"
            make_tar_gz(archive, {
                "external/avb/avbtool.py": b"# avb\n",
                "system/tools/mkbootimg/unpack_bootimg.py": b"# mkbootimg\n",
            })
            sha = hashlib.sha256(archive.read_bytes()).hexdigest()

            def fake_curl(cmd, **kwargs):
                out = Path(cmd[cmd.index("-o") + 1])
                out.write_bytes(archive.read_bytes())
                return MagicMock(returncode=0)

            aosp1 = root / "aosp-from-mirror"
            with patch("setup_env.find_binary", side_effect=lambda name: f"/usr/bin/{name}"), \
                    patch("setup_env.subprocess.run", side_effect=fake_curl):
                res = setup_env.ensure_aosp_tools(
                    aosp1, archive_urls=["https://mirror.example/tools.tar.gz"], archive_sha256=sha
                )
            self.assertEqual(len(res), 2)
            self.assertTrue(all(item.get("source") == "archive" for item in res))
            self.assertTrue((aosp1 / "external/avb/avbtool.py").is_file())
            self.assertTrue((aosp1 / "system/tools/mkbootimg/unpack_bootimg.py").is_file())

            # Bad checksum on mirror falls back cleanly to git clone.
            aosp2 = root / "aosp-fallback"
            git_calls = []

            def fake_subproc(cmd, **kwargs):
                if cmd[0].endswith("curl"):
                    out = Path(cmd[cmd.index("-o") + 1])
                    out.write_bytes(b"corrupt")
                    return MagicMock(returncode=0)
                git_calls.append(cmd)
                dest = Path(cmd[-1])
                dest.mkdir(parents=True, exist_ok=True)
                marker = "avbtool.py" if "avb" in cmd[-2] else "unpack_bootimg.py"
                (dest / marker).write_text("# cloned\n")
                return MagicMock(returncode=0, stderr="")

            with patch("setup_env.find_binary", side_effect=lambda name: f"/usr/bin/{name}"), \
                    patch("setup_env.subprocess.run", side_effect=fake_subproc):
                res2 = setup_env.ensure_aosp_tools(
                    aosp2, archive_urls=["https://mirror.example/tools.tar.gz"], archive_sha256=sha
                )
            self.assertEqual(len(git_calls), 2)
            self.assertTrue(all(item["downloaded"] for item in res2))

    def test_download_timeout_resumes_on_next_mirror(self):
        for reject_range in (False, True):
            with self.subTest(reject_range=reject_range), tempfile.TemporaryDirectory() as tmp:
                part = Path(tmp) / "image.part"
                urls = ["primary", "secondary"]
                attempts = []
                if reject_range:
                    part.write_bytes(b"old")
                def curl(cmd, **kwargs):
                    attempts.append(cmd[-1])
                    if reject_range and len(attempts) == 1:
                        return MagicMock(returncode=33)
                    if cmd[-1] == "primary":
                        self.assertNotIn("-C", cmd)
                        part.write_bytes(b"part")
                        raise subprocess.TimeoutExpired(cmd, 1)
                    self.assertIn("-C", cmd)
                    self.assertEqual(part.read_bytes(), b"part")
                    with part.open("ab") as stream:
                        stream.write(b"2")
                    return MagicMock(returncode=0)
                sha = hashlib.sha256(b"part2").hexdigest()
                with patch("setup_env.find_binary", return_value="curl"), patch("setup_env.subprocess.run", curl):
                    result = setup_env._download_file_from_urls(urls, part, expected_sha256=sha, label="test")
                self.assertEqual(result, (sha, "secondary", True))
                self.assertEqual(attempts, ["primary"] * (1 + reject_range) + ["secondary"])

    def test_release_upload_preflights_all_assets_and_preserves_existing_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            new, published = Path(tmp) / "new", Path(tmp) / "published"
            new.write_bytes(b"new")
            published.write_bytes(b"release")
            asset = {"name": published.name, "digest": "sha256:" + hashlib.sha256(b"release").hexdigest()}
            def gh_read(cmd, **kwargs):
                return json.dumps([[], [asset]]) if "--paginate" in cmd else "123"
            with patch("upload_dist_assets.subprocess.check_output", gh_read), \
                    patch("upload_dist_assets.subprocess.run") as upload:
                upload_dist_assets.upload_assets("v1", [published])
                upload.assert_not_called()
                upload_dist_assets.upload_assets("v1", [new, published])
                upload.assert_called_once_with(["gh", "release", "upload", "--", "v1", str(new)], check=True)
                upload.reset_mock()
                published.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "新标签"):
                    upload_dist_assets.upload_assets("v1", [new, published])
                upload.assert_not_called()

    def test_extraction_explicitly_applies_data_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "data.tar.gz"
            make_tar_gz(archive, {"bin/tool": b"data"}, symlinks={"bin/alias": "tool"})
            extract = tarfile.TarFile.extractall
            with patch.object(tarfile.TarFile, "extractall", autospec=True, side_effect=extract) as call:
                setup_env._safe_extract_tar(archive, root / "out")
            self.assertEqual(call.call_args.kwargs["filter"], "data")
            self.assertEqual((root / "out/bin/alias").read_bytes(), b"data")

    def test_safe_extract_tar_rejects_traversal_and_escaping_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evil1 = root / "traversal.tar.gz"
            make_tar_gz(evil1, {"../escape.txt": b"bad"})
            with self.assertRaisesRegex(ValueError, "非法路径"):
                setup_env._safe_extract_tar(evil1, root / "out1")

            evil2 = root / "symlink.tar.gz"
            make_tar_gz(evil2, {}, symlinks={"bin/link": "../../../../etc/passwd"})
            with self.assertRaisesRegex(ValueError, "链接越界"):
                setup_env._safe_extract_tar(evil2, root / "out2")

    def test_install_prebuilt_qemu_from_local_archive_and_sha_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            local = root / "data-home"
            qbin = local / "qemu-install/bin"
            archive = root / "qemu.tar.gz"
            make_tar_gz(archive, {
                "bin/qemu-system-aarch64": b"#!/bin/sh\necho 'QEMU emulator version 9.2.3'\n",
                "bin/qemu-img": b"#!/bin/sh\necho 'qemu-img version 9.2.3'\n",
                "lib/libslirp.0.dylib": b"dylib",
            })
            sha = hashlib.sha256(archive.read_bytes()).hexdigest()

            with patch.object(setup_env.sys, "platform", "darwin"), \
                    patch.object(setup_env, "LOCAL", local), \
                    patch.object(setup_env, "QEMU", qbin), \
                    patch("setup_env.shutil.disk_usage", return_value=MagicMock(free=5 * 1024 ** 3)):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    setup_env.install_prebuilt_qemu(archive=archive, expected_sha256="0" * 64)
                with patch.object(setup_env, "DEFAULT_QEMU_ARCHIVE_SHA256", ""):
                    with self.assertRaisesRegex(ValueError, "必须提供 SHA-256"):
                        setup_env.install_prebuilt_qemu(urls=["https://example.invalid/qemu.tar.gz"])

                external = root / "shared/bin"
                external.mkdir(parents=True)
                marker = external / "other-tool"
                marker.write_text("keep")
                with patch.object(setup_env, "QEMU", external), self.assertRaisesRegex(RuntimeError, "QEMU_BINARY_DIR"):
                    setup_env.install_prebuilt_qemu(archive=archive, expected_sha256=sha)
                self.assertEqual(marker.read_text(), "keep")

                qbin.mkdir(parents=True)
                old = qbin / "qemu-img"
                old.write_text("previous")
                with patch("setup_env.check_qemu", return_value={"ok": False}), \
                        self.assertRaisesRegex(RuntimeError, "安装后校验"):
                    setup_env.install_prebuilt_qemu(archive=archive, expected_sha256=sha)
                self.assertEqual(old.read_text(), "previous")

                info = setup_env.install_prebuilt_qemu(archive=archive, expected_sha256=sha)
                self.assertTrue(info["ok"])
                self.assertTrue(info["prebuilt"])
                self.assertFalse(info["skipped"])
                self.assertEqual(info["sha256"], sha)
                self.assertTrue((qbin / "qemu-system-aarch64").is_file())
                self.assertTrue((local / "qemu-install/lib/libslirp.0.dylib").is_file())

                # Re-running skips when QEMU is already ready.
                skipped = setup_env.install_prebuilt_qemu(archive=archive, expected_sha256=sha)
                self.assertTrue(skipped["skipped"])

    def test_package_scripts_helpers_and_aosp_tools_packaging(self):
        sample_otool = (
            "/tmp/qemu-system-aarch64:\n"
            "\t@executable_path/../lib/libslirp.0.dylib (compatibility version 0.0.0)\n"
            "\t/opt/homebrew/opt/glib/lib/libglib-2.0.0.dylib (compatibility version 9001.0.0)\n"
            "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
        )
        self.assertEqual(
            package_qemu.parse_otool_deps(sample_otool),
            [
                "@executable_path/../lib/libslirp.0.dylib",
                "/opt/homebrew/opt/glib/lib/libglib-2.0.0.dylib",
                "/usr/lib/libSystem.B.dylib",
            ],
        )
        self.assertTrue(package_qemu.should_keep_share_entry("edk2-aarch64-code.fd"))
        self.assertTrue(package_qemu.should_keep_share_entry("keymaps"))
        self.assertFalse(package_qemu.should_keep_share_entry("edk2-x86_64-code.fd"))
        self.assertFalse(package_qemu.should_keep_share_entry("edk2-riscv-code.fd"))
        sample_otool_l = (
            "Load command 9\n"
            "      cmd LC_BUILD_VERSION\n"
            "  cmdsize 32\n"
            " platform 1\n"
            "    minos 15.0\n"
            "      sdk 15.4\n"
        )
        self.assertEqual(package_qemu.parse_otool_minos(sample_otool_l), "15.0")
        self.assertLess(package_qemu.version_tuple("15.0"), package_qemu.version_tuple("27.0"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            aosp = root / "aosp"
            (aosp / "external/avb/.git").mkdir(parents=True)
            (aosp / "external/avb/.git/HEAD").write_text("ref: refs/heads/main\n")
            (aosp / "external/avb/avbtool.py").write_text("# avb\n")
            (aosp / "external/avb/sub/__pycache__").mkdir(parents=True)
            (aosp / "external/avb/sub/__pycache__/cached.pyc").write_bytes(b"pyc")
            (aosp / "external/avb/sub/tool.py").write_text("# sub\n")
            (aosp / "system/tools/mkbootimg/__pycache__").mkdir(parents=True)
            (aosp / "system/tools/mkbootimg/__pycache__/x.pyc").write_bytes(b"pyc")
            (aosp / "system/tools/mkbootimg/unpack_bootimg.py").write_text("# unpack\n")

            out = root / "dist/aosp-tools.tar.gz"
            manifest, mpath = package_aosp_tools.package_aosp_tools(
                aosp,
                out,
                tag="android-16.0.0_r1",
                repos=setup_env.load_dist_manifest()["aosp_tools"]["repos"],
            )
            self.assertTrue(out.is_file())
            self.assertTrue(mpath.is_file())
            self.assertEqual(manifest["files_count"], 3)
            with tarfile.open(out, "r:gz") as tar:
                names = tar.getnames()
            self.assertIn("external/avb/avbtool.py", names)
            self.assertEqual(names.count("external/avb/sub/tool.py"), 1)
            self.assertEqual(len(names), len(set(names)))
            self.assertIn("system/tools/mkbootimg/unpack_bootimg.py", names)
            self.assertFalse(any(".git" in n or "__pycache__" in n for n in names))

    def test_qemu_archive_contains_each_member_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefix = root / "qemu"
            (prefix / "bin").mkdir(parents=True)
            for name in package_qemu.KEEP_BINARIES:
                tool = prefix / "bin" / name
                tool.write_text("#!/bin/sh\necho 9.2.3\n")
                tool.chmod(0o755)
            keymaps = prefix / "share/qemu/keymaps"
            keymaps.mkdir(parents=True)
            (keymaps / "en-us").write_text("test")
            archive = root / "qemu.tar.gz"
            with patch.object(sys, "platform", "darwin"), patch("package_qemu.platform.machine", return_value="arm64"), \
                    patch("package_qemu.bundle_and_rewrite_macho", return_value=[]), \
                    patch("package_qemu.max_tree_minos", return_value="15.0"), patch("package_qemu.codesign_staged_tree"):
                package_qemu.package_qemu(prefix, archive, commit=setup_env.QEMU_COMMIT)
            with tarfile.open(archive) as tar:
                names = tar.getnames()
            self.assertIn("share/qemu/keymaps/en-us", names)
            self.assertEqual(len(names), len(set(names)))

    def test_absolute_rpaths_use_normalized_system_directory_boundaries(self):
        for rpath in ("/usr/lib", "/usr/lib/", "/System/Library", "/System/Library/./Frameworks",
                      "/usr/lib/swift/../swift"):
            with self.subTest(rpath=rpath):
                self.assertFalse(package_qemu.is_external_rpath(rpath))
        for rpath in ("/usr/lib/../../opt/homebrew/lib", "/System/Library/../Volumes",
                      "/usr/libexec", "/System/LibraryExtras"):
            with self.subTest(rpath=rpath):
                self.assertTrue(package_qemu.is_external_rpath(rpath))

    def test_package_qemu_rejects_remaining_external_rpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage / "bin").mkdir()
            for name in package_qemu.KEEP_BINARIES:
                (stage / "bin" / name).touch()
            rpath = "/usr/lib/../../opt/homebrew/lib"
            with patch("package_qemu.otool_deps", return_value=[]), \
                    patch("package_qemu.otool_rpaths", return_value=[rpath]), \
                    patch("package_qemu.subprocess.run"):
                with self.assertRaisesRegex(RuntimeError, "仍包含外部 LC_RPATH") as error:
                    package_qemu.bundle_and_rewrite_macho(stage, stage)
                self.assertIn(rpath, str(error.exception))

    def test_package_qemu_rejects_sdl_deps_and_strips_external_rpaths(self):
        sample_otool_rpath = (
            "Load command 20\n"
            "          cmd LC_RPATH\n"
            "      cmdsize 56\n"
            "         path /opt/homebrew/Cellar/jpeg-turbo/3.2.1/lib (offset 12)\n"
            "Load command 21\n"
            "          cmd LC_RPATH\n"
            "      cmdsize 56\n"
            "         path @loader_path/../../../../opt/sdl3/lib (offset 12)\n"
            "Load command 22\n"
            "          cmd LC_RPATH\n"
            "      cmdsize 32\n"
            "         path @loader_path/../lib (offset 12)\n"
        )
        self.assertEqual(
            package_qemu.parse_otool_rpaths(sample_otool_rpath),
            [
                "/opt/homebrew/Cellar/jpeg-turbo/3.2.1/lib",
                "@loader_path/../../../../opt/sdl3/lib",
                "@loader_path/../lib",
            ],
        )
        self.assertTrue(package_qemu.is_forbidden_dylib("libSDL2-2.0.0.dylib"))
        self.assertTrue(package_qemu.is_forbidden_dylib("libSDL3.0.dylib"))
        self.assertFalse(package_qemu.is_forbidden_dylib("libglib-2.0.0.dylib"))
        self.assertTrue(package_qemu.is_external_rpath("/opt/homebrew/lib"))
        self.assertTrue(package_qemu.is_external_rpath("@loader_path/../../../../opt/sdl3/lib"))
        self.assertTrue(package_qemu.is_external_rpath("relative/lib"))
        self.assertFalse(package_qemu.is_external_rpath("@loader_path/../lib"))
        self.assertFalse(package_qemu.is_external_rpath("@loader_path/subprojects/slirp"))
        self.assertFalse(package_qemu.is_external_rpath("/usr/lib/swift"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefix = root / "prefix"
            stage = root / "stage"
            for base in (prefix, stage):
                (base / "bin").mkdir(parents=True)
                (base / "lib").mkdir(parents=True)
                for name in package_qemu.KEEP_BINARIES:
                    (base / "bin" / name).write_bytes(b"macho")

            # Linking libSDL2 (e.g. Homebrew sdl2-compat) must fail fast before smoke tests.
            def deps_with_sdl(path: Path):
                if path.name == "qemu-system-aarch64":
                    return ["/opt/homebrew/opt/sdl2/lib/libSDL2-2.0.0.dylib"]
                return ["/usr/lib/libSystem.B.dylib"]

            with patch("package_qemu.otool_deps", side_effect=deps_with_sdl):
                with self.assertRaisesRegex(RuntimeError, "libSDL2-2.0.0.dylib.*--disable-sdl"):
                    package_qemu.bundle_and_rewrite_macho(stage, prefix)

            # External LC_RPATH entries are stripped via install_name_tool -delete_rpath.
            deleted_rpaths: list[tuple[str, str]] = []
            rpaths_state: dict[str, list[str]] = {
                "qemu-system-aarch64": ["/opt/homebrew/lib", "@loader_path/subprojects/slirp"],
                "qemu-img": ["/opt/homebrew/Cellar/glib/2.90.0/lib", "/usr/lib/../../opt/homebrew/lib",
                             "/usr/lib", "/System/Library"],
            }

            def fake_run(cmd, **kwargs):
                if cmd[:2] == ["install_name_tool", "-delete_rpath"]:
                    rpath, target = cmd[2], Path(cmd[3]).name
                    deleted_rpaths.append((target, rpath))
                    rpaths_state[target].remove(rpath)
                return MagicMock(returncode=0)

            with patch("package_qemu.otool_deps", return_value=["/usr/lib/libSystem.B.dylib"]), \
                    patch("package_qemu.otool_rpaths", side_effect=lambda p: list(rpaths_state.get(p.name, []))), \
                    patch("package_qemu.subprocess.run", side_effect=fake_run):
                bundled = package_qemu.bundle_and_rewrite_macho(stage, prefix)
            self.assertEqual(bundled, [])
            self.assertEqual(
                deleted_rpaths,
                [
                    ("qemu-system-aarch64", "/opt/homebrew/lib"),
                    ("qemu-img", "/opt/homebrew/Cellar/glib/2.90.0/lib"),
                    ("qemu-img", "/usr/lib/../../opt/homebrew/lib"),
                ],
            )
            self.assertEqual(rpaths_state["qemu-system-aarch64"], ["@loader_path/subprojects/slirp"])
            self.assertEqual(rpaths_state["qemu-img"], ["/usr/lib", "/System/Library"])


if __name__ == "__main__":
    unittest.main()
