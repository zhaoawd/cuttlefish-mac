"""在小型归档上核对恢复报告、摘要错误和目标文件。"""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


@unittest.skipUnless(shutil.which("zstd") and hasattr(tarfile, "data_filter"), "需要 zstd 和 tar 数据过滤器")
class BackupReportTests(unittest.TestCase):
    def test_restore_records_success_and_checksum_failure(self):
        tool = Path(__file__).resolve().parents[1] / "shared" / "cold_backup.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backup"
            source.mkdir()
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w") as tar:
                member = tarfile.TarInfo("marker")
                member.size = 2
                tar.addfile(member, io.BytesIO(b"ok"))
            archive = subprocess.check_output(["zstd", "-qc"], input=raw.getvalue())
            (source / "disk.tar.zst").write_bytes(archive)
            checksum = hashlib.sha256(archive).hexdigest()
            for name, expected in (("good", checksum), ("bad", "0"*64)):
                manifest = dict(version=1, sha256=expected, links={}, run="/lab/cvd")
                (source / "manifest.json").write_text(json.dumps(manifest))
                report = root / (name + ".json")
                dest = root / name
                proc = subprocess.run([sys.executable, "-B", tool, "restore", source, dest, "--report", report],
                                      capture_output=True, text=True)
                result = json.loads(report.read_text())
                self.assertGreater(result["elapsed_seconds"], 0)
                self.assertEqual(result["ok"], name == "good")
                if name == "good":
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(result["archive_bytes"], len(archive))
                    self.assertEqual((dest / "marker").read_bytes(), b"ok")
                else:
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertFalse(dest.exists())
