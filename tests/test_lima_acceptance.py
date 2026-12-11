"""Offline checks for cf-qa staging and guest lifecycle cleanup."""
import importlib.util
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

FIXTURES = Path(__file__).resolve().parent / "lima"
spec = importlib.util.spec_from_file_location("lima_acceptance", FIXTURES / "run.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class LimaAcceptanceTests(unittest.TestCase):
    def test_stage_builds_each_case_from_checkout(self):
        cases = {"multi": {"cf-shared"}, "cluster": {"cf-shared", "cf-cluster"},
                 "idp": {"cf-shared", "cf-idp-proxy"}}
        for case, binaries in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp)
                with patch.object(runner.subprocess, "run") as build:
                    runner.stage(case, dest)
                outputs = set()
                for args, kwargs in build.call_args_list:
                    cmd, = args
                    self.assertEqual(cmd[:3], ["go", "build", "-o"])
                    self.assertEqual(cmd[3].parent, dest)
                    outputs.add(cmd[3].name)
                    self.assertEqual(kwargs["cwd"], runner.ROOT / "shared")
                    self.assertEqual(kwargs["env"]["GOOS"], "linux")
                    self.assertEqual(kwargs["env"]["GOARCH"], "arm64")
                self.assertEqual(outputs, binaries)
                assets = ["state.sh", "guest.sh", case + ".sh"]
                if case == "idp":
                    assets.append("mock_oidc_idp.py")
                for name in assets:
                    self.assertEqual((dest / name).read_bytes(), (FIXTURES / name).read_bytes())
                self.assertEqual((dest / "cfctl.py").read_bytes(), (runner.ROOT / "cfctl.py").read_bytes())


class GuestLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.fixture = self.home / "fixture"
        self.fixture.mkdir()
        for name in ("guest.sh", "state.sh"):
            shutil.copyfile(FIXTURES / name, self.fixture / name)
        self.commands = self.home / "commands"
        self.commands.mkdir()
        self.env = dict(os.environ, HOME=tmp.name, PATH=str(self.commands) + ":" + os.environ["PATH"])
        self.command("mountpoint", 'test -e "$HOME/mounted"')
        self.command("ss", "exit 0")
        self.command("sed", "echo force")
        self.command("systemctl", """shift
case $1 in
show) if test -e "$HOME/${!#}"; then echo active; else echo inactive; fi ;;
stop) shift; for unit; do rm "$HOME/$unit" || exit 1; done ;;
start) shift; for unit; do touch "$HOME/$unit" || exit 1; done ;;
*) exit 2 ;;
esac""")
        (self.home / "mounted").touch()
        (self.home / "cf-shared.service").touch()
        (self.home / "linux-1").write_text("ready")
        (self.fixture / "cfctl.py").write_text("""import json, os, pathlib, sys
name = sys.argv[sys.argv.index("--device") + 1]
home = pathlib.Path(os.environ["HOME"])
state = home / name
current = state.read_text() if state.exists() else "off"
args = sys.argv[sys.argv.index("device") + 1:]
if args == ["status"]:
    print(json.dumps({"result": {"conflict": current == "foreign", "host_running": current != "off",
                                  "boot_completed": current == "ready"}}))
elif args == ["start"] and (home / ("fail-" + name)).exists():
    (home / ("fail-" + name)).unlink()
    state.write_text("partial")
    sys.exit(17)
elif args == ["start"] and (home / "no-op-start").exists():
    pass
elif args == ["start"] and current in ("off", "ready"):
    state.write_text("ready")
elif args == ["stop"] and current == "ready" or args == ["stop", "--force"] and current == "partial":
    state.unlink()
else:
    sys.exit(3)
""")

    def command(self, name, script):
        path = self.commands / name
        path.write_text("#!/bin/bash\n" + script + "\n")
        path.chmod(0o755)

    def run_case(self, script):
        (self.fixture / "multi.sh").write_text(script)
        return subprocess.run(["bash", self.fixture / "guest.sh", "multi"], env=self.env,
                              capture_output=True, text=True, timeout=20)

    def assert_initial_state(self):
        self.assertEqual((self.home / "linux-1").read_text(), "ready")
        self.assertFalse((self.home / "linux-2").exists())
        self.assertTrue((self.home / "cf-shared.service").exists())
        self.assertFalse((self.home / "cf-node-report.timer").exists())

    def test_restore_on_success_and_failure(self):
        for status in (0, 17):
            with self.subTest(status=status):
                proc = self.run_case('[[ ! -e "$HOME/cf-shared.service" ]]\ncvd 1 stop\ncvd 2 start\n'
                                     + f"exit {status}\n")
                self.assertEqual(proc.returncode, status, proc.stderr)
                self.assert_initial_state()

    def test_partial_boot_after_failed_restart_and_failed_start(self):
        proc = self.run_case('cvd 1 stop\ntouch "$HOME/fail-linux-1" "$HOME/fail-linux-2"\n'
                             'cvd 1 start || :\ncvd 2 start')
        self.assert_initial_state()
        self.assertEqual(proc.returncode, 17, proc.stderr)

    def test_initial_partial_instance_is_left_untouched(self):
        (self.home / "linux-1").write_text("partial")
        proc = self.run_case('touch "$HOME/ran"')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.home / "ran").exists())
        self.assertEqual((self.home / "linux-1").read_text(), "partial")
        self.assertTrue((self.home / "cf-shared.service").exists())

    def test_restore_reports_unmet_postcondition(self):
        proc = self.run_case('cvd 1 stop\ntouch "$HOME/no-op-start"')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("linux-1", proc.stderr)
        self.assertFalse((self.home / "linux-1").exists())

    def test_restore_refuses_conflicting_instance(self):
        proc = self.run_case('cvd 2 start\nprintf foreign > "$HOME/linux-2"')
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual((self.home / "linux-2").read_text(), "foreign")

    def test_term_after_mount_before_next_command(self):
        self.command("findmnt", 'cat "$HOME/mounted"')
        self.command("sudo", """case $1 in
  mount) echo "$MOUNT_SOURCE" > "$HOME/mounted"; kill -TERM "$PPID" ;;
  losetup) echo /dev/loop7 ;;
  umount) rm "$HOME/mounted" ;;
  *) exit 2 ;;
esac""")
        for source in ("/dev/loop7", "/dev/foreign"):
            with self.subTest(source=source):
                (self.home / "mounted").unlink(missing_ok=True)
                self.env["MOUNT_SOURCE"] = source
                proc = self.run_case('touch "$HOME/ran"')
                if source == "/dev/loop7":
                    self.assertFalse((self.home / "mounted").exists(), proc.stderr)
                    self.assertEqual(proc.returncode, 143, proc.stderr)
                else:
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertEqual((self.home / "mounted").read_text().strip(), source)
                self.assertFalse((self.home / "ran").exists())

    def test_ssh_hangup_after_host_stage_is_removed(self):
        self.check_ssh_loss(hangup=True)

    def test_ssh_eof_after_host_stage_is_removed(self):
        self.check_ssh_loss(hangup=False)

    def check_ssh_loss(self, hangup):
        # Model the ordering where the host has already discarded its share
        # before sshd delivers EOF or HUP to the still-running guest.
        stage = self.home / "host-stage"
        shutil.copytree(self.fixture, stage)
        (stage / "multi.sh").write_text(
            'cvd 1 stop\ncvd 2 start\ntouch "$HOME/entered"\n'
            'while [[ ! -e "$HOME/end" ]]; do sleep 0.05; done\n'
        )
        with subprocess.Popen(["bash", stage / "guest.sh", "multi", "--ssh"], env=self.env,
                              stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as guest:
            try:
                deadline = time.monotonic() + 8
                while not (self.home / "entered").exists():
                    self.assertIsNone(guest.poll())
                    self.assertLess(time.monotonic(), deadline, "guest did not enter scenario")
                    time.sleep(0.02)
                shutil.rmtree(stage)
                guest.stdin.close()
                if hangup:
                    guest.send_signal(signal.SIGHUP)
                status = guest.wait(timeout=6)
            finally:
                (self.home / "end").touch()
                guest.wait(timeout=8)
            self.assertNotEqual(status, 0)
            self.assert_initial_state()
