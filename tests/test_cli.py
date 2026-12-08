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
        from desktop_windows import start_client, write_state
        device = cfctl.Device("original", 5)
        alive = {}
        with tempfile.TemporaryDirectory() as tmp, patch("desktop_windows.window_helper"):
            root = Path(tmp)

            def fake_run(cmd, **kwargs):
                if cmd[-1] == "desktop":
                    return "0 0 1800 1000"
                pid = int(cmd[cmd.index("-p") + 1])
                return alive.get(pid, "")

            def spawn(cmd, **kwargs):
                self.assertNotIn("pass_fds", kwargs)
                pid = 2000 + len(alive)
                proc = unittest.mock.MagicMock(pid=pid)
                return proc

            with patch.object(device, "run", side_effect=fake_run), \
                    patch("desktop_windows.subprocess.Popen", side_effect=spawn) as popen:
                def open_client(pkg):
                    proc, slot = start_client(device, ["scrcpy"], {}, root, None, True, (720, 1280))
                    cmd = popen.call_args.args[0]
                    sig = f"Mon --window-title {device.name} · {pkg}"
                    alive[proc.pid] = sig
                    write_state(root / f"{pkg}.json", {"pid": proc.pid, "signature": sig, "placement": slot})
                    return cmd, proc.pid, slot

                first = open_client("com.example.one")
                second = open_client("com.example.two")
                third = open_client("com.example.three")
                fourth = open_client("com.example.four")
                self.assertEqual([first[2], second[2], third[2], fourth[2]], ["left", "center", "right", None])
                self.assertEqual(len({row[0][-2] for row in (first, second, third)}), 3)
                self.assertEqual(fourth[0], ["scrcpy"])
                del alive[second[1]]
                reused = open_client("com.example.five")
                self.assertEqual(reused[2], "center")
                self.assertEqual(reused[0], second[0])
                self.assertFalse((root / "com.example.two.json").exists())

    def test_minimize_throttler_pauses_after_debounce_and_resumes_on_visible_or_close(self):
        from desktop_windows import MinimizeThrottler, write_state
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "com.example.app.json"
            guard = state.with_suffix(".lock")
            write_state(state, {"pid": 4242, "signature": "sig", "scid": "1234abcd", "paused": False})
            signals = []

            def fake_signal(serial, scid, sig):
                signals.append((serial, scid, sig))
                return True

            with patch("desktop_windows.signal_scrcpy_server", side_effect=fake_signal):
                throttler = MinimizeThrottler("127.0.0.1:16521", "1234abcd", 4242, "title", guard, state, "helper",
                                              debounce=1.0)
                # 首次可见前收到 minimized 不应暂停
                self.assertTrue(throttler.step("minimized", 0.0))
                self.assertEqual(signals, [])
                # 窗口可见后开始监听，防抖期内的最小化不暂停
                self.assertTrue(throttler.step("visible", 1.0))
                self.assertTrue(throttler.step("minimized", 2.0))
                self.assertTrue(throttler.step("minimized", 2.5))
                self.assertEqual(signals, [])
                # 超过防抖阈值后发送 SIGSTOP 并更新状态文件
                self.assertTrue(throttler.step("minimized", 3.1))
                self.assertEqual(signals, [("127.0.0.1:16521", "1234abcd", "STOP")])
                self.assertTrue(json.loads(state.read_text())["paused"])
                # 恢复可见立即发送 SIGCONT
                self.assertTrue(throttler.step("visible", 4.0))
                self.assertEqual(signals[-1], ("127.0.0.1:16521", "1234abcd", "CONT"))
                self.assertFalse(json.loads(state.read_text())["paused"])
                # 再次最小化后直接退出，close() 必须补发 SIGCONT 防止僵尸进程
                self.assertTrue(throttler.step("minimized", 5.0))
                self.assertTrue(throttler.step("minimized", 6.2))
                self.assertTrue(throttler.paused)
                throttler.close()
                self.assertEqual(signals[-1], ("127.0.0.1:16521", "1234abcd", "CONT"))

    def test_window_audio_detach_status_and_resume_on_close(self):
        from desktop_windows import write_state
        with tempfile.TemporaryDirectory() as tmp, patch.object(cfctl.sys, "platform", "darwin"), \
                patch.object(cfctl, "devices", return_value={"recovered": (Path(tmp), 16522)}), \
                patch.object(cfctl.Device, "ready"), \
                patch.object(cfctl.Device, "shell", return_value="package:/system/Settings.apk"), \
                patch("desktop_windows.shutil.which", side_effect=lambda name: "/usr/bin/" + name), \
                patch("desktop_windows.window_helper", return_value="helper"), \
                patch("desktop_windows.MinimizeThrottler") as throttler_cls, \
                patch("desktop_windows.subprocess.Popen") as run:
            run.return_value.pid = 5678
            run.return_value.poll.return_value = None
            run.return_value.wait.return_value = 0
            args = cfctl.parser().parse_args(["--device", "recovered", "window", "open", "--audio",
                                              "--no-auto-pause", "com.android.settings"])
            with patch.object(cfctl.Device, "run", return_value="Mon --window-title recovered · com.android.settings"):
                self.assertTrue(cfctl.execute(args)["closed"])
            command = run.call_args.args[0]
            self.assertNotIn("--no-audio", command)
            self.assertFalse(any(part.startswith("--scid=") for part in command), command)
            throttler_cls.assert_not_called()

            # 模拟已暂停的窗口，验证 window status、window close 均正确唤醒与回报
            win_dir = Path(tmp) / ".control/windows"
            win_dir.mkdir(parents=True, exist_ok=True)
            sig = "Mon --window-title recovered · com.android.settings"
            write_state(win_dir / "com.android.settings.json",
                        {"pid": 5678, "signature": sig, "placement": "left", "scid": "1234abcd", "paused": True})
            with patch.object(cfctl.Device, "run", return_value=sig), \
                    patch("desktop_windows.query_window_state", return_value="minimized"):
                rows = cfctl.execute(cfctl.parser().parse_args(["--device", "recovered", "window", "status"]))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["state"], "minimized")
            self.assertTrue(rows[0]["paused"])
            self.assertEqual(rows[0]["placement"], "left")

            with patch.object(cfctl.Device, "run", side_effect=[sig, ""]) as dev_run, \
                    patch("desktop_windows.signal_scrcpy_server", return_value=True) as sig_call:
                closed = cfctl.execute(cfctl.parser().parse_args(
                    ["--device", "recovered", "window", "close", "com.android.settings"]))
            self.assertEqual(closed["operation"], "close")
            sig_call.assert_called_once_with("127.0.0.1:16522", "1234abcd", "CONT")
            self.assertEqual(dev_run.call_args_list[-1].args[0], ["helper", "5678", "close", "recovered · com.android.settings"])

            # 验证 --detach 模式拉起后台托管进程并在窗口就绪后立即返回
            (win_dir / "com.android.settings.json").unlink()
            detached_args = cfctl.parser().parse_args(["--device", "recovered", "window", "open", "--detach",
                                                       "--audio", "com.android.settings"])

            def fake_spawn_bg(cmd, **kwargs):
                self.assertNotIn("--detach", cmd)
                self.assertIn("--audio", cmd)
                self.assertTrue(kwargs.get("start_new_session"))
                write_state(win_dir / "com.android.settings.json",
                            {"pid": 9001, "signature": sig, "placement": "left", "scid": "2222bbbb", "paused": False})
                proc = unittest.mock.MagicMock()
                proc.poll.return_value = None
                return proc

            with patch("desktop_windows.subprocess.Popen", side_effect=fake_spawn_bg), \
                    patch.object(cfctl.Device, "run", return_value=sig), \
                    patch("desktop_windows.query_window_state", return_value="visible"):
                detached = cfctl.execute(detached_args)
            self.assertTrue(detached["detached"])
            self.assertEqual(detached["pid"], 9001)
            self.assertEqual(detached["placement"], "left")

    def test_discover_scid_extracts_child_adb_scid(self):
        from desktop_windows import discover_scid
        sample = (
            "  100 /usr/bin/other scid=deadbeef\n"
            " 9001 /opt/homebrew/bin/adb -s 127.0.0.1:16523 shell CLASSPATH=/data/local/tmp/scrcpy-server.jar "
            "app_process / com.genymobile.scrcpy.Server 5.0.1 scid=3F04ACF8 video_codec=vp8\n"
        )
        self.assertEqual(discover_scid(9001, runner=lambda cmd, check=False: sample), "3f04acf8")
        self.assertIsNone(discover_scid(9999, runner=lambda cmd, check=False: sample))

    def test_window_paste_resumes_paused_server_and_menubar_reuses_single_instance(self):
        from desktop_windows import write_state
        with tempfile.TemporaryDirectory() as tmp, patch.object(cfctl.sys, "platform", "darwin"), \
                patch.object(cfctl, "devices", return_value={"recovered": (Path(tmp), 16522)}), \
                patch("desktop_windows.window_helper", return_value="helper"), \
                patch("desktop_windows.menubar_helper", return_value="menubar-bin"):
            win_dir = Path(tmp) / ".control/windows"
            win_dir.mkdir(parents=True, exist_ok=True)
            sig = "Mon --window-title recovered · com.android.settings"
            write_state(win_dir / "com.android.settings.json",
                        {"pid": 6123, "signature": sig, "placement": "left", "scid": "abcd1234", "paused": True})

            fake_proc = unittest.mock.MagicMock(stdout=b'{"pasted":true,"copied":true}\n')
            with patch.object(cfctl.Device, "run", return_value=sig), \
                    patch("desktop_windows.signal_scrcpy_server", return_value=True) as sig_call, \
                    patch("desktop_windows.subprocess.run", return_value=fake_proc) as sub_run:
                res = cfctl.execute(cfctl.parser().parse_args(
                    ["--device", "recovered", "window", "paste", "--text", "你好🙂", "com.android.settings"]))
            self.assertEqual(res, {"submitted": True, "pasted": True, "copied": True})
            sig_call.assert_called_once_with("127.0.0.1:16522", "abcd1234", "CONT")
            self.assertEqual(sub_run.call_args.args[0],
                             ["helper", "6123", "paste", "recovered · com.android.settings"])
            self.assertEqual(sub_run.call_args.kwargs["input"], "你好🙂".encode())

            # 测试 window menubar --detach 启动及单实例复用
            fake_mb = unittest.mock.MagicMock(pid=7777)
            fake_mb.poll.return_value = None
            mb_sig = "Mon menubar-bin recovered"
            with patch("desktop_windows.subprocess.Popen", return_value=fake_mb) as mb_popen, \
                    patch("desktop_windows.time.sleep"), \
                    patch.object(cfctl.Device, "run", return_value=mb_sig):
                first = cfctl.execute(cfctl.parser().parse_args(
                    ["--device", "recovered", "window", "menubar", "--detach"]))
                second = cfctl.execute(cfctl.parser().parse_args(
                    ["--device", "recovered", "window", "menubar", "--detach"]))
            self.assertTrue(first["detached"])
            self.assertEqual(first["pid"], 7777)
            self.assertTrue(second["already_running"])
            self.assertEqual(mb_popen.call_count, 1)

    def test_device_ready_recovers_offline_adb_and_dead_daemon(self):
        device = cfctl.Device("original", 5)
        states = [
            {"owns_port": True, "adb": "failed to connect to '127.0.0.1:5037': Connection refused", "boot_completed": False},
            {"owns_port": True, "adb": "offline", "boot_completed": False},
            {"owns_port": True, "adb": "device", "boot_completed": True},
        ]
        commands = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            return ""

        with patch.object(device, "status", side_effect=states), \
                patch.object(device, "run", side_effect=fake_run), \
                patch("cfctl.time.sleep"):
            result = device.ready(wait=True)
        self.assertTrue(result["boot_completed"])
        self.assertIn(["adb", "start-server"], commands)
        self.assertIn([*cfctl.LOCAL_ADB, "disconnect", device.serial], commands)
        self.assertEqual(commands.count([*cfctl.LOCAL_ADB, "connect", device.serial]), 2)

    def test_window_auto_reconnect_recovers_unexpected_exit_and_stops_on_clean_close(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cfctl.sys, "platform", "darwin"), \
                patch.object(cfctl, "devices", return_value={"recovered": (Path(tmp), 16522)}), \
                patch.object(cfctl.Device, "ready", return_value={"boot_completed": True}), \
                patch.object(cfctl.Device, "shell", return_value="package:/system/Settings.apk"), \
                patch("desktop_windows.shutil.which", side_effect=lambda name: "/usr/bin/" + name), \
                patch("desktop_windows.window_helper", return_value="helper"), \
                patch("desktop_windows.vm_headless", return_value=True), \
                patch("desktop_windows.vm_running", return_value=True), \
                patch("desktop_windows.time.sleep"):
            first_proc = unittest.mock.MagicMock(pid=4001)
            first_proc.poll.return_value = None
            first_proc.wait.return_value = 1  # unexpected ADB drop
            second_proc = unittest.mock.MagicMock(pid=4002)
            second_proc.poll.return_value = None
            second_proc.wait.return_value = 0  # user closed window cleanly
            sig = "Mon --window-title recovered · com.android.settings"

            def fake_run(cmd, **kwargs):
                if cmd[-1] == "desktop":
                    return "0 0 1920 1080"
                return sig

            args = cfctl.parser().parse_args(["--device", "recovered", "window", "open",
                                              "--auto-reconnect", "--no-auto-pause", "com.android.settings"])
            with patch.object(cfctl.Device, "run", side_effect=fake_run), \
                    patch("desktop_windows.subprocess.Popen", side_effect=[first_proc, second_proc]) as popen:
                res = cfctl.execute(args)
            self.assertTrue(res["closed"])
            self.assertEqual(res["reconnects"], 1)
            self.assertEqual(popen.call_count, 2)
            # 两次均保留在 left 槽位 (--window-x=0)
            self.assertIn("--window-x=0", popen.call_args_list[0].args[0])
            self.assertIn("--window-x=0", popen.call_args_list[1].args[0])

    def test_device_start_network_flag_checks_running_and_passes_env(self):
        args = cfctl.parser().parse_args(["--device", "original", "device", "start", "--network"])
        with patch.object(cfctl, "vm_running", return_value=True), \
                patch.object(cfctl, "vm_network", return_value=False), \
                patch.object(cfctl.Device, "run") as launch:
            with self.assertRaisesRegex(ValueError, "离线网络"):
                cfctl.execute(args)
            launch.assert_not_called()
        with patch.object(cfctl, "vm_running", return_value=False), \
                patch.object(cfctl.Device, "run") as launch, \
                patch.object(cfctl.Device, "ready", return_value={"boot_completed": True}):
            cfctl.execute(args)
            self.assertEqual(launch.call_args.kwargs["env"]["CF_PHONE_NETWORK"], "on")
            self.assertIn("CF_PHONE_TIMEOUT", launch.call_args.kwargs["env"])

    def test_window_uses_selected_serial_and_package(self):
        args = cfctl.parser().parse_args(["--device", "recovered", "window", "open", "com.android.settings"])
        with tempfile.TemporaryDirectory() as tmp, patch.object(cfctl.sys, "platform", "darwin"), \
                patch.object(cfctl.Device, "ready"), patch.object(cfctl.Device, "run", return_value="scrcpy"), \
                patch.object(cfctl, "devices", return_value={"recovered": (Path(tmp),16522)}), \
                patch.object(cfctl.Device, "shell", return_value="package:/system/Settings.apk"), \
                patch("desktop_windows.shutil.which", side_effect=lambda name: "/usr/bin/" + name), \
                patch("desktop_windows.window_helper", return_value="helper"), \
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
