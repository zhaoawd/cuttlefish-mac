import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

from unittest.mock import patch

import phone
from cfctl import qmp_status


ROOT = Path(__file__).resolve().parents[1]


class PhoneDisplayTests(unittest.TestCase):
    def test_cocoa_requests_bgra_and_headless_keeps_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for filename in ("kernel", "initrd", "userdata-overlay.qcow2", "persistent.raw", "system.qcow2"):
                (directory / filename).touch()
            for display, expected in (("cocoa", "cocoa,use-bgra=on"), ("none", "none")):
                with self.subTest(display=display), patch.object(phone, "PHONE", directory), \
                        patch.dict(os.environ, CF_PHONE_DISPLAY=display), patch("phone.subprocess.Popen") as popen:
                    phone.start_vm(None, None)
                    args = popen.call_args.args[0]
                    self.assertEqual(args[args.index("-display") + 1], expected)

    def test_network_toggle_controls_slirp_restrict(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for filename in ("kernel", "initrd", "userdata-overlay.qcow2", "persistent.raw", "system.qcow2"):
                (directory / filename).touch()
            with patch.object(phone, "PHONE", directory), patch("phone.subprocess.Popen") as popen:
                with patch.dict(os.environ, {"CF_PHONE_NETWORK": "off"}):
                    phone.start_vm(None, None)
                    args = popen.call_args.args[0]
                    nics = [args[i + 1] for i, v in enumerate(args) if v == "-nic"]
                    self.assertEqual(len(nics), 1)
                    self.assertIn("restrict=on", nics[0])
                with patch.dict(os.environ, {"CF_PHONE_NETWORK": "on"}):
                    phone.start_vm(None, None)
                    args = popen.call_args.args[0]
                    nics = [args[i + 1] for i, v in enumerate(args) if v == "-nic"]
                    self.assertEqual(len(nics), 2)
                    self.assertIn("restrict=on", nics[0])
                    self.assertIn("net=10.0.3.0/24", nics[1])
                with patch.dict(os.environ, {"CF_PHONE_NETWORK": "invalid"}):
                    with self.assertRaisesRegex(ValueError, "CF_PHONE_NETWORK"):
                        phone.start_vm(None, None)

    def test_instance_id_persists_and_guards_guest_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            first = phone.instance_id(directory)
            self.assertEqual(len(first), 16)
            self.assertEqual(phone.instance_id(directory), first)
            with patch("phone.adb", side_effect=["CUTTLEFISH-DIRECT", first]):
                self.assertTrue(phone.guest_matches_instance(directory))
            with patch("phone.adb", side_effect=["CUTTLEFISH-DIRECT", ""]):
                self.assertTrue(phone.guest_matches_instance(directory))
            with patch("phone.adb", side_effect=["CUTTLEFISH-DIRECT", "0" * 16]):
                self.assertFalse(phone.guest_matches_instance(directory))
            with patch("phone.adb", return_value="OTHER-DEVICE"):
                self.assertFalse(phone.guest_matches_instance(directory))

    def test_bootconfig_includes_m1_low_pcie_ecam_and_serial_logs_kernel(self):
        bootconfig = (ROOT / "manifests/phone.bootconfig").read_text()
        self.assertIn("androidboot.boot_devices=4010000000.pcie,3f000000.pcie\n", bootconfig)
        recovery_src = (ROOT / "recovery.py").read_text()
        self.assertIn("androidboot.boot_devices=4010000000.pcie,3f000000.pcie", recovery_src)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for filename in ("kernel", "initrd", "userdata-overlay.qcow2", "persistent.raw", "system.qcow2"):
                (directory / filename).touch()
            with patch.object(phone, "PHONE", directory), patch("phone.subprocess.Popen") as popen:
                phone.start_vm(None, None)
                args = popen.call_args.args[0]
                self.assertEqual(args[args.index("-serial") + 1], "file:kernel.log")


@unittest.skipUnless(os.environ.get("CF_TEST_PHONE") and os.environ.get("GUEST_ZIP"),
                     "需要 macOS 图形会话、已同步的 AOSP 和设备 ZIP")
class PhoneTest(unittest.TestCase):
    def test_fresh_phone(self):
        archive = Path(os.environ["GUEST_ZIP"]).resolve()
        workdir = os.environ.get("CF_TEST_WORKDIR", ROOT / ".local-cf")
        with tempfile.TemporaryDirectory(dir=workdir) as work:
            phone = Path(work) / "phone"
            with socket.socket() as port:
                port.bind(("127.0.0.1", 0))
                adb_port = port.getsockname()[1]
            env = dict(os.environ, CF_PHONE=str(phone), CF_ADB_PORT=str(adb_port), CF_PHONE_DISPLAY="cocoa")
            prepare = [sys.executable, "-B", ROOT / "prepare_phone.py", archive, phone]
            if os.environ.get("CF_TEST_IMAGE_SHA256"):
                prepare += ["--sha256", os.environ["CF_TEST_IMAGE_SHA256"]]
            subprocess.run(prepare,
                           env=env, check=True, timeout=360)
            metadata = json.loads((phone / "image-source.json").read_text())
            if os.environ.get("CF_TEST_IMAGE_SHA256"):
                self.assertEqual(metadata["sha256"], os.environ["CF_TEST_IMAGE_SHA256"])
            fixture = os.environ.get("CF_FIXTURE_APK")
            adb = ["adb", "-s", f"127.0.0.1:{adb_port}"]
            cmd = [sys.executable, "-B", ROOT / "phone.py"]
            try:
                subprocess.run(cmd + ["start"], env=env, check=True, timeout=280)
                status = qmp_status(phone / ".control/qmp.sock")
                self.assertTrue(status["query-status"]["running"])
                self.assertIn("os", [item["device"] for item in status["query-block"]])
                check = subprocess.check_output(cmd + ["verify"], env=env, text=True, timeout=45)
                self.assertIn("com.android.settings/", check)
                self.assertIn("sys.boot_completed=1", check)
                if fixture:
                    subprocess.run([*adb, "install", fixture], check=True, timeout=45)
                subprocess.run([*adb, "shell", "touch", "/data/local/tmp/cf-first-run"], check=True, timeout=10)
                subprocess.run(cmd + ["stop"], env=env, check=True, timeout=75)
                previous = (phone / "boot.log").read_bytes()
                env["CF_PHONE_DISPLAY"] = "none"
                subprocess.run(cmd + ["start"], env=env, check=True, timeout=280)
                subprocess.run([*adb, "shell", "test", "-f", "/data/local/tmp/cf-first-run"], check=True, timeout=10)
                if fixture:
                    self.assertIn(b"package:",subprocess.check_output(
                        [*adb, "shell", "pm", "path", "dev.cuttlefish.cfctl.fixture"], timeout=10))
                self.assertEqual((phone / "boot.previous.log").read_bytes(), previous)
                pid = (phone / "qemu.pid").read_text().strip()
                argv = subprocess.check_output(["ps", "-ww", "-p", pid, "-o", "command="], text=True)
                self.assertIn("-display none ", argv)
                self.assertIn(f"ADB {adb_port}", argv)
                check = subprocess.check_output(cmd + ["verify"], env=env, text=True, timeout=45)
                self.assertIn("com.android.settings/", check)
                png = subprocess.check_output(["adb", "-s", f"127.0.0.1:{adb_port}",
                                               "exec-out", "screencap", "-p"], timeout=20)
                self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            finally:
                if (phone / "qemu.pid").exists():
                    # 独立实例的串口支持在 ADB 未就绪时从来宾正常关机。
                    if subprocess.run(cmd + ["stop"], env=env, timeout=75).returncode:
                        import time
                        with (phone / "console.in").open("wb", buffering=0) as console:
                            console.write(b"\nsu 0 reboot -p\n")
                        for _ in range(60):
                            if not (phone / "qemu.pid").exists():
                                break
                            time.sleep(1)
                    self.assertFalse((phone / "qemu.pid").exists())
