import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "mac" / "shared_texture_proto.m"


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("xcrun"), "需要 macOS 与 Xcode Command Line Tools")
class SharedTexturePrototypeTests(unittest.TestCase):
    def test_prototype_compiles_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "shared-texture-proto"
            subprocess.run([
                "xcrun", "clang", "-O2", "-fobjc-arc", "-Wall", "-Wextra", "-Wno-unused-parameter",
                "-framework", "Foundation", "-framework", "AppKit", "-framework", "QuartzCore",
                "-framework", "Metal", "-framework", "IOSurface", "-framework", "CoreVideo",
                "-framework", "CoreMedia", "-framework", "VideoToolbox",
                str(SOURCE), "-o", str(binary),
            ], check=True)
            self.assertTrue(binary.is_file())

    @unittest.skipUnless(os.environ.get("CF_TEST_SHARED_TEXTURE") == "1", "设置 CF_TEST_SHARED_TEXTURE=1 运行实机 Metal/IOSurface 对照")
    def test_cross_process_iosurface_color_resize_and_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "shared-texture-proto"
            subprocess.run([
                "xcrun", "clang", "-O2", "-fobjc-arc",
                "-framework", "Foundation", "-framework", "AppKit", "-framework", "QuartzCore",
                "-framework", "Metal", "-framework", "IOSurface", "-framework", "CoreVideo",
                "-framework", "CoreMedia", "-framework", "VideoToolbox",
                str(SOURCE), "-o", str(binary),
            ], check=True)
            gpu_out = subprocess.check_output([str(binary), "gpu-render-bench", "60"], text=True)
            gpu = json.loads(gpu_out)
            self.assertTrue(gpu["ok"])
            self.assertTrue(gpu["bgra_pixel_verified"])

            tex_out = subprocess.check_output([str(binary), "shared-texture-bench", "60"], text=True)
            tex = json.loads(tex_out)
            self.assertTrue(tex["ok"], tex)
            self.assertTrue(tex["cross_process"])
            self.assertTrue(tex["dynamic_resize_720x1280_to_640x448_verified"])
            self.assertTrue(tex["old_iosurface_reclaimed_on_resize"])
            self.assertTrue(tex["final_iosurface_reclaimed_on_window_close"])
            for mode in ("iosurface_zero_copy", "cpu_readback_socket_copy", "videotoolbox_h264_codec"):
                self.assertEqual(tex["modes"][mode]["color_mismatches"], 0, mode)
                self.assertEqual(tex["modes"][mode]["sync_failures"], 0, mode)
            self.assertLess(
                tex["modes"]["iosurface_zero_copy"]["transport_present_p95_ms"],
                tex["modes"]["videotoolbox_h264_codec"]["transport_present_p95_ms"],
            )
