from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import struct
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
import zlib

import cfctl
from cf_api import RequestError, command as api_command
from prepare_phone import MIB, SECTOR, write_disk
import setup_env


class SetupTests(unittest.TestCase):
    def test_setup_is_local_only_in_http_api(self):
        with self.assertRaises(RequestError):
            api_command({"args": ["setup", "--check-only"]}, Path("."))

    def test_setup_reports_ready_and_precompiles_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp) / "demo"
            inst.mkdir()
            for fname in ("kernel", "initrd", "system.qcow2", "userdata-overlay.qcow2", "persistent.qcow2"):
                (inst / fname).touch()
            with patch.object(setup_env.sys, "platform", "darwin"), \
                    patch("setup_env.check_qemu", return_value={"ok": True, "dir": "/qemu", "version": "QEMU 9.2.3"}), \
                    patch("setup_env.check_adb", return_value={"ok": True, "path": "/adb", "version": "adb 36"}), \
                    patch("setup_env.check_scrcpy", return_value={"ok": True, "path": "/scrcpy", "version": "scrcpy 5.0.1"}), \
                    patch("setup_env.shutil.which", return_value="/usr/bin/xcrun"), \
                    patch("setup_env.window_helper", return_value=Path("/tmp/windowctl")) as wh, \
                    patch("setup_env.menubar_helper", return_value=Path("/tmp/menubar")) as mh, \
                    patch("setup_env.devices", return_value={"demo": (inst, 16525)}):
                report = cfctl.execute(cfctl.parser().parse_args(["setup", "--strict"]))
            self.assertTrue(report["ready"])
            self.assertEqual(report["issues"], [])
            self.assertEqual(report["checks"]["helpers"]["compiled"]["windowctl"], "/tmp/windowctl")
            self.assertEqual(report["checks"]["helpers"]["compiled"]["menubar"], "/tmp/menubar")
            wh.assert_called_once()
            mh.assert_called_once()

    def test_setup_strict_raises_when_checks_fail(self):
        with patch.object(setup_env.sys, "platform", "darwin"), \
                patch("setup_env.check_qemu", return_value={"ok": False, "error": "缺少 qemu"}), \
                patch("setup_env.check_adb", return_value={"ok": True, "path": "/adb"}), \
                patch("setup_env.check_scrcpy", return_value={"ok": False, "error": "缺少 scrcpy"}), \
                patch("setup_env.devices", return_value={}):
            report = cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only"]))
            self.assertFalse(report["ready"])
            self.assertGreaterEqual(len(report["issues"]), 3)
            with self.assertRaisesRegex(RuntimeError, "环境检查未通过"):
                cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--strict"]))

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

    def test_setup_rejects_conflicting_image_flags(self):
        with self.assertRaisesRegex(ValueError, "--check-only"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--check-only", "--image", "a.zip", "--name", "demo"]))
        with self.assertRaisesRegex(ValueError, "二选一"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--image", "a.zip", "--name", "demo", "--dest", "/tmp/x"]))
        with self.assertRaisesRegex(ValueError, "须指定"):
            cfctl.execute(cfctl.parser().parse_args(["setup", "--image", "a.zip"]))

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
