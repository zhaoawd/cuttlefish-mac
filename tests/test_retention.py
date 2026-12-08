from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest

from shared.retention import maintain


class RetentionTests(unittest.TestCase):
    def test_preview_lock_expiry_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            directory = run / ".cf-shared"
            directory.mkdir()
            lock = directory / "gateway.lock"
            lock.touch()
            for index, (state, day) in enumerate((("failed", 1), ("succeeded", 22), ("running", 1))):
                path = directory / (str(index) * 32 + ".json")
                path.write_text(json.dumps(dict(id=path.stem, state=state, user="admin",
                                                finished=f"2026-11-{day:02d}T00:00:00Z")))
                path.with_suffix(".diagnostic").write_text("fixture")
            now = datetime(2026, 11, 25, tzinfo=timezone.utc)
            def plan(apply):
                return maintain(run, 15, 3, apply, now)
            self.assertEqual((plan(False)["jobs"], plan(False)["diagnostics"]), (1, 2))
            with lock.open("rb") as owner:
                fcntl.flock(owner, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    plan(True)
            self.assertEqual(plan(True)["jobs"], 1)
            tombstone = directory / ("0" * 32 + ".json")
            self.assertEqual(json.loads(tombstone.read_text()),
                             {"id": "0" * 32, "state": "expired"})
            self.assertEqual(plan(True)["request_ids"], [])
            self.assertTrue((directory / ("2" * 32 + ".diagnostic")).is_file())
            old_ts = (now - timedelta(days=95)).timestamp()
            os.utime(tombstone, (old_ts, old_ts))
            preview = maintain(run, 15, 3, False, now, prune_tombstone_days=90)
            self.assertEqual(preview["pruned_tombstones"], ["0" * 32])
            self.assertTrue(tombstone.exists())
            applied = maintain(run, 15, 3, True, now, prune_tombstone_days=90)
            self.assertEqual(applied["pruned_tombstones"], ["0" * 32])
            self.assertFalse(tombstone.exists())
