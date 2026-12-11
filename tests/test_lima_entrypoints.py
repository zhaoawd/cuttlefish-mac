"""Exercise the public Lima scripts in a checkout with an empty host share."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = {"cluster": "lima_cluster.sh", "idp": "lima_idp_proxy.sh", "multi": "lima_multi_instance.sh"}


class LimaEntrypointTests(unittest.TestCase):
    def test_public_scripts_stage_and_select_current_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            scripts = checkout / "tests"
            shutil.copytree(ROOT / "tests/lima", scripts / "lima")
            assets = [*ROOT.glob("*.py"), *ROOT.glob("shared/*.py")]
            for src in assets:
                dest = checkout / src.relative_to(ROOT)
                dest.parent.mkdir(exist_ok=True)
                shutil.copyfile(src, dest)
            (checkout / ".local-cf/parity/share").mkdir(parents=True)
            commands = checkout / "bin"
            commands.mkdir()
            stubs = {
                "go": '#!/bin/sh\nset -eu\ntest "$1" = build && test "$2" = -o\necho "$4" > "$3"\n',
                "node": """#!/bin/sh
if [ "$1" != -e ]; then echo '{"ok": true}' > "$4"; fi
""",
                "ssh": """#!/usr/bin/env python3
import os, select, sys
from pathlib import Path
root = Path(os.environ["CHECKOUT"])
args = sys.argv[sys.argv.index("lima-cf-qa") + 1:]
script, case = args[args.index("bash") + 1:][:2]
assert case == os.environ["CASE"]
assert Path(script).parent.parent == Path("/mnt/parity") and Path(script).name == "guest.sh"
stage = root / ".local-cf/parity/share" / Path(script).parent.name
assets = ["guest.sh", "state.sh", case + ".sh"]
if case == "idp":
    assets.append("mock_oidc_idp.py")
for name in assets:
    assert (stage / name).read_bytes() == (root / "tests/lima" / name).read_bytes()
assert (stage / "cfctl.py").read_bytes() == (root / "cfctl.py").read_bytes()
assert (stage / "cf-shared").read_text().strip() == "."
if case != "multi":
    binary = {"cluster": "cf-cluster", "idp": "cf-idp-proxy"}[case]
    assert (stage / binary).read_text().strip() == "./cmd/" + binary
(root / ("ssh-" + case)).touch()
if case == "idp":
    print("ready", flush=True)
    assert sys.stdin.read() == ""
else:
    assert not select.select([sys.stdin], [], [], 0)[0], "SSH stdin was closed before cleanup"
    print('{"ok": true}')
""",
            }
            for name, body in stubs.items():
                path = commands / name
                path.write_text(body)
                path.chmod(0o755)
            for case, entry in ENTRIES.items():
                with self.subTest(case=case):
                    shutil.copyfile(ROOT / "tests" / entry, scripts / entry)
                    report = checkout / (case + ".json")
                    proc = subprocess.run(
                        ["bash", scripts / entry, report], stdin=subprocess.DEVNULL,
                        env=dict(os.environ, CHECKOUT=tmp, CASE=case, PATH=str(commands) + ":" + os.environ["PATH"]),
                        capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertTrue((checkout / ("ssh-" + case)).is_file())
                    self.assertTrue(json.loads(report.read_text())["ok"])
