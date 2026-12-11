from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import struct
import tempfile
from threading import Barrier
import unittest
from unittest.mock import MagicMock, patch
import zlib

import cfctl
from cf_api import RequestError, command as api_command
import desktop_windows
from prepare_phone import MIB, SECTOR, write_disk
import setup_env


class SetupTests(unittest.TestCase):
    def test_finder_config_can_find_setup_scrcpy(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "scrcpy"
            binary.touch(mode=0o755)
            with patch.dict(os.environ, {"PATH": tmp}):
                config = desktop_windows._menubar_config("my-phone")
            with patch.dict(os.environ, {"PATH": config["path"]}), patch.object(desktop_windows, "LOCAL", Path(tmp)):
                client, _ = desktop_windows.scrcpy_client()
            self.assertEqual(client, str(binary))

    def test_setup_is_local_only_in_http_api(self):
        with self.assertRaises(RequestError):
            api_command({"args": ["setup", "--check-only"]}, Path("."))

    def test_setup_reports_ready_and_builds_cuttlefish_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / "demo"
            inst.mkdir()
            for fname in ("kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", "persistent.qcow2"):
                (inst / fname).touch()
            app_bundle = Path(tmp) / "Cuttlefish.app"
            with patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.check_brew", return_value={"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}), \
                    patch("setup_env.check_qemu", return_value={"ok": True, "dir": "/qemu", "version": "QEMU 9.2.3"}), \
                    patch("setup_env.check_adb", return_value={"ok": True, "path": "/adb", "version": "adb 36"}), \
                    patch("setup_env.check_scrcpy", return_value={"ok": True, "path": "/scrcpy", "version": "scrcpy 5.0.1"}), \
                    patch("setup_env.check_lz4", return_value={"ok": True, "path": "/lz4", "version": "lz4 1.10"}), \
                    patch("setup_env.shutil.which", return_value="/usr/bin/xcrun"), \
                    patch("setup_env.window_helper", return_value=Path("/tmp/windowctl")) as wh, \
                    patch("setup_env.menubar_app", return_value=app_bundle) as ma, \
                    patch("setup_env.devices", return_value={"demo": (inst, 16525)}):
                report = cfctl.execute(cfctl.parser().parse_args(["setup", "--strict"]))
            self.assertTrue(report["ready"])
            self.assertEqual(report["issues"], [])
            self.assertEqual(report["remediations"], [])
            self.assertEqual(report["checks"]["helpers"]["compiled"]["windowctl"], "/tmp/windowctl")
            self.assertEqual(report["checks"]["helpers"]["compiled"]["menubar_app"], str(app_bundle))
            self.assertEqual(report["checks"]["helpers"]["compiled"]["menubar"],
                             str(app_bundle / "Contents/MacOS/Cuttlefish"))
            self.assertTrue(any(str(app_bundle) in step for step in report["next_steps"]))
            wh.assert_called_once()
            ma.assert_called_once_with(device_name="demo")

    def test_setup_install_app_syncs_to_target_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / "demo"
            inst.mkdir()
            for fname in ("kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", "persistent.qcow2"):
                (inst / fname).touch()
            app_dir = Path(tmp) / "Applications"
            built = Path(tmp) / "tools/Cuttlefish.app"
            installed = app_dir / "Cuttlefish.app"
            with patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.check_brew", return_value={"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}), \
                    patch("setup_env.check_qemu", return_value={"ok": True}), \
                    patch("setup_env.check_adb", return_value={"ok": True}), \
                    patch("setup_env.check_scrcpy", return_value={"ok": True}), \
                    patch("setup_env.check_lz4", return_value={"ok": True}), \
                    patch("setup_env.shutil.which", return_value="/usr/bin/xcrun"), \
                    patch("setup_env.window_helper", return_value=Path("/tmp/windowctl")), \
                    patch("setup_env.menubar_app", return_value=built), \
                    patch("setup_env.install_menubar_app", return_value=installed) as inst_call, \
                    patch("setup_env.devices", return_value={"demo": (inst, 16525)}):
                report = cfctl.execute(cfctl.parser().parse_args(
                    ["--device", "demo", "setup", "--install-app", "--app-dir", str(app_dir)]))
            inst_call.assert_called_once_with(app_dir=app_dir, device_name="demo")
            self.assertEqual(report["checks"]["helpers"]["compiled"]["installed_app"], str(installed))
            self.assertTrue(any(f"open {installed}" in step for step in report["next_steps"]))

    def test_setup_strict_raises_and_reports_remediations_when_checks_fail(self):
        with patch.object(setup_env.sys, "platform", "darwin"), \
                patch("setup_env.check_brew", return_value={"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}), \
                patch("setup_env.check_qemu", return_value={"ok": False, "error": "缺少 qemu", "hint": "构建 Meta QEMU"}), \
                patch("setup_env.check_adb", return_value={"ok": False, "error": "缺少 adb",
                                                           "brew_cmd": ["brew", "install", "--cask", "android-platform-tools"],
                                                           "hint": "brew install --cask android-platform-tools"}), \
                patch("setup_env.check_scrcpy", return_value={"ok": False, "error": "缺少 scrcpy",
                                                              "brew_cmd": ["brew", "install", "scrcpy"],
                                                              "hint": "brew install scrcpy"}), \
                patch("setup_env.check_lz4", return_value={"ok": False, "error": "缺少 lz4",
                                                           "brew_cmd": ["brew", "install", "lz4"],
                                                           "hint": "brew install lz4"}), \
                patch("setup_env.devices", return_value={}):
            report = cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only"]))
            self.assertFalse(report["ready"])
            self.assertGreaterEqual(len(report["issues"]), 4)
            by_check = {item["check"]: item for item in report["remediations"]}
            self.assertTrue(by_check["adb"]["auto_installable"])
            self.assertTrue(by_check["scrcpy"]["auto_installable"])
            self.assertTrue(by_check["lz4"]["auto_installable"])
            self.assertFalse(by_check["qemu"]["auto_installable"])
            self.assertIn("python3 -B cfctl.py setup --install-deps", report["next_steps"])
            with self.assertRaisesRegex(RuntimeError, "环境检查未通过"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--strict"]))

    def test_setup_install_deps_runs_brew_and_rechecks(self):
        adb_states = [
            {"ok": False, "error": "缺少 adb", "brew_cmd": ["brew", "install", "--cask", "android-platform-tools"]},
            {"ok": True, "path": "/opt/homebrew/bin/adb", "version": "adb 36"},
        ]
        scrcpy_states = [
            {"ok": False, "error": "scrcpy 版本过旧", "outdated": True, "bundled": False,
             "brew_cmd": ["brew", "upgrade", "scrcpy"]},
            {"ok": True, "path": "/opt/homebrew/bin/scrcpy", "version": "scrcpy 5.0.1"},
        ]
        lz4_states = [
            {"ok": False, "error": "缺少 lz4", "brew_cmd": ["brew", "install", "lz4"]},
            {"ok": True, "path": "/opt/homebrew/bin/lz4", "version": "lz4 1.10"},
        ]
        commands = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            return MagicMock(returncode=0, stdout="ok\n", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / "demo"
            inst.mkdir()
            for fname in ("kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", "persistent.qcow2"):
                (inst / fname).touch()
            with patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.check_brew", return_value={"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}), \
                    patch("setup_env.check_qemu", return_value={"ok": True, "dir": "/qemu"}), \
                    patch("setup_env.check_adb", side_effect=adb_states), \
                    patch("setup_env.check_scrcpy", side_effect=scrcpy_states), \
                    patch("setup_env.check_lz4", side_effect=lz4_states), \
                    patch("setup_env.subprocess.run", side_effect=fake_run), \
                    patch("setup_env.precompile_helpers", return_value={"supported": True, "ok": True, "compiled": {}}), \
                    patch("setup_env.devices", return_value={"demo": (inst, 16525)}):
                report = cfctl.execute(cfctl.parser().parse_args(["setup", "--install-deps", "--strict"]))
        self.assertTrue(report["ready"])
        self.assertEqual(commands, [
            ["/opt/homebrew/bin/brew", "install", "--cask", "android-platform-tools"],
            ["/opt/homebrew/bin/brew", "upgrade", "scrcpy"],
            ["/opt/homebrew/bin/brew", "install", "lz4"],
        ])
        self.assertEqual([item["dependency"] for item in report["installed_deps"]], ["adb", "scrcpy", "lz4"])
        self.assertTrue(all(item["ok"] for item in report["installed_deps"]))

    def test_setup_install_deps_requires_homebrew_and_macos(self):
        with patch.object(setup_env.sys, "platform", "darwin"), \
                patch("setup_env.check_brew", return_value={"supported": True, "ok": False,
                                                            "error": "未找到 Homebrew", "hint": "install brew"}), \
                patch("setup_env.check_qemu", return_value={"ok": True}), \
                patch("setup_env.check_adb", return_value={"ok": False}), \
                patch("setup_env.check_scrcpy", return_value={"ok": False}), \
                patch("setup_env.check_lz4", return_value={"ok": False}):
            with self.assertRaisesRegex(RuntimeError, "Homebrew"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--install-deps"]))
        with patch.object(setup_env.sys, "platform", "linux"):
            with self.assertRaisesRegex(ValueError, "仅支持 macOS"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--install-deps"]))
            with self.assertRaisesRegex(ValueError, "仅支持 macOS"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--install-app"]))

    def test_menubar_app_builds_standard_bundle_and_skips_redundant_rebuilds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "tools/Cuttlefish.app"
            install_dir = root / "Applications"
            clang_calls = []
            sign_calls = []

            def fake_run(cmd, **kwargs):
                if cmd[0] == "xcrun":
                    clang_calls.append(cmd)
                    out = Path(cmd[cmd.index("-o") + 1])
                    out.write_bytes(b"#!/bin/sh\n")
                    out.chmod(0o755)
                elif cmd[0].endswith("codesign"):
                    sign_calls.append(cmd)
                return MagicMock(returncode=0, stdout="", stderr="")

            with patch.object(desktop_windows, "LOCAL", root / "local"), \
                    patch("desktop_windows.subprocess.run", side_effect=fake_run), \
                    patch("desktop_windows.shutil.which", side_effect=lambda n: "/usr/bin/codesign" if n == "codesign" else None):
                built1 = desktop_windows.menubar_app(device_name="my-phone", target=target)
                built2 = desktop_windows.menubar_app(device_name="my-phone", target=target)
                self.assertEqual(built1, target)
                self.assertEqual(built2, target)
                self.assertEqual(len(clang_calls), 1)
                self.assertEqual(len(sign_calls), 1)
                self.assertTrue((target / "Contents/MacOS/Cuttlefish").is_file())
                self.assertIn("dev.cuttlefish.menubar", (target / "Contents/Info.plist").read_text())
                cfg = json.loads((target / "Contents/Resources/config.json").read_text())
                self.assertEqual(cfg["device"], "my-phone")
                self.assertTrue(cfg["cfctl"].endswith("cfctl.py"))

                # Changing default device rebuilds bundle with updated config.json
                desktop_windows.menubar_app(device_name="other-phone", target=target)
                self.assertEqual(len(clang_calls), 2)
                self.assertEqual(json.loads((target / "Contents/Resources/config.json").read_text())["device"],
                                 "other-phone")

                # install_menubar_app copies cleanly to destination and is idempotent
                installed1 = desktop_windows.install_menubar_app(app_dir=install_dir, device_name="my-phone")
                installed2 = desktop_windows.install_menubar_app(app_dir=install_dir, device_name="my-phone")
                expected_installed = install_dir.resolve() / "Cuttlefish.app"
                self.assertEqual(installed1, expected_installed)
                self.assertEqual(installed2, expected_installed)
                self.assertTrue((installed1 / "Contents/MacOS/Cuttlefish").is_file())
                self.assertEqual(json.loads((installed1 / "Contents/Resources/config.json").read_text())["device"],
                                 "my-phone")
                # Lock file must live inside LOCAL/tools, never polluting Applications
                self.assertFalse((install_dir / ".Cuttlefish.app.lock").exists())

    def test_setup_image_assembly_registers_named_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "guest.zip"
            archive.write_bytes(b"zip")
            store = root / "instances"

            def fake_prepare(src, aosp, dest, unpacker, qemu_img, sha256):
                dest.mkdir(parents=True)
                for fname in ("kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", "persistent.raw"):
                    (dest / fname).touch()

            with patch.dict(os.environ, CF_INSTANCE_HOME=str(store)), \
                    patch.object(setup_env.sys, "platform", "linux"), \
                    patch("setup_env.check_qemu", return_value={"ok": True}), \
                    patch("setup_env.check_adb", return_value={"ok": True}), \
                    patch("setup_env.check_scrcpy", return_value={"ok": False}), \
                    patch("setup_env.check_lz4", return_value={"ok": True}), \
                    patch("setup_env.prepare", side_effect=fake_prepare) as prep:
                args = cfctl.parser().parse_args(["setup", "--image", str(archive), "--name", "my-phone",
                                                  "--port", "16600"])
                report = cfctl.execute(args)
            prep.assert_called_once()
            self.assertEqual(report["prepared"]["name"], "my-phone")
            self.assertEqual(report["prepared"]["serial"], "127.0.0.1:16600")
            self.assertEqual(json.loads((store / "my-phone/instance.json").read_text()), {"port": 16600})
            self.assertTrue(any(item["name"] == "my-phone" and item["ready"] for item in report["instances"]))

    def test_concurrent_setup_registration(self):
        for names, ports, successes in (
            (("first", "second"), (None, None), 2),
            (("first", "second"), (16600, 16600), 1),
            (("first", "first"), (None, None), 1),
        ):
            with self.subTest(names=names, ports=ports), tempfile.TemporaryDirectory() as tmp:
                archive = Path(tmp) / "guest.zip"
                archive.touch()
                store = Path(tmp) / "instances"
                assembled = Barrier(2)

                def prepare(src, aosp, dest, *args):
                    assembled.wait(timeout=5)
                    dest.mkdir()
                    (dest / "kernel").touch()

                def setup(name, port):
                    argv = ["setup", "--image", str(archive), "--name", name]
                    if port is not None:
                        argv.extend(["--port", str(port)])
                    return cfctl.execute(cfctl.parser().parse_args(argv))["prepared"]

                with patch.dict(os.environ, CF_INSTANCE_HOME=str(store)), \
                        patch("setup_env.check_qemu", return_value={"ok": True}), \
                        patch("setup_env.check_adb", return_value={"ok": True}), \
                        patch("setup_env.check_scrcpy", return_value={"ok": True}), \
                        patch("setup_env.check_lz4", return_value={"ok": True}), \
                        patch("setup_env.precompile_helpers", return_value={}), \
                        patch("setup_env.prepare", side_effect=prepare), ThreadPoolExecutor(2) as pool:
                    jobs = [pool.submit(setup, name, port) for name, port in zip(names, ports)]
                    registered = []
                    for job in jobs:
                        try:
                            registered.append(job.result(timeout=10))
                        except ValueError as exc:
                            self.assertRegex(str(exc), "实例已存在|ADB 端口已分配")
                    self.assertEqual(len(registered), successes)
                    entries = setup_env.devices()
                    self.assertEqual(len({item["serial"] for item in registered}), successes)
                    for item in registered:
                        directory, port = entries[item["name"]]
                        self.assertTrue((directory / "kernel").is_file())
                        self.assertEqual(item["serial"], f"127.0.0.1:{port}")
                    self.assertEqual({p.name for p in store.iterdir() if p.is_dir()},
                                     {item["name"] for item in registered})

    def test_setup_rejects_conflicting_flags(self):
        with self.assertRaisesRegex(ValueError, "--check-only"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--image", "a.zip", "--name", "demo"]))
        with self.assertRaisesRegex(ValueError, "--install-deps"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--install-deps"]))
        with self.assertRaisesRegex(ValueError, "--install-app"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--install-app"]))
        with self.assertRaisesRegex(ValueError, "--build-qemu"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--build-qemu"]))
        with self.assertRaisesRegex(ValueError, "--download-image"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--download-image", "--name", "demo"]))
        with self.assertRaisesRegex(ValueError, "--download-image"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--download-image", "--image", "a.zip", "--name", "demo"]))
        with self.assertRaisesRegex(ValueError, "二选一"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--image", "a.zip", "--name", "demo", "--dest", "/tmp/x"]))
        with self.assertRaisesRegex(ValueError, "须指定"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--image", "a.zip"]))
        with self.assertRaisesRegex(ValueError, "须指定"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--download-image"]))
        with patch.object(setup_env.sys, "platform", "linux"):
            with self.assertRaisesRegex(ValueError, "仅支持 macOS"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--build-qemu"]))

    def test_ensure_aosp_tools_clones_missing_and_skips_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            aosp = Path(tmp) / "aosp"
            cloned = []

            def fake_run(cmd, **kwargs):
                cloned.append(cmd)
                dest = Path(cmd[-1])
                dest.mkdir(parents=True)
                marker = "avbtool.py" if dest.name == "avb" else "unpack_bootimg.py"
                (dest / marker).write_text("# stub\n")
                return MagicMock(returncode=0, stdout="", stderr="")

            with patch("setup_env.find_binary", return_value="/usr/bin/git"), \
                    patch("setup_env.subprocess.run", side_effect=fake_run):
                first = setup_env.ensure_aosp_tools(aosp, archive_urls=[])
                second = setup_env.ensure_aosp_tools(aosp, archive_urls=[])
            self.assertEqual(len(cloned), 2)
            self.assertTrue(all(item["downloaded"] for item in first))
            self.assertTrue(all(not item["downloaded"] for item in second))
            self.assertTrue((aosp / "external/avb/avbtool.py").is_file())
            self.assertTrue((aosp / "system/tools/mkbootimg/unpack_bootimg.py").is_file())

    def test_download_guest_image_caches_and_rejects_bad_sha256(self):
        import hashlib
        payload = b"fake-android-ci-zip-content"
        expected = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            guest_dir = Path(tmp) / "guest"
            calls = []

            def fake_curl(cmd, **kwargs):
                calls.append(cmd)
                out = Path(cmd[cmd.index("-o") + 1])
                out.write_bytes(payload)
                return MagicMock(returncode=0)

            with patch("setup_env.find_binary", return_value="/usr/bin/curl"), \
                    patch("setup_env.subprocess.run", side_effect=fake_curl):
                with patch("setup_env.shutil.disk_usage", return_value=MagicMock(free=1024 ** 3)) as usage:
                    path1, info1 = setup_env.download_guest_image(dest_dir=guest_dir, expected_sha256=expected)
                usage.assert_called_once_with(guest_dir.resolve())
                with patch("setup_env.shutil.disk_usage", return_value=MagicMock(free=0)):
                    path2, info2 = setup_env.download_guest_image(dest_dir=guest_dir, expected_sha256=expected)
                    with self.assertRaisesRegex(RuntimeError, "下载镜像需要至少 1 GiB"):
                        setup_env.download_guest_image(dest_dir=guest_dir, expected_sha256="0" * 64)
                self.assertEqual(path1.read_bytes(), payload)
            self.assertEqual(len(calls), 1)
            self.assertEqual(path1, path2)
            self.assertFalse(info1["cached"])
            self.assertTrue(info2["cached"])
            self.assertEqual(info1["sha256"], expected)

            # Corrupt checksum must reject and leave no .part file behind
            bad_dir = Path(tmp) / "bad"
            with patch("setup_env.find_binary", return_value="/usr/bin/curl"), \
                    patch("setup_env.subprocess.run", side_effect=fake_curl):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    setup_env.download_guest_image(dest_dir=bad_dir, expected_sha256="0" * 64)
            self.assertEqual(list(bad_dir.iterdir()), [])

    def test_build_meta_qemu_skips_when_ready_and_builds_when_missing(self):
        brew = {"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}
        with patch.object(setup_env.sys, "platform", "darwin"), \
                patch("setup_env.check_qemu", return_value={"ok": True, "dir": "/qemu", "version": "QEMU 9.2.3"}):
            skipped = setup_env.build_meta_qemu(brew)
        self.assertTrue(skipped["ok"])
        self.assertTrue(skipped["skipped"])

        for data_path in (".local-cf", "Library/Application Support/CuttlefishMac"):
            with self.subTest(data_path=data_path), tempfile.TemporaryDirectory() as tmp:
                local = Path(tmp) / data_path
                qbin = local / "qemu-install/bin"
                executed = []
                qemu_states = [
                    {"ok": False, "dir": str(qbin), "error": "missing"},
                    {"ok": True, "dir": str(qbin), "version": "QEMU emulator version 9.2.3"},
                ]

                def fake_run(cmd, **kwargs):
                    executed.append(cmd)
                    if cmd[0].endswith("/configure"):
                        for path in (cmd[0], str(kwargs["cwd"])):
                            self.assertNotRegex(path, r"[\s:]")
                        self.assertIn(f"--prefix={qbin.parent}", cmd)
                        self.assertIn("--disable-sdl", cmd)
                        self.assertIn("--disable-sdl-image", cmd)
                    if cmd[0].endswith("patch") and "--dry-run" in cmd:
                        return MagicMock(returncode=1)
                    return MagicMock(returncode=0, stdout="", stderr="")

                with patch.object(setup_env.sys, "platform", "darwin"), \
                        patch.object(setup_env, "LOCAL", local), \
                        patch.object(setup_env, "QEMU", qbin), \
                        patch("setup_env.check_qemu", side_effect=qemu_states), \
                        patch("setup_env.shutil.which", return_value="/usr/bin/xcrun"), \
                        patch("setup_env.find_binary", side_effect=lambda name: f"/usr/bin/{name}"), \
                        patch("setup_env._missing_qemu_build_formulae", return_value=["ninja", "pkgconf"]), \
                        patch("setup_env._check_disk", return_value={"ok": True}), \
                        patch("setup_env.subprocess.run", side_effect=fake_run):
                    info = setup_env.build_meta_qemu(brew, install_deps=True)
                self.assertTrue(info["ok"])
                self.assertFalse(info["skipped"])
                self.assertEqual(info["installed_build_deps"], ["ninja", "pkgconf"])
                self.assertFalse((local / "qemu-build").exists())
                self.assertTrue(any(cmd[:2] == ["/opt/homebrew/bin/brew", "install"] for cmd in executed))
                self.assertTrue(any(cmd[0].endswith("/configure") for cmd in executed))
                self.assertTrue(any(cmd == ["/usr/bin/make", "install"] for cmd in executed))

    def test_one_command_mac_beta_setup_orchestrates_all_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "instances"
            guest_zip = root / "guest.zip"
            guest_zip.write_bytes(b"zip")
            app_dir = root / "Applications"

            def fake_prepare(src, aosp, dest, unpacker, qemu_img, sha256, *, lz4_bin=None):
                self.assertEqual(src, guest_zip)
                self.assertEqual(sha256, setup_env.DEFAULT_GUEST_SHA256)
                self.assertEqual(lz4_bin, "/lz4")
                dest.mkdir(parents=True)
                for fname in ("kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", "persistent.raw"):
                    (dest / fname).touch()

            with patch.dict(os.environ, CF_INSTANCE_HOME=str(store)), \
                    patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.check_brew", return_value={"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}), \
                    patch("setup_env.check_qemu", side_effect=[
                        {"ok": False, "dir": "/qemu", "error": "missing"},
                        {"ok": True, "dir": "/qemu", "version": "QEMU 9.2.3"},
                    ]), \
                    patch("setup_env.check_adb", return_value={"ok": True, "path": "/adb"}), \
                    patch("setup_env.check_scrcpy", return_value={"ok": True, "path": "/scrcpy"}), \
                    patch("setup_env.check_lz4", return_value={"ok": True, "path": "/lz4"}), \
                    patch("setup_env.install_missing_deps", return_value=[]), \
                    patch("setup_env.build_meta_qemu", return_value={"ok": True, "skipped": False, "dir": "/qemu"}) as bq, \
                    patch("setup_env.download_guest_image", return_value=(guest_zip, {"path": str(guest_zip), "cached": False})) as dl, \
                    patch("setup_env.ensure_aosp_tools", return_value=[{"component": "external/avb", "downloaded": True}]) as aosp_call, \
                    patch("setup_env.prepare", side_effect=fake_prepare), \
                    patch("setup_env.precompile_helpers", return_value={
                        "supported": True,
                        "ok": True,
                        "compiled": {"installed_app": str(app_dir / "Cuttlefish.app")},
                    }):
                report = cfctl.execute(cfctl.parser().parse_args([
                    "setup", "--install-deps", "--build-qemu", "--download-image",
                    "--name", "my-phone", "--install-app", "--app-dir", str(app_dir), "--strict",
                ]))
            self.assertTrue(report["ready"])
            self.assertEqual(report["prepared"]["name"], "my-phone")
            self.assertTrue(report["qemu_build"]["ok"])
            self.assertEqual(report["downloaded_image"]["path"], str(guest_zip))
            self.assertEqual(len(report["aosp_tools"]), 1)
            bq.assert_called_once()
            dl.assert_called_once()
            aosp_call.assert_called_once()

    def test_write_disk_generates_valid_gpt_headers_and_crc32(self):
        with tempfile.TemporaryDirectory() as tmp:
            disk = Path(tmp) / "test.raw"
            payload = io.BytesIO(b"hello-gpt-partition" + bytes(4096))
            write_disk(disk, [("frp", MIB, None), ("boot_a", len(payload.getvalue()), payload)])
            data = disk.read_bytes()
            # Protective MBR signature at offset 510
            self.assertEqual(data[510:512], b"\x55\xaa")
            # Primary GPT header at LBA 1
            hdr = bytearray(data[SECTOR:SECTOR + 92])
            self.assertEqual(hdr[:8], b"EFI PART")
            stored_crc = struct.unpack_from("<I", hdr, 16)[0]
            struct.pack_into("<I", hdr, 16, 0)
            self.assertEqual(stored_crc, zlib.crc32(hdr))
            # Partition payload written at LBA 2048+ (after first 1 MiB frp)
            self.assertIn(b"hello-gpt-partition", data)

    def test_prepare_phone_find_lz4_and_prepare_use_resolved_binary(self):
        import prepare_phone
        from zipfile import ZipFile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            brew_bin = root / "brew-bin"
            brew_bin.mkdir()
            fake_lz4 = brew_bin / "lz4"
            fake_lz4.write_text("#!/bin/sh\n")
            fake_lz4.chmod(0o755)
            with patch.object(prepare_phone.sys, "platform", "darwin"), \
                    patch.object(prepare_phone, "HOMEBREW_BIN_DIRS", (str(brew_bin),)), \
                    patch("prepare_phone.shutil.which", return_value=None):
                self.assertEqual(prepare_phone.find_lz4(), str(fake_lz4))
            with patch.object(prepare_phone.sys, "platform", "linux"), \
                    patch.object(prepare_phone, "HOMEBREW_BIN_DIRS", (str(brew_bin),)), \
                    patch("prepare_phone.shutil.which", return_value=None):
                self.assertIsNone(prepare_phone.find_lz4())

            # Verify prepare() passes explicit lz4_bin to subprocess.run without relying on PATH.
            archive = root / "guest.zip"
            with ZipFile(archive, "w") as zf:
                for name in (*prepare_phone.SLOTTED, "super", "userdata"):
                    zf.writestr(f"{name}.img", b"img")
            aosp = root / "aosp"
            avb_dir = aosp / "external/avb"
            avb_dir.mkdir(parents=True)
            (avb_dir / "avbtool.py").write_text(
                "import io\n"
                "class ImageHandler:\n"
                "    def __init__(self, path, read_only=True):\n"
                "        self._buf = io.BytesIO(b'x' * 512)\n"
                "        self.image_size = 512\n"
                "    def seek(self, pos): return self._buf.seek(pos)\n"
                "    def tell(self): return self._buf.tell()\n"
                "    def read(self, n): return self._buf.read(n)\n"
            )
            unpacker = aosp / "system/tools/mkbootimg/unpack_bootimg.py"
            unpacker.parent.mkdir(parents=True)
            unpacker.write_text("# stub\n")
            qemu_img = root / "qemu-img"
            qemu_img.touch()
            dest = root / "out-phone"
            lz4_cmds = []

            def fake_subproc(cmd, **kwargs):
                if cmd[0] == str(fake_lz4):
                    lz4_cmds.append(cmd)
                    kwargs["stdout"].write(b"ramdisk")
                elif len(cmd) >= 2 and cmd[1] == unpacker:
                    out_dir = Path(cmd[cmd.index("--out") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    if out_dir.name == "boot":
                        (out_dir / "kernel").write_bytes(b"kernel")
                    elif out_dir.name == "vendor_boot":
                        (out_dir / "vendor_ramdisk00").write_bytes(b"vram")
                        (out_dir / "bootconfig").write_bytes(b"k=v\n")
                    elif out_dir.name == "init_boot":
                        (out_dir / "ramdisk").write_bytes(b"iram")
                elif cmd[0] == qemu_img and cmd[1] == "convert":
                    Path(cmd[-1]).write_bytes(b"qcow2")
                elif cmd[0] == qemu_img and cmd[1] == "create":
                    (Path(kwargs["cwd"]) / cmd[-1]).write_bytes(b"overlay")
                return MagicMock(returncode=0)

            with patch("prepare_phone.shutil.which", return_value=None), \
                    patch("prepare_phone.subprocess.run", side_effect=fake_subproc), \
                    patch.object(prepare_phone.sys, "path", list(prepare_phone.sys.path)), \
                    patch.dict(prepare_phone.sys.modules):
                prepare_phone.sys.modules.pop("avbtool", None)
                prepare_phone.prepare(archive, aosp, dest, unpacker, qemu_img, lz4_bin=str(fake_lz4))
            self.assertEqual(len(lz4_cmds), 2)
            self.assertTrue(all(cmd[0] == str(fake_lz4) and cmd[1] == "-dc" for cmd in lz4_cmds))

    def test_device_list_inspect_and_menubar_default_skip_missing_builtins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_orig = root / "missing-orig"
            missing_rec = root / "missing-rec"
            existing_rec = root / "existing-rec"
            existing_rec.mkdir()
            missing_cvd = root / "missing-cvd"
            existing_cvd = root / "existing-cvd"
            existing_cvd.mkdir()
            store = root / "instances"
            my_phone = store / "my-phone"
            my_phone.mkdir(parents=True)
            (my_phone / "instance.json").write_text(json.dumps({"port": 16523}))

            fake_builtins = {"original": (missing_orig, 16521), "recovered": (missing_rec, 16522)}
            with patch.dict(os.environ, CF_INSTANCE_HOME=str(store)), \
                    patch("instance_store.BUILTINS", fake_builtins), \
                    patch("cfctl.BUILTINS", fake_builtins), \
                    patch("setup_env.BUILTINS", fake_builtins), \
                    patch("desktop_windows.BUILTINS", fake_builtins), \
                    patch("cfctl.run_directory", return_value=missing_cvd), \
                    patch.object(cfctl.Device, "status", lambda self: {"name": self.name}):
                # Explicit builtin access and port/name reservation remain intact.
                self.assertEqual(cfctl.Device("original", 5).port, 16521)
                self.assertEqual(cfctl.Device("recovered", 5).port, 16522)
                self.assertIn("original", setup_env.devices())
                # Display / inspection / default selection hide nonexistent builtins and CVD.
                listed = [row["name"] for row in cfctl.execute(cfctl.parser().parse_args(["device", "list"]))]
                self.assertEqual(listed, ["my-phone"])
                inspected = [row["name"] for row in setup_env.inspect_instances()]
                self.assertEqual(inspected, ["my-phone"])
                self.assertEqual(desktop_windows._default_menubar_device(), "my-phone")

            # When no instance exists at all, fallback is "my-phone" instead of ghost "original"/"recovered".
            empty_store = root / "empty-instances"
            with patch.dict(os.environ, CF_INSTANCE_HOME=str(empty_store)), \
                    patch("instance_store.BUILTINS", fake_builtins), \
                    patch("desktop_windows.BUILTINS", fake_builtins):
                self.assertEqual(desktop_windows._default_menubar_device(), "my-phone")

            # Existing builtin or CVD directories are still listed and selectable.
            present_builtins = {"original": (missing_orig, 16521), "recovered": (existing_rec, 16522)}
            with patch.dict(os.environ, CF_INSTANCE_HOME=str(store)), \
                    patch("instance_store.BUILTINS", present_builtins), \
                    patch("cfctl.BUILTINS", present_builtins), \
                    patch("desktop_windows.BUILTINS", present_builtins), \
                    patch("cfctl.run_directory", return_value=existing_cvd), \
                    patch.object(cfctl.Device, "status", lambda self: {"name": self.name}):
                listed = [row["name"] for row in cfctl.execute(cfctl.parser().parse_args(["device", "list"]))]
                self.assertEqual(listed, ["recovered", "my-phone", cfctl.CVD_NAME])
                self.assertEqual(desktop_windows._default_menubar_device(), "recovered")

    def test_apply_patch_file_runs_real_patch_non_interactively_and_idempotently(self):
        import shutil
        import subprocess
        patch_bin = shutil.which("patch")
        if not patch_bin:
            self.skipTest("需要系统 patch 命令")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            src.mkdir()
            target = src / "hello.txt"
            target.write_text("line1\nline2\nline3\n", encoding="utf-8")
            patch_file = root / "change.patch"
            patch_file.write_text(
                "--- a/hello.txt\n"
                "+++ b/hello.txt\n"
                "@@ -1,3 +1,3 @@\n"
                " line1\n"
                "-line2\n"
                "+replaced\n"
                " line3\n",
                encoding="utf-8",
            )
            # First run on unpatched file must apply cleanly without interactive prompt/hang.
            self.assertTrue(setup_env.apply_patch_file(patch_bin, src, patch_file, timeout=5))
            self.assertEqual(target.read_text(encoding="utf-8"), "line1\nreplaced\nline3\n")
            # Second run on already-patched file must detect -R cleanly and skip.
            self.assertFalse(setup_env.apply_patch_file(patch_bin, src, patch_file, timeout=5))
            self.assertEqual(target.read_text(encoding="utf-8"), "line1\nreplaced\nline3\n")
            # Conflicting file must fail fast non-interactively on both BSD and GNU patch.
            target.write_text("unrelated\n", encoding="utf-8")
            with self.assertRaises(subprocess.CalledProcessError):
                setup_env.apply_patch_file(patch_bin, src, patch_file, timeout=5)

    def test_setup_blocks_build_and_download_early_when_disk_below_16gib(self):
        import shutil
        low_usage = shutil._ntuple_diskusage(100 * 1024 ** 3, 88 * 1024 ** 3, 12 * 1024 ** 3)
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "instances"
            with patch.dict(os.environ, CF_INSTANCE_HOME=str(store)), \
                    patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.shutil.disk_usage", return_value=low_usage), \
                    patch("setup_env.build_meta_qemu") as build_qemu, \
                    patch("setup_env.download_guest_image") as dl_img, \
                    patch("setup_env.prepare") as prep:
                with self.assertRaisesRegex(RuntimeError, "16 GiB"):
                    cfctl.execute(cfctl.parser().parse_args([
                        "setup", "--build-qemu", "--download-image", "--name", "my-phone"
                    ]))
                build_qemu.assert_not_called()
                dl_img.assert_not_called()
                prep.assert_not_called()

                # --check-only still returns a structured report flagging disk.ok=False
                with patch("setup_env.check_brew", return_value={"supported": True, "ok": True, "path": "/opt/homebrew/bin/brew"}), \
                        patch("setup_env.check_qemu", return_value={"ok": True}), \
                        patch("setup_env.check_adb", return_value={"ok": True}), \
                        patch("setup_env.check_scrcpy", return_value={"ok": True}), \
                        patch("setup_env.check_lz4", return_value={"ok": True}), \
                        patch("setup_env.devices", return_value={}):
                    report = cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only"]))
                self.assertFalse(report["checks"]["disk"]["ok"])
                self.assertEqual(report["checks"]["disk"]["min_free_bytes"], 16 * 1024 ** 3)
                self.assertTrue(any("16 GiB" in issue for issue in report["issues"]))

    def test_disk_preflight_uses_image_destination_and_skips_reused_qemu(self):
        gib = 1024 ** 3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            external = root / "external"
            repo.mkdir()
            external.mkdir()
            archive = repo / "image.zip"
            archive.touch()
            dest = external / "new-directory" / "phone"
            free = {repo: 12 * gib, external: 17 * gib}

            def usage(directory):
                return MagicMock(free=free[directory])

            with patch.object(setup_env, "LOCAL", repo), \
                    patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.check_qemu", return_value={"ok": True, "dir": "/qemu"}) as qemu, \
                    patch("setup_env.check_brew", return_value={"supported": False}), \
                    patch("setup_env.check_scrcpy", return_value={"ok": True}), \
                    patch("setup_env.check_adb", return_value={"ok": True}), \
                    patch("setup_env.check_lz4", return_value={"ok": True}), \
                    patch("setup_env.shutil.disk_usage", side_effect=usage), \
                    patch("setup_env.inspect_instances", return_value=[{"name": "demo", "ready": True}]), \
                    patch("setup_env.precompile_helpers", return_value={"supported": False}), \
                    patch("setup_env.prepare") as prepare:
                args = cfctl.parser().parse_args
                reused = cfctl.execute(args(["setup", "--build-qemu", "--strict"]))
                self.assertTrue(reused["qemu_build"]["skipped"])
                self.assertTrue(reused["ready"])

                argv = ["setup", "--image", str(archive), "--dest", str(dest), "--strict"]
                free[external] = 12 * gib
                with self.assertRaisesRegex(RuntimeError, "16 GiB"):
                    cfctl.execute(args(argv))
                free[external] = 17 * gib
                qemu.return_value = {"ok": False, "dir": "/qemu", "error": "missing"}
                with self.assertRaisesRegex(RuntimeError, "16 GiB"):
                    cfctl.execute(args([*argv, "--build-qemu"]))
                prepare.assert_not_called()

                qemu.return_value = {"ok": True, "dir": "/qemu"}
                assembled = cfctl.execute(args(argv))
                prepare.assert_called_once()
                self.assertEqual(assembled["checks"]["disk"]["path"], str(external))
                self.assertEqual(assembled["checks"]["disk"]["free_bytes"], free[external])

    def test_disk_report_uses_one_sample_for_status_and_free_bytes(self):
        gib = 1024 ** 3
        with patch("setup_env.shutil.disk_usage", side_effect=[MagicMock(free=17 * gib), MagicMock(free=14 * gib)]) as usage, \
                patch("setup_env.check_brew", return_value={"supported": False}), \
                patch("setup_env.check_qemu", return_value={"ok": True}), \
                patch("setup_env.check_adb", return_value={"ok": True}), \
                patch("setup_env.check_scrcpy", return_value={"ok": True}), \
                patch("setup_env.check_lz4", return_value={"ok": True}), \
                patch("setup_env.inspect_instances", return_value=[{"name": "demo", "ready": True}]), \
                patch("setup_env.precompile_helpers", return_value={"supported": False}):
            report = cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--strict"]))
        self.assertEqual(report["checks"]["disk"]["free_bytes"], 17 * gib)
        self.assertTrue(report["checks"]["disk"]["ok"])
        self.assertTrue(report["ready"])
        usage.assert_called_once()

    def test_download_guest_image_resumes_partial_and_recovers_from_range_error(self):
        import hashlib
        part1, part2 = b"android-zip-part-1-", b"android-zip-part-2"
        full = part1 + part2
        expected = hashlib.sha256(full).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            guest_dir = Path(tmp) / "guest"
            calls = []

            def interrupted_then_resumed(cmd, **kwargs):
                calls.append(cmd)
                out = Path(cmd[cmd.index("-o") + 1])
                if len(calls) == 1:
                    self.assertNotIn("-C", cmd)
                    out.write_bytes(part1)
                    return MagicMock(returncode=18)
                self.assertIn("-C", cmd)
                self.assertEqual(out.read_bytes(), part1)
                out.write_bytes(part1 + part2)
                return MagicMock(returncode=0)

            with patch("setup_env.find_binary", return_value="/usr/bin/curl"), \
                    patch("setup_env.shutil.disk_usage", return_value=MagicMock(free=2 * 1024 ** 3)), \
                    patch("setup_env.subprocess.run", side_effect=interrupted_then_resumed):
                with self.assertRaisesRegex(RuntimeError, "断点续传"):
                    setup_env.download_guest_image(
                        dest_dir=guest_dir, url="https://example.invalid/img.zip", expected_sha256=expected
                    )
                part_file = guest_dir / f".{setup_env.DEFAULT_GUEST_FILENAME}.part"
                self.assertTrue(part_file.is_file())
                target, info = setup_env.download_guest_image(
                    dest_dir=guest_dir, url="https://example.invalid/img.zip", expected_sha256=expected
                )
            self.assertEqual(target.read_bytes(), full)
            self.assertTrue(info["resumed"])
            self.assertFalse(part_file.exists())

            # Range error (curl exit 33) resets stale .part and falls back to full download.
            range_dir = Path(tmp) / "range-fallback"
            range_dir.mkdir()
            stale_part = range_dir / f".{setup_env.DEFAULT_GUEST_FILENAME}.part"
            stale_part.write_bytes(b"stale-data")
            range_calls = []

            def range_reject_then_full(cmd, **kwargs):
                range_calls.append(cmd)
                out = Path(cmd[cmd.index("-o") + 1])
                if len(range_calls) == 1:
                    self.assertIn("-C", cmd)
                    return MagicMock(returncode=33)
                self.assertNotIn("-C", cmd)
                self.assertFalse(out.exists())
                out.write_bytes(full)
                return MagicMock(returncode=0)

            with patch("setup_env.find_binary", return_value="/usr/bin/curl"), \
                    patch("setup_env.shutil.disk_usage", return_value=MagicMock(free=2 * 1024 ** 3)), \
                    patch("setup_env.subprocess.run", side_effect=range_reject_then_full):
                target2, info2 = setup_env.download_guest_image(
                    dest_dir=range_dir, url="https://example.invalid/img.zip", expected_sha256=expected
                )
            self.assertEqual(target2.read_bytes(), full)
            self.assertFalse(info2["resumed"])
            self.assertEqual(len(range_calls), 2)
