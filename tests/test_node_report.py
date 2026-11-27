import tempfile
import unittest
from pathlib import Path

from shared.node_report import last_verified, storage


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
