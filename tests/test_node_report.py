import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shared.node_report import inspect, last_verified, storage


class NodeReportTests(unittest.TestCase):
    def test_offline_record_keeps_only_same_nodes_last_verified_build(self):
        online = dict(node="host", run="/vol/1", device="linux-1", timestamp="first",
                      android_fingerprint="build-A")
        saved = {**online, "last_verified_build": last_verified(online, {})}
        offline = dict(node="host", run="/vol/1", device="linux-1", timestamp="second")
        self.assertEqual(last_verified(offline, saved),
                         {"timestamp": "first", "fingerprint": "build-A"})
        self.assertIsNone(last_verified({**offline, "run": "/vol/2"}, saved))
        changed = {**online, "timestamp": "third", "android_fingerprint": "build-B"}
        self.assertEqual(last_verified(changed, saved)["fingerprint"], "build-B")

    def test_disk_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(storage(Path(tmp), 0)["below_minimum"])
            self.assertTrue(storage(Path(tmp), 1 << 62)["below_minimum"])

    def test_inspect_infers_instance_device_name_from_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve()
            cfg = run / "cuttlefish/assembly/cuttlefish_config.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({"instances": {"2": {}}}))
            fake_cli = run / "fake_cfctl.py"
            fake_cli.write_text(
                "import json, os, sys\n"
                "idx = sys.argv.index('--device')\n"
                "dev = sys.argv[idx + 1]\n"
                "if sys.argv[-1] == 'status':\n"
                "    res = {'name': dev, 'run': os.environ['CF_RUN'], 'boot_completed': True, 'serial_matches': True}\n"
                "else:\n"
                "    res = 'aosp_cf_arm64_only_phone-userdebug/16/14781626'\n"
                "print(json.dumps({'ok': True, 'result': res}))\n"
            )
            with patch("cvd_host.platform.system", return_value="Linux"):
                report = inspect(run, fake_cli, 0)
            self.assertEqual(report["device"], "linux-2")
            self.assertEqual(report["status"]["name"], "linux-2")
            self.assertEqual(report["status"]["run"], str(run))
            self.assertIn("14781626", report["android_fingerprint"])
