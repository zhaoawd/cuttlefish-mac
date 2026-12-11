"""记录单设备 Linux 节点、当前 Android 构建和存储余量。"""
import argparse
import datetime
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from cvd_host import cvd_device_name, detect_instance_num


def storage(path, minimum):
    stat = os.statvfs(path)
    free = stat.f_bavail * stat.f_frsize
    return {"path": str(path), "available_bytes": free, "minimum_bytes": minimum,
            "below_minimum": free < minimum}


def inspect(run, cli, minimum, device=None):
    target_device = device or cvd_device_name(detect_instance_num(run))

    def query(*args):
        proc = subprocess.run([sys.executable, "-B", str(cli), "--json", "--timeout", "12",
                               "--device", target_device, *args], timeout=20, capture_output=True,
                              text=True, env={**os.environ, "CF_RUN": str(run)})
        reply = json.loads(proc.stdout)
        if proc.returncode or not reply.get("ok"):
            raise ValueError(reply.get("error", "设备查询失败"))
        return reply["result"]

    volumes = {"data": storage(run, minimum)}
    if run.stat().st_dev != Path("/").stat().st_dev:
        volumes["root"] = storage(Path("/"), minimum)
    result = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "node": socket.gethostname(), "run": str(run), "device": target_device, "storage": volumes}
    try:
        state = query("device", "status")
        result["status"] = state
        if state.get("conflict"):
            result["error"] = "设备归属冲突"
        elif state.get("boot_completed") and state.get("serial_matches"):
            fingerprint = query("shell", "getprop", "ro.build.fingerprint").strip()
            if not fingerprint:
                raise ValueError("设备未返回构建指纹")
            result["android_fingerprint"] = fingerprint
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)
    return result


def last_verified(report, previous):
    if report.get("android_fingerprint"):
        return {"timestamp": report["timestamp"], "fingerprint": report["android_fingerprint"]}
    if all(report.get(k) == previous.get(k) for k in ("node", "run", "device")):
        return previous.get("last_verified_build")
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--device", help="可选的目标实例名（默认从运行目录配置推断）")
    parser.add_argument("--cfctl", type=Path, default=Path(__file__).resolve().parents[1] / "cfctl.py")
    parser.add_argument("--minimum-gib", type=int, required=True, help="任一卷低于此值时退出码为 2")
    parser.add_argument("--output", type=Path, help="将最新报告原子写入此节点记录文件")
    opt = parser.parse_args()
    if opt.minimum_gib < 0:
        parser.error("磁盘余量阈值须非负")
    report = inspect(opt.run.resolve(strict=True), opt.cfctl, opt.minimum_gib << 30, device=opt.device)
    previous = {}
    if opt.output and opt.output.exists():
        previous = json.loads(opt.output.read_text())
    verified = last_verified(report, previous)
    if verified:
        report["last_verified_build"] = verified
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if opt.output:
        with tempfile.NamedTemporaryFile(mode="w", dir=opt.output.parent, delete=False) as f:
            try:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
                os.replace(f.name, opt.output)
            finally:
                Path(f.name).unlink(missing_ok=True)
    sys.stdout.write(payload)
    if "error" in report:
        return 1
    return 2 if any(v["below_minimum"] for v in report["storage"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
