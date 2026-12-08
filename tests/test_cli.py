import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cfctl
from parity import application, focused, PACKAGE

ROOT = Path(cfctl.__file__).parent


class RoutingTests(unittest.TestCase):
    def test_window_positions_follow_client_lifetime(self):
        from contextlib import ExitStack
        from desktop_windows import start_client
        device = cfctl.Device("original", 5)
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as clients, \
                patch("desktop_windows.window_helper"), patch.object(device, "run", return_value="0 0 1800 1000"):
            def spawn(cmd, **kwargs):
                descriptors = kwargs["pass_fds"]
                lease = clients.enter_context(os.fdopen(os.dup(descriptors[0]), "w")) if descriptors else None
                return cmd, lease
            with patch("desktop_windows.subprocess.Popen", side_effect=spawn):
                def open_client():
                    return start_client(device, ["scrcpy"], {}, Path(tmp), None, True, (720, 1280))
                first, second, third, fourth = (open_client() for _ in range(4))
                self.assertEqual(len({row[0][-2] for row in (first, second, third)}), 3)
                self.assertEqual(fourth[0], ["scrcpy"])
                second[1].close()
                self.assertEqual(open_client()[0], second[0])

    def test_window_uses_selected_serial_and_package(self):
        args = cfctl.parser().parse_args(["--device", "recovered", "window", "open", "com.android.settings"])
        with tempfile.TemporaryDirectory() as tmp, patch.object(cfctl.sys, "platform", "darwin"), \
                patch.object(cfctl.Device, "ready"), patch.object(cfctl.Device, "run", return_value="scrcpy"), \
                patch.object(cfctl, "devices", return_value={"recovered": (Path(tmp),16522)}), \
                patch.object(cfctl.Device, "shell", return_value="package:/system/Settings.apk"), \
                patch("desktop_windows.shutil.which", side_effect=lambda name: "/usr/bin/" + name), \
                patch("desktop_windows.subprocess.Popen") as run:
            run.return_value.pid=1234
            run.return_value.poll.return_value=None
            run.return_value.wait.return_value=0
            self.assertTrue(cfctl.execute(args)["closed"])
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("--serial") + 1], "127.0.0.1:16522")
            self.assertIn("--start-app=com.android.settings", command)
            self.assertIn("--flex-display", command)
            self.assertEqual(run.call_args.kwargs["env"]["ADB_SERVER_SOCKET"], "tcp:127.0.0.1:5037")
            with patch("desktop_windows.vm_headless", return_value=True), \
                    patch("desktop_windows.window_helper", return_value="helper"), \
                    patch.object(cfctl.Device, "run", side_effect=lambda cmd, **kw: "0 0 1920 1080"
                                 if cmd[-1] == "desktop" else "scrcpy"):
                cfctl.execute(args)
                self.assertIn("--video-codec=vp8", run.call_args.args[0])
                self.assertIn("--force-adb-forward", run.call_args.args[0])
                self.assertIn("--window-x=0", run.call_args.args[0])
                args.video_codec = "h264"
                cfctl.execute(args)
                self.assertIn("--video-codec=h264", run.call_args.args[0])

    def test_window_mode_does_not_restart_a_running_cocoa_guest(self):
        args = cfctl.parser().parse_args(["--device", "original", "device", "start", "--app-windows"])
        with patch.object(cfctl.sys, "platform", "darwin"), patch.object(cfctl, "vm_running", return_value=True), \
                patch.object(cfctl, "vm_headless", return_value=False), patch.object(cfctl.Device, "run") as launch:
            with self.assertRaisesRegex(ValueError, "Cocoa"):
                cfctl.execute(args)
            launch.assert_not_called()

    def test_window_is_local_only_and_rejects_scrcpy_prefix(self):
        from cf_api import command, RequestError
        with self.assertRaises(RequestError):
            command({"device": "original", "args": ["window", "open", "com.android.settings"]}, Path("."))
        args = cfctl.parser().parse_args(["--device", "original", "window", "open", "+com.android.settings"])
        with patch.object(cfctl.sys, "platform", "darwin"), patch.object(cfctl.Device, "ready"), \
                patch.object(cfctl.Device, "shell") as shell:
            with self.assertRaisesRegex(ValueError, "包名"):
                cfctl.execute(args)
            shell.assert_not_called()

    def test_api_command_caps_default_timeout_and_blocks_help_at_any_position(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from cf_api import command, RequestError
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            for bad in (["device", "--help"], ["device", "clone", "--help"], ["device", "clone", "-h"]):
                with self.subTest(bad=bad), self.assertRaises(RequestError) as ctx:
                    command({"device": "original", "args": bad}, Path("."))
                self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")
        captured = {}

        def fake_execute(args, *, artifacts=None, max_timeout=None):
            captured["max_timeout"] = max_timeout
            captured["args"] = args
            return {"ok": True}

        with patch("cf_api.execute", side_effect=fake_execute):
            status, payload = command({"device": "linux-1", "args": ["device", "wait"]}, Path("."))
            self.assertEqual(status, 200)
            self.assertEqual(captured["max_timeout"], 900)
            status, _ = command({"device": "original", "args": ["shell", "df", "-h"]}, Path("."))
            self.assertEqual(status, 200)
            self.assertEqual(captured["args"].command, ["df", "-h"])

        args = cfctl.parser().parse_args(["--device", "linux-1", "device", "wait"])
        with patch.object(cfctl, "Device") as mock_device:
            mock_device.return_value.cvd = None
            mock_device.return_value.ready.return_value = {"boot_completed": True}
            cfctl.execute(args, max_timeout=900)
            self.assertEqual(mock_device.call_args.args, ("linux-1", 900))

    def test_set_text_refuses_password_and_ambiguous_focus(self):
        device = cfctl.Device("original", 5)
        args = cfctl.parser().parse_args(["ui", "set-text", "--focused", "北京"])
        password = {"class": "android.widget.EditText", "password": "true", "focused": "true"}
        with patch.object(device, "shell") as shell:
            with patch.object(cfctl, "matching_nodes", return_value=[password]):
                with self.assertRaisesRegex(ValueError, "普通 EditText"):
                    cfctl.ui(device, args)
            with patch.object(cfctl, "matching_nodes", return_value=[password, password]):
                with self.assertRaisesRegex(RuntimeError, "多个控件"):
                    cfctl.ui(device, args)
            shell.assert_not_called()

    def test_unicode_missing_helper_preserves_existing_text(self):
        device = cfctl.Device("original", 5)
        node = {"class": "android.widget.EditText", "text": "existing"}
        with patch.object(device, "shell", return_value="") as shell:
            with self.assertRaisesRegex(RuntimeError, "text.apk"):
                cfctl.replace_text(device, node, "content-desc", "Field", "北京🙂")
            shell.assert_called_once_with("pm", "list", "instrumentation", "dev.cuttlefish.cfctl.text")

    def test_unicode_selector_and_value_reach_instrumentation(self):
        text = "北京 A座 302🙂"
        device = cfctl.Device("original", 5)
        for key in ("resource-id", "content-desc"):
            with self.subTest(key=key):
                node = {"class": "android.widget.EditText", "focused": "true",
                        "package": PACKAGE, key: "field", "text": "initial"}
                updated = dict(node, text=text)
                with patch.object(cfctl, "matching_nodes", side_effect=[[node], [updated]]), \
                        patch.object(device, "shell", side_effect=[
                            "instrumentation:dev.cuttlefish.cfctl.text/.SetText",
                            "INSTRUMENTATION_RESULT: cfctl=ok\nINSTRUMENTATION_CODE: -1"]) as shell:
                    self.assertEqual(cfctl.replace_text(device, node, key, "field", text), [updated])
                    shell.assert_called_with("am", "instrument", "-w", "-r", "-e", "pkg", PACKAGE,
                                             "-e", "key", key, "-e", "selector", "field", "-e", "value",
                                             base64.b64encode(text.encode()).decode(), "dev.cuttlefish.cfctl.text/.SetText")

    def test_wait_retries_until_tree_is_available(self):
        device = cfctl.Device("original", 5)
        args = cfctl.parser().parse_args(["ui", "wait", "--text", "READY"])
        node = {"text": "READY"}
        attempts = [cfctl.UiNotReady("could not get idle state"), [], [node]]
        with patch.object(cfctl, "matching_nodes", side_effect=attempts), patch("cfctl.time.sleep"):
            self.assertEqual(cfctl.ui(device, args), [node])

    def test_no_implicit_target(self):
        args = cfctl.parser().parse_args(["input", "tap", "0", "0"])
        with self.assertRaises(ValueError):
            cfctl.execute(args)

    def test_offline_target_never_receives_action(self):
        args = cfctl.parser().parse_args(["--device", "original", "app", "uninstall", PACKAGE])
        with patch.object(cfctl.Device, "status", return_value={"boot_completed": False}), \
                patch.object(cfctl.Device, "adb") as adb:
            with self.assertRaises(RuntimeError):
                cfctl.execute(args)
            adb.assert_not_called()

    def test_foreign_listener_cannot_receive_app_command(self):
        device = cfctl.Device("original", 5)
        header = ",state,\n"
        listener = f"tcp6 ::1.{device.port}<->*.*,Listen,\n"
        with tempfile.TemporaryDirectory() as tmp:
            device.directory = Path(tmp)
            (device.directory / "qemu.pid").write_text("120")
            with patch.object(cfctl, "vm_running", return_value=True), \
                    patch("cvd_host.platform.system", return_value="Darwin"), \
                    patch.object(device, "run") as run, patch.object(device, "adb") as adb:
                run.return_value = header + "qemu.120,,\n" + listener
                adb.side_effect = ["device", "1"]
                self.assertTrue(device.ready()["owns_port"])
                adb.side_effect = None
                adb.return_value = "device"
                foreign = "unrelated.121,,\n" + listener
                for output in (header, header + foreign, header + "qemu.120,,\n" + listener + foreign):
                    with self.subTest(output=output):
                        run.return_value = output
                        adb.reset_mock()
                        with self.assertRaisesRegex(RuntimeError, "未就绪"):
                            device.ready()
                        adb.assert_called_once_with("get-state", check=False, limit=2)
                for output, error in (("", "nettop 未返回 TCP 表头"),
                                      (header + "unrelated.0,,\n" + listener, "监听进程 PID")):
                    with self.subTest(output=output):
                        run.return_value = output
                        adb.reset_mock()
                        with self.assertRaisesRegex(RuntimeError, error):
                            device.ready()
                        adb.assert_not_called()


@unittest.skipUnless(os.environ.get("CF_TEST_CLI") == "1", "需要两个已启动的直启实例及 Android SDK")
class LiveCliTests(unittest.TestCase):
    def cli(self, *args, target="original"):
        cmd = [sys.executable, "-B", ROOT / "cfctl.py", "--device", target, "--json", *args]
        p = subprocess.run(cmd, text=True, capture_output=True, timeout=45)
        data = json.loads(p.stdout)
        if p.returncode:
            raise RuntimeError(data["error"])
        return data["result"]

    def recovered_state(self):
        def cli(*args):
            return self.cli(*args, target="recovered")

        return sorted(cli("app", "list")), focused(cli)

    def test_install_interact_upgrade_and_isolation(self):
        before = self.recovered_state()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            subprocess.run(["bash", ROOT / "tests/apk/build.sh", work], check=True, timeout=120)
            application(self.cli, work, work, {"checks": {}})
        self.assertEqual(before, self.recovered_state())
