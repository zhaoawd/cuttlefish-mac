"""Offline checks for cf-qa staging and guest lifecycle cleanup."""
import importlib.util
import json
import os
from pathlib import Path
import select
import shlex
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
        self.assertTrue((self.home / "linux-1").is_file(), "linux-1 was left stopped")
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

    def test_direct_io_loop_mount_and_failure_detach(self):
        self.command("findmnt", 'cat "$HOME/mounted"')
        self.command("sudo", """printf '%s\\n' "$*" >> "$HOME/sudo.log"
case $1 in
  losetup)
    if [[ $2 == --find ]]; then
      echo /dev/loop9
    elif [[ $2 == -j ]]; then
      echo /dev/loop9
    fi
    ;;
  mount)
    if [[ -e "$HOME/fail-mount" ]]; then exit 32; fi
    echo "$4" > "$HOME/mounted"
    ;;
  umount) rm "$HOME/mounted" ;;
  *) exit 2 ;;
esac""")
        (self.home / "mounted").unlink(missing_ok=True)
        proc = self.run_case('touch "$HOME/ran"')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.home / "ran").exists())
        calls = (self.home / "sudo.log").read_text().splitlines()
        self.assertIn(f"losetup --find --show --direct-io=on {self.home}/cf-validation.btrfs", calls)
        self.assertIn(f"mount -o compress-force=zstd:1 /dev/loop9 {self.home}/cvd-qa", calls)
        self.assertIn("losetup -d /dev/loop9", calls)
        self.assertIn(f"umount {self.home}/cvd-qa", calls)

        (self.home / "sudo.log").unlink()
        (self.home / "ran").unlink()
        (self.home / "fail-mount").touch()
        proc = self.run_case('touch "$HOME/ran"')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.home / "ran").exists())
        fail_calls = (self.home / "sudo.log").read_text().splitlines()
        self.assertIn("losetup -d /dev/loop9", fail_calls)

    def test_prepare_shmem_hugepages_reclaim_and_compact_guards(self):
        mem = self.home / "memroot"
        for rel in ("proc", "sys/kernel/mm/transparent_hugepage", "sys/fs/cgroup", "proc/sys/vm"):
            (mem / rel).mkdir(parents=True, exist_ok=True)
        policy = mem / "sys/kernel/mm/transparent_hugepage/shmem_enabled"
        meminfo = mem / "proc/meminfo"
        buddy = mem / "proc/buddyinfo"
        reclaim = mem / "sys/fs/cgroup/memory.reclaim"
        compact = mem / "proc/sys/vm/compact_memory"
        reclaim.touch()
        compact.touch()
        self.command("sudo", """if [[ $1 == -n ]]; then shift; fi
if [[ $1 == tee ]]; then
  target=$2
  val=$(cat)
  printf '%s=%s\\n' "$target" "$val" >> "$HOME/mem-ops.log"
  if [[ $target == */memory.reclaim && -e "$HOME/post-reclaim-buddy" ]]; then
    cp "$HOME/post-reclaim-buddy" "$CF_MEM_ROOT/proc/buddyinfo"
  fi
  exit 0
fi
exit 2""")
        env = dict(self.env, CF_MEM_ROOT=str(mem))
        low_buddy = (
            "Node 0, zone DMA 0 0 0 0 0 0 0 0 0 10 500\n"
            "Node 0, zone Normal 0 0 0 0 0 0 0 0 0 18 100\n"
        )  # (10+18)*2 + (500+100)*4 = 2456 MiB
        high_buddy = (
            "Node 0, zone DMA 0 0 0 0 0 0 0 0 0 10 600\n"
            "Node 0, zone Normal 0 0 0 0 0 0 0 0 0 20 250\n"
        )  # (10+20)*2 + (600+250)*4 = 3460 MiB

        def invoke():
            (self.home / "mem-ops.log").unlink(missing_ok=True)
            res = subprocess.run(
                ["bash", "-c", f'set -euo pipefail; source "{self.fixture}/state.sh"; prepare_shmem_hugepages'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            ops = self.home / "mem-ops.log"
            return ops.read_text().splitlines() if ops.exists() else []

        # 1. Healthy memory -> no reclaim and no compact
        policy.write_text("always within_size advise never deny [force]\n")
        meminfo.write_text("MemFree:         4194304 kB\nSwapTotal:             0 kB\n")
        buddy.write_text(high_buddy)
        self.assertEqual(invoke(), [])

        # 2. Low MemFree + fragmented buddyinfo -> exact deficit reclaim + compact
        meminfo.write_text("MemFree:         2617344 kB\nSwapTotal:             0 kB\n")  # 2556 MiB
        buddy.write_text(low_buddy)
        self.assertEqual(invoke(), [
            f"{reclaim}={(3584 - 2556) * 1024 * 1024}",
            f"{compact}=1",
        ])

        # 3. Low MemFree where reclaim yields sufficient order9+ -> reclaim only, no compact
        (self.home / "post-reclaim-buddy").write_text(high_buddy)
        buddy.write_text(low_buddy)
        self.assertEqual(invoke(), [f"{reclaim}={(3584 - 2556) * 1024 * 1024}"])
        (self.home / "post-reclaim-buddy").unlink()

        # 4. shmem_enabled=[never] -> no-op
        policy.write_text("always within_size advise [never] deny force\n")
        buddy.write_text(low_buddy)
        self.assertEqual(invoke(), [])

        # 5. SwapTotal > 0 -> skips memory.reclaim so guest RAM cannot be swapped
        policy.write_text("always within_size advise never deny [force]\n")
        meminfo.write_text("MemFree:         2617344 kB\nSwapTotal:       1048576 kB\n")
        buddy.write_text(high_buddy)
        self.assertEqual(invoke(), [])

    def test_ssh_hangup_after_host_stage_is_removed(self):
        self.check_ssh_loss(hangup=True)

    def test_ssh_eof_after_host_stage_is_removed(self):
        self.check_ssh_loss(hangup=False)

    def test_ssh_channel_stays_open_after_host_loss(self):
        self.check_ssh_loss(hangup=False, silent=True)

    def check_ssh_loss(self, hangup, silent=False):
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
                if silent:
                    guest.stdin.write("alive\n")
                    guest.stdin.flush()
                else:
                    guest.stdin.close()
                if hangup:
                    guest.send_signal(signal.SIGHUP)
                try:
                    status = guest.wait(timeout=40 if silent else 6)
                except subprocess.TimeoutExpired:
                    self.fail("guest did not exit after losing contact with the host")
            finally:
                (self.home / "end").touch()
                guest.wait(timeout=8)
            self.assertNotEqual(status, 0)
            self.assert_initial_state()

    def test_multi_preserves_existing_android_files_after_failure(self):
        # Run multi.sh through both real marker writes. Only the guest OS, CVDs,
        # node report and gateways are substitutes.
        for num in (1, 2):
            run = self.home / f"cvd-qa/web-crosvm-0{num}"
            (run / "bin").mkdir(parents=True)
            assembly = run / "cuttlefish/assembly"
            assembly.mkdir(parents=True)
            (assembly / "cuttlefish_config.json").write_text(
                json.dumps({"instances_uds_dir": "/sockets", "instances": {str(num): {}}}))
            proc = self.home / "proc" / str(num)
            proc.mkdir(parents=True)
            (proc / "cmdline").write_bytes(
                f"crosvm\0run\0--socket=/sockets/cvd-{num}/internal/crosvm_control.sock\0".encode())
            android = self.home / f"android-linux-{num}"
            android.mkdir()
            (android / "multi_isolation_marker").write_text("pre-existing")
        (self.commands / "sitecustomize.py").write_text("""import os
from pathlib import Path
original = Path.iterdir
def iterdir(path):
    return original(Path(os.environ["HOME"]) / "proc" if str(path) == "/proc" else path)
Path.iterdir = iterdir
""")
        self.env["PYTHONPATH"] = str(self.commands)
        cfctl = self.fixture / "cfctl.py"
        cfctl.write_text("""import json, os, pathlib, subprocess, sys
if sys.argv[-2:] == ["device", "list"]:
    print(json.dumps({"ok": True, "result": []}))
    sys.exit()
if "shell" in sys.argv:
    home = pathlib.Path(os.environ["HOME"])
    dev = sys.argv[sys.argv.index("--device") + 1]
    assert (home / dev).read_text() == "ready"
    args = sys.argv[sys.argv.index("shell") + 1:]
    if args == ["cat", "/proc/sys/kernel/random/boot_id"]:
        output = dev
    else:
        path = home / ("android-" + dev)
        args = [arg.replace("/data/local/tmp/", str(path) + "/") for arg in args]
        output = subprocess.check_output(args, text=True)
    print(json.dumps({"ok": True, "result": output}))
    sys.exit()
""" + cfctl.read_text())
        (self.fixture / "shared").mkdir()
        (self.fixture / "shared/node_report.py").write_text("""import os
from pathlib import Path
home = Path(os.environ["HOME"])
for num in (1, 2):
    files = (home / f"android-linux-{num}").iterdir()
    assert any(f.read_text() != "pre-existing" for f in files)
(home / "writes-confirmed").touch()
(home / "linux-1").unlink()
raise SystemExit(17)
""")
        gateway = self.fixture / "cf-shared"
        gateway.write_text("#!/bin/sh\nexit 0\n")
        gateway.chmod(0o755)
        self.command("curl", "exit 0")
        proc = self.run_case((FIXTURES / "multi.sh").read_text())
        self.assertTrue((self.home / "writes-confirmed").exists(), proc.stderr)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_initial_state()
        for num in (1, 2):
            files = list((self.home / f"android-linux-{num}").iterdir())
            self.assertEqual([(f.name, f.read_text()) for f in files],
                             [("multi_isolation_marker", "pre-existing")])

    def test_idp_browser_failure_distinguishes_clean_and_failed_teardown(self):
        handshake = (FIXTURES / "idp.sh").read_text()
        tail = handshake[handshake.index("printf '%s\\n' ready"):]
        popen = subprocess.Popen

        def run_local(cmd, **kwargs):
            self.assertEqual(cmd[-2:], ["idp", "--ssh"])
            return popen(["bash", self.fixture / "guest.sh", "idp", "--ssh"],
                         env=self.env, stderr=subprocess.DEVNULL, **kwargs)

        browser_error = subprocess.CalledProcessError(23, ["node", "shared_idp.cjs"])
        for cleanup_ok in (True, False):
            with self.subTest(cleanup_ok=cleanup_ok):
                (self.home / "no-op-start").unlink(missing_ok=True)
                (self.home / "linux-1").write_text("ready")
                (self.home / "cf-shared.service").touch()
                body = "cvd 1 stop\n"
                if not cleanup_ok:
                    body += 'touch "$HOME/no-op-start"\n'
                (self.fixture / "idp.sh").write_text(body + tail)
                with patch.object(runner.subprocess, "Popen", side_effect=run_local), \
                     patch.object(runner, "run_browser", side_effect=browser_error):
                    if cleanup_ok:
                        with self.assertRaises(subprocess.CalledProcessError) as ctx:
                            runner.run_guest("idp", self.fixture, self.home / "report.json")
                        self.assertEqual(ctx.exception.returncode, 23)
                        self.assert_initial_state()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "IdP guest setup or cleanup failed") as ctx:
                            runner.run_guest("idp", self.fixture, self.home / "report.json")
                        self.assertIs(ctx.exception.__context__, browser_error)
                        self.assertFalse((self.home / "linux-1").exists())


@unittest.skipUnless(os.environ.get("CF_TEST_LIMA_DISCONNECT") == "1", "requires dedicated idle cf-qa guest")
class LimaTransportTests(unittest.TestCase):
    def test_ssh_client_loss_restores_idle_guest(self):
        ssh = ["ssh", "-T", "-F", str(runner.SSH_CONFIG), "-o", "ControlPath=none",
               "-o", "ControlMaster=no", "-o", "ConnectTimeout=10", "lima-cf-qa"]
        lock = "cf-qa-acceptance.lock"
        # Run these checks while holding the same lock as the acceptance scripts.
        idle = """set -eu
if mountpoint -q "$HOME/cvd-qa"; then exit 1; fi
test -z "$(ps -eo stat=,comm= | awk '$1 !~ /^Z/ && ($2 == "run_cvd" || $2 == "crosvm") {print}')"
test -z "$(ss -Hltn 'sport = :5037')"
for unit in cf-shared.service cf-node-report.timer; do
  test "$(systemctl --user show --property=ActiveState --value "$unit")" = inactive
done"""

        def check_idle():
            subprocess.run([*ssh, "flock", "-w", "180", lock, "bash", "-c", shlex.quote(idle)],
                           check=True, timeout=200)

        check_idle()
        with tempfile.TemporaryDirectory(dir=runner.SHARE, prefix="cf-disconnect-") as directory:
            stage = Path(directory)
            runner.stage("multi", stage)
            (stage / "multi.sh").write_text(
                '[[ ${initial_vm[1]} == off && ${initial_vm[2]} == off ]]\n'
                'cvd 1 start >/dev/null\nprintf "ready\\n"\nwhile :; do sleep 1; done\n'
            )
            with subprocess.Popen([*ssh, "flock", "-n", "-o", lock, "bash",
                                   f"/mnt/parity/{stage.name}/guest.sh", "multi", "--ssh"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as client:
                try:
                    with runner.keepalive(client.stdin):
                        readable, _, _ = select.select([client.stdout], [], [], 680)
                        self.assertTrue(readable, "CVD did not become ready")
                        self.assertEqual(client.stdout.readline(), b"ready\n")
                    shutil.rmtree(stage)
                finally:
                    client.kill()
                    client.wait(timeout=10)
                    check_idle()
