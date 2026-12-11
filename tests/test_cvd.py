import json
import os
import subprocess
import uuid
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import cfctl
from cvd_host import CvdHost, NAME, detect_instance_num, parse_cvd_device, run_directory


class CvdTests(unittest.TestCase):
    def test_start_recovers_local_adb_with_current_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            device = Mock()
            with patch.dict(os.environ, HOME="/home/test", ADB_SERVER_SOCKET="tcp:invalid:1234",
                            ANDROID_ADB_SERVER_PORT="1234", CF_API_TOKEN="example"), \
                    patch.object(host, "processes", return_value={"conflict": False, "host_running": True}):
                host.lifecycle(device, "start")
            self.assertEqual(device.run.call_args.args[0], ["adb", "-L", "tcp:localhost:5037", "start-server"])
            env = device.run.call_args.kwargs["env"]
            self.assertEqual(env["HOME"], "/home/test")
            self.assertFalse({"ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_PORT", "CF_API_TOKEN"} & env.keys())
            device.ready.assert_called_once_with(wait=True)

    def test_stale_instance_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "cuttlefish/assembly/cuttlefish_config.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"root_dir": str(Path(tmp) / "cuttlefish"), "instances": {
                "1": {"instance_dir": "/unrelated", "serial_number": "A", "adb_host_port": 6520}}}))
            with self.assertRaisesRegex(ValueError, "其他运行目录"):
                CvdHost(Path(tmp))

    def test_foreign_listener_and_stale_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            d = Mock()
            d.run.return_value = ",state,\nunrelated.77,,\ntcp4 *:6520<->*:*,Listen,"
            with patch("cvd_host.platform.system", return_value="Darwin"), patch.object(Path, "is_file", return_value=False):
                state = host.processes(d)
            self.assertTrue(state["conflict"])
            self.assertFalse(state["owns_port"])
            self.assertFalse(state["host_running"])

    def test_darwin_listener_pid_and_registered_descendants(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            registry = json.dumps({"instances": {"1": {"config_path": str(host.config), "run_cvd_pid": 10}}})
            d = Mock()
            d.run.side_effect = [",state,\nadb.proxy.22,,\ntcp4 127.0.0.1:6520<->*:*,Listen,\n"
                                 "unrelated.77,,\ntcp4 *:6521<->*:*,Listen,\n"
                                 "tcp4 127.0.0.1:6520<->127.0.0.1:2222,Established,",
                                 "10", "21", "22", "", "21"]
            with patch("cvd_host.platform.system", return_value="Darwin"), \
                    patch.object(Path, "is_file", return_value=True), patch.object(Path, "read_text", return_value=registry):
                self.assertEqual(host.processes(d), dict(host_running=True, qemu=True, owns_port=True, conflict=False))

    def test_linux_instance_conflict_before_adb_listens(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            d = Mock()
            d.run.side_effect = ["10 1 run_cvd", ""]
            with patch("cvd_host.platform.system", return_value="Linux"), \
                    patch.object(Path, "readlink", return_value=Path("/other/cuttlefish/instances/cvd-1")):
                self.assertTrue(host.processes(d)["conflict"])

    def test_crosvm_android_process_is_distinct_from_access_point(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            host.vm_manager = "crosvm"
            host.crosvm_socket = Path("/tmp/test/internal/crosvm_control.sock")
            rows = "10 1 run_cvd\n11 10 crosvm\n12 10 socket_vsock_pr"
            with patch("cvd_host.platform.system", return_value="Linux"), \
                    patch.object(Path, "readlink", return_value=host.directory):
                for name, expected in (("ap_control.sock", False), ("crosvm_control.sock", True)):
                    d = Mock()
                    d.run.side_effect = [rows, "12"]
                    argv = b"crosvm\0run\0--socket=/tmp/test/internal/" + name.encode() + b"\0"
                    with self.subTest(name=name), patch.object(Path, "read_bytes", return_value=argv):
                        state = host.processes(d)
                        self.assertEqual(state["crosvm"], expected)
                        self.assertFalse(state["qemu"])
                        self.assertTrue(state["owns_port"])

    def test_existing_run_cannot_change_vm_manager(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            host.vm_manager = "qemu_cli"
            device = cfctl.Device.__new__(cfctl.Device)
            device.deadline = float("inf")
            with patch.dict(os.environ, CF_LINUX_VM_MANAGER="crosvm"), \
                    patch("cvd_host.platform.system", return_value="Linux"), \
                    patch.object(device, "run"), \
                    patch.object(host, "processes", return_value=dict(conflict=False, host_running=False)), \
                    self.assertRaisesRegex(ValueError, "独立的 CF_RUN"):
                host.lifecycle(device, "start")

    def test_serial_mismatch_blocks_uninstall_and_shutdown(self):
        for command in (["app", "uninstall", "example.fixture"], ["device", "stop"]):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tmp:
                with patch("cfctl.run_directory", return_value=Path(tmp)), \
                        patch.object(CvdHost, "processes", side_effect=lambda d: dict(
                            conflict=False, host_running=True, qemu=True, owns_port=True)), \
                        patch.object(cfctl.Device, "adb", side_effect=["device", "FOREIGN"]) as adb:
                    with self.assertRaisesRegex(RuntimeError, "未就绪"):
                        cfctl.execute(cfctl.parser().parse_args(["--device", NAME, *command]))
                    self.assertEqual([args.args[0] for args in adb.call_args_list], ["get-state", "shell"])
                    self.assertEqual(adb.call_args.args[1:], ("getprop", "ro.serialno"))

    def test_identified_guest_can_power_off_before_framework_is_ready(self):
        with tempfile.TemporaryDirectory() as tmp, patch("cfctl.run_directory", return_value=Path(tmp)):
            device = cfctl.Device(NAME, 5)
            host = device.cvd
            host.serial = "LOCAL"
            log = host.directory / "logs/kernel.log"
            log.parent.mkdir(parents=True)
            log.write_bytes(b"old boot: reboot: Power down\n")
            online = dict(conflict=False, host_running=True, qemu=True, owns_port=True)
            offline = dict(conflict=False, host_running=False, qemu=False, owns_port=False)

            def adb(*args, **kwargs):
                if args == ("shell", "su", "0", "reboot", "-p"):
                    with log.open("ab") as stream:
                        stream.write(b"reboot: Power down\n")
                    return ""
                return {("get-state",): "device", ("shell", "getprop", "ro.serialno"): "LOCAL",
                        ("shell", "getprop", "sys.boot_completed"): ""}[args]

            with patch.object(host, "processes", side_effect=[online.copy(), online.copy(), offline]), \
                    patch.object(device, "adb", side_effect=adb), patch.object(device, "run") as run:
                self.assertTrue(host.lifecycle(device, "stop")["guest_shutdown"])
                self.assertEqual(run.call_args.args[0][0], host.run / "bin/stop_cvd")

    def test_force_stop_runs_stop_cvd_without_adb_and_checks_ownership(self):
        with tempfile.TemporaryDirectory() as tmp, patch("cfctl.run_directory", return_value=Path(tmp)):
            online = dict(conflict=False, host_running=True, qemu=True, owns_port=True)
            offline = dict(conflict=False, host_running=False, qemu=False, owns_port=False)
            conflict = dict(conflict=True, host_running=True, qemu=True, owns_port=False)
            with patch.object(CvdHost, "processes", side_effect=[online, offline]), \
                    patch.object(cfctl.Device, "adb") as adb, patch.object(cfctl.Device, "run") as run:
                result = cfctl.execute(cfctl.parser().parse_args(["--device", NAME, "device", "stop", "--force"]))
            self.assertEqual(result, {"forced": True, "guest_shutdown": False,
                                      "host_running": False, "port_closed": True})
            adb.assert_not_called()
            self.assertEqual(run.call_args.args[0][0], Path(tmp) / "bin/stop_cvd")

            for state, pattern in ((offline, "宿主进程"), (conflict, "其他进程")):
                with self.subTest(state=state), patch.object(CvdHost, "processes", return_value=state), \
                        patch.object(cfctl.Device, "run") as run:
                    with self.assertRaisesRegex(RuntimeError, pattern):
                        cfctl.execute(cfctl.parser().parse_args(["--device", NAME, "device", "stop", "--force"]))
                    run.assert_not_called()

    def test_tcg_launcher_preserves_disk_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "bin/aarch64-linux-gnu/qemu/qemu-system-aarch64"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            binary.chmod(0o755)
            launcher = cfctl.ROOT / "linux-tcg/qemu-system-aarch64"
            env = dict(os.environ, ANDROID_HOST_OUT=tmp)
            cmd = [launcher, "-accel", "kvm", "-cpu", "host", "-drive", "file=a b.img"]
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(proc.stdout.splitlines(),
                             ["-accel", "tcg,thread=multi", "-cpu", "max", "-drive", "file=a b.img"])

    def test_reconnect_mode_requires_stopped_darwin_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = CvdHost(Path(tmp))
            state = {"conflict": False, "host_running": True}
            with patch.object(host, "processes", return_value=state), patch("cvd_host.platform.system", return_value="Darwin"):
                with self.assertRaisesRegex(ValueError, "先正常关闭"):
                    host.lifecycle(Mock(), "start", reconnect_snapshots=True)
            with patch.object(host, "processes", return_value=state), patch("cvd_host.platform.system", return_value="Linux"):
                with self.assertRaisesRegex(ValueError, "Darwin"):
                    host.lifecycle(Mock(), "start", reconnect_snapshots=True)
            self.assertFalse((host.run / ".cfctl-reconnect").exists())

    def test_direct_disk_commands_refuse_cvd(self):
        for argv in (["device", "delete"], ["device", "clone", "bad"], ["snapshot", "save", "bad"],
                     ["snapshot", "live-restore", "bad"]):
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as tmp, \
                    patch("cfctl.run_directory", return_value=Path(tmp)):
                with self.assertRaisesRegex(ValueError, "直启"):
                    cfctl.execute(cfctl.parser().parse_args(["--device", NAME, *argv]))

    def test_kvm_largepages_only_replaces_main_ram_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "bin/aarch64-linux-gnu/qemu/qemu-system-aarch64"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            binary.chmod(0o755)
            launcher = cfctl.ROOT / "linux-kvm/qemu-system-aarch64"
            env = dict(os.environ, ANDROID_HOST_OUT=tmp, CF_KVM_HUGETLBFS="/huge,pages")
            pmem = "memory-backend-file,id=objpmem0,share=on,mem-path=/persist"
            ram = "memory-backend-file,id=vm_ram,size=3072M,share=on,mem-path=/regular"
            args = ["-accel", "kvm", "-object", pmem, "-object", ram]
            proc = subprocess.run([launcher, *args], env=env, check=True, text=True, capture_output=True)
            self.assertEqual(proc.stdout.splitlines(), [*args[:-1], ram.replace("/regular", "/huge,,pages")])
            bad = subprocess.run([launcher, "-object", pmem], env=env, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)

    def test_multi_instance_parameterization_and_process_isolation(self):
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            run1, run2 = Path(tmp1).resolve(), Path(tmp2).resolve()
            cfg2 = run2 / "cuttlefish/assembly/cuttlefish_config.json"
            cfg2.parent.mkdir(parents=True)
            cfg2.write_text(json.dumps({
                "root_dir": str(run2 / "cuttlefish"),
                "instances_uds_dir": "/tmp/cf_avd_1000",
                "webrtc_sig_server_port": 8443,
                "instances": {
                    "2": {
                        "instance_dir": str(run2 / "cuttlefish/instances/cvd-2"),
                        "adb_host_port": 6521,
                        "serial_number": "CUTTLEFISHCVD02",
                        "vm_manager": "crosvm",
                        "vsock_guest_cid": 17,
                        "webrtc_device_id": "cvd-2",
                        "webrtc_start_sig_server": True,
                    }
                },
            }))
            with patch("cvd_host.platform.system", return_value="Linux"):
                self.assertEqual(parse_cvd_device("linux-2"), 2)
                self.assertIsNone(parse_cvd_device("darwin-2"))
                with self.assertRaises(ValueError):
                    parse_cvd_device("linux-0")
                with patch.dict(os.environ, {"CF_RUN": str(run1), "CF_RUN_2": str(run2)}, clear=False):
                    self.assertEqual(run_directory(1), run1)
                    self.assertEqual(run_directory(2), run2)
                    dev2 = cfctl.Device("linux-2", 10)
                    self.assertEqual(dev2.port, 6521)
                    self.assertEqual(dev2.serial, "127.0.0.1:6521")
                    self.assertEqual(dev2.cvd.instance_num, 2)
                    self.assertEqual(dev2.cvd.cvd_id, "cvd-2")
                    self.assertEqual(dev2.cvd.vsock_cid, 17)
                    self.assertEqual(dev2.cvd.webrtc_sig_port, 8444)
                    self.assertEqual(dev2.cvd.crosvm_socket,
                                     Path("/tmp/cf_avd_1000/cvd-2/internal/crosvm_control.sock"))
                self.assertEqual(detect_instance_num(run2), 2)

                # A running cvd-1 in another directory must NOT mark cvd-2 as conflicting,
                # whereas a second cvd-2 in another directory MUST be flagged as conflict.
                host2 = CvdHost(run2, 2)
                rows = "10 1 run_cvd\n20 1 run_cvd\n21 20 crosvm"
                links = {
                    Path("/proc/10/cwd"): run1 / "cuttlefish/instances/cvd-1",
                    Path("/proc/20/cwd"): host2.directory,
                }
                d = Mock()
                d.run.side_effect = [rows, "20"]
                argv = f"crosvm\0run\0--socket={host2.crosvm_socket}\0".encode()
                with patch.object(Path, "readlink", autospec=True, side_effect=lambda p: links[p]), \
                        patch.object(Path, "read_bytes", return_value=argv):
                    state = host2.processes(d)
                self.assertEqual(state, dict(host_running=True, qemu=False, crosvm=True,
                                             owns_port=True, conflict=False))

                dup_links = {
                    Path("/proc/10/cwd"): Path("/other/cuttlefish/instances/cvd-2"),
                    Path("/proc/20/cwd"): host2.directory,
                }
                d = Mock()
                d.run.side_effect = [rows, "20"]
                with patch.object(Path, "readlink", autospec=True, side_effect=lambda p: dup_links[p]), \
                        patch.object(Path, "read_bytes", return_value=argv):
                    self.assertTrue(host2.processes(d)["conflict"])

    def test_cold_backup_supports_non_default_instance_num(self):
        import io
        import shutil
        import tarfile
        from shared.cold_backup import export, restore

        if not shutil.which("zstd"):
            self.skipTest("需要 zstd")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run2 = base / "run-2"
            inst2 = run2 / "cuttlefish/instances/cvd-2"
            (inst2 / "logs").mkdir(parents=True)
            (inst2 / "logs/kernel.log").write_text("ephemeral log")
            (inst2 / "overlay.img").write_bytes(b"instance-2-overlay")
            cfg = run2 / "cuttlefish/assembly/cuttlefish_config.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({
                "root_dir": str(run2 / "cuttlefish"),
                "instances": {"2": {
                    "instance_dir": str(inst2),
                    "adb_host_port": 6521,
                    "serial_number": "CVD02",
                }},
            }))
            backup = base / "backup-2"
            restored = base / "restored-2"
            offline = dict(host_running=False, qemu=False, owns_port=False, conflict=False)

            real_run = subprocess.run

            def fake_gnu_tar(cmd, *, input, check):
                archive_path = Path(cmd[cmd.index("-cf") + 1])
                entries = [os.fsdecode(item) for item in input.split(b"\0") if item]
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w") as tf:
                    for rel in entries:
                        tf.add(run2 / rel, arcname=rel, recursive=False)
                archive_path.write_bytes(real_run(["zstd", "-qc"], input=raw.getvalue(),
                                                  stdout=subprocess.PIPE, check=True).stdout)

            with patch.object(CvdHost, "processes", return_value=offline), \
                    patch("shared.cold_backup.subprocess.run", side_effect=fake_gnu_tar):
                export(run2, backup)
            manifest = json.loads((backup / "manifest.json").read_text())
            self.assertEqual(manifest["instance_num"], 2)
            restore(backup, restored)
            self.assertEqual((restored / "cuttlefish/instances/cvd-2/overlay.img").read_bytes(),
                             b"instance-2-overlay")
            self.assertFalse((restored / "cuttlefish/instances/cvd-2/logs").exists())


@unittest.skipUnless(os.environ.get("CF_TEST_DARWIN_CYCLE") == "1" and NAME == "darwin-1",
                     "需要已停止的 Darwin Cuttlefish 和两个已启动的直启实例")
class DarwinLifecycleTests(unittest.TestCase):
    def test_restart_preserves_data_and_other_instances(self):
        from parity import guest

        def controls():
            result = {}
            for name in ("original", "recovered"):
                status = guest(name, "device", "status")
                self.assertTrue(status["boot_completed"], name)
                directory = cfctl.devices()[name][0]
                result[name] = (directory / "qemu.pid").read_text().strip()
            return result

        before = controls()
        initial = guest(NAME, "device", "status")
        self.assertFalse(initial["host_running"])
        self.assertFalse(initial["conflict"])
        marker = "/data/local/tmp/cfctl-" + uuid.uuid4().hex
        for cycle in (1, 2):
            guest(NAME, "device", "start")
            try:
                if cycle == 1:
                    qmp = guest(NAME, "doctor")["qmp"]
                    self.assertIsInstance(qmp["query-migrate"], dict)
                    guest(NAME, "shell", "touch", marker)
                else:
                    guest(NAME, "shell", "test", "-f", marker)
                    guest(NAME, "shell", "rm", marker)
            finally:
                stopped = guest(NAME, "device", "stop")
            self.assertTrue(stopped["guest_shutdown"] and stopped["port_closed"])
            self.assertEqual(before, controls())


class ParityReportTests(unittest.TestCase):
    def test_compare_requires_distinct_hosts_and_matching_inputs(self):
        from parity import CHECKS, compare

        with tempfile.TemporaryDirectory() as tmp:
            a, b = (Path(tmp) / name for name in ("a.json", "b.json"))
            report = dict(ok=True, host="Darwin", inputs={"build": "14781626"}, guest={},
                          checks=dict.fromkeys(CHECKS, True))
            a.write_text(json.dumps(report))
            b.write_text(json.dumps(report))
            with self.assertRaisesRegex(RuntimeError, "实际报告"):
                compare(a, b)
            b.write_text(json.dumps(dict(report, host="Linux", inputs={"build": "other"})))
            with self.assertRaisesRegex(RuntimeError, "inputs"):
                compare(a, b)
            b.write_text(json.dumps(dict(report, host="Linux", ok=False)))
            with self.assertRaisesRegex(RuntimeError, "完整回归"):
                compare(a, b)
            b.write_text(json.dumps(dict(report, host="Linux", kvm={"enabled": False})))
            with self.assertRaisesRegex(RuntimeError, "加速器"):
                compare(a, b, "kvm")
