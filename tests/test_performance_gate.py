import json
from pathlib import Path
import tempfile
import unittest

from performance_gate import evaluate


class MacWindowGateTests(unittest.TestCase):
    def test_short_or_reduced_resolution_run_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = {name: {"fps": [31] * 120} for name in ("a", "b", "c")}
            phase = [{"seconds": 0}, {"seconds": 120}]
            data = {"ok": True, "warmup_seconds": 30, "phases": {"three_scrolling": phase},
                    "scrcpy": {"three_scrolling": reports},
                    "windows": {k: {"size": "Physical size: 720x1280"} for k in reports}}
            def run(mode="mac-windows"):
                (root / "result.json").write_text(json.dumps(data))
                return evaluate(mode, root)
            self.assertTrue(run()["ok"])
            reports["a"]["fps"][48] = 10
            self.assertFalse(run()["ok"])
            reports["a"]["fps"] = [31] * 30
            with self.assertRaises(ValueError):
                run()
            reports["a"]["fps"] = [31] * 120
            captures = {pkg: {"distinct_fps": [37] * 120} for pkg in reports}
            data["capture"] = {"three_scrolling": captures}
            self.assertTrue(run("mac-visible")["ok"])
            captures["a"]["distinct_fps"][3] = 0
            self.assertFalse(run("mac-visible")["ok"])
            for seconds, size in ((20, "720x1280"), (120, "360x640")):
                phase[-1]["seconds"] = seconds
                data["windows"]["a"]["size"] = "Physical size: " + size
                with self.assertRaises(ValueError):
                    run()
