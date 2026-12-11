"""Offline checks for cf-qa staging and guest lifecycle cleanup."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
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

    def test_restore_on_success_and_failure(self):
        for status in (0, 17):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp)
                for name in ["guest.sh", "state.sh"]:
                    shutil.copyfile(FIXTURES / name, dest / name)
                # These substitutes persist device and service state independently of the shell.
                (dest / "cfctl.py").write_text("""import json, os, pathlib, sys
name = sys.argv[sys.argv.index("--device") + 1]
state = pathlib.Path(os.environ["HOME"]) / name
action = sys.argv[-1]
if action == "status":
    print(json.dumps({"result": {"conflict": False, "host_running": state.exists()}}))
elif action == "start":
    state.touch()
elif action == "stop":
    state.unlink()
""")
                commands = {
                    "mountpoint": "exit 0",
                    "ss": "exit 0",
                    "sed": "echo force",
                    "systemctl": """shift
case $1 in
show) if test -e "$HOME/${!#}"; then echo active; else echo inactive; fi ;;
stop) shift; for unit; do rm "$HOME/$unit" || exit 1; done ;;
start) shift; for unit; do touch "$HOME/$unit" || exit 1; done ;;
*) exit 2 ;;
esac""",
                }
                for name, script in commands.items():
                    path = dest / name
                    path.write_text("#!/bin/bash\n" + script)
                    path.chmod(0o755)
                (dest / "linux-1").touch()
                (dest / "cf-shared.service").touch()
                (dest / "multi.sh").write_text(
                    '[[ ! -e "$HOME/cf-shared.service" ]]\ncvd 1 stop\ncvd 2 start\n' + f"exit {status}\n"
                )
                proc = subprocess.run(["bash", dest / "guest.sh", "multi"],
                                      env=dict(os.environ, HOME=tmp, PATH=tmp + ":" + os.environ["PATH"]),
                                      capture_output=True, text=True)
                self.assertEqual(proc.returncode, status, proc.stderr)
                self.assertTrue((dest / "linux-1").exists(), proc.stderr)
                self.assertFalse((dest / "linux-2").exists())
                self.assertTrue((dest / "cf-shared.service").exists())
                self.assertFalse((dest / "cf-node-report.timer").exists())
