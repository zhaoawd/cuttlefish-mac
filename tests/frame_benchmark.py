"""在选定 Android 实例采集应用窗口帧时间，保留每轮原始样本。"""
import argparse
import math
from pathlib import Path
import platform
import subprocess
import sys

from parity import PACKAGE, ROOT, digest, guest, require, write_json

sys.path.insert(0, str(ROOT))
from cfctl import Device, package_from_apk


def summarize(output, mode):
    require("INSTRUMENTATION_CODE: -1" in output.splitlines(), "FrameProbe 未正常完成")
    frames = []
    fields = {}
    for line in output.splitlines():
        if line.startswith("INSTRUMENTATION_STATUS: frames="):
            for row in line.split("=", 1)[1].rstrip("|").split("|"):
                vsync, duration, dropped = map(int, row.split(","))
                require(vsync > 0 and duration >= 0 and dropped >= 0, "无效帧样本")
                frames.append((vsync, duration, dropped))
        if line.startswith("INSTRUMENTATION_RESULT: "):
            key, value = line.split(": ", 1)[1].split("=", 1)
            fields[key] = value
    require(len(frames) == int(fields["count"]), "原始帧数量与探针报告不符")
    require(mode == "static" or len(frames) >= 2, "滚动负载没有连续帧")
    elapsed = int(fields["elapsed_ns"]) / 1e9
    hz = float(fields["refresh_hz"])
    require(elapsed > 0 and math.isfinite(hz) and hz > 0, "时间或刷新率无效")
    times = [vsync for vsync, _, _ in frames]
    intervals = [b - a for a, b in zip(times, times[1:])]
    require(all(value > 0 for value in intervals), "帧时间戳没有递增")
    durations = sorted(duration for _, duration, _ in frames)

    def percentile_ms(values, p):
        if values:
            return sorted(values)[math.ceil(len(values) * p) - 1] / 1e6
        return None

    return dict(observed_frames=len(frames), elapsed_s=elapsed,
                observed_app_frames_per_s=len(frames) / elapsed,
                callback_drops=sum(row[2] for row in frames),
                window_px=[int(fields["width"]), int(fields["height"])], refresh_hz=hz,
                duration_p95_ms=percentile_ms(durations, .95),
                intended_vsync_interval_p95_ms=percentile_ms(intervals, .95),
                intended_vsync_interval_p99_ms=percentile_ms(intervals, .99),
                over_refresh_budget=sum(ns > 1e9 / hz for ns in durations))


def run(args):
    apk = args.apk.resolve(strict=True)
    out = args.out.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = dict(ok=False, device=args.device, host_os=platform.platform(),
                  host_arch=platform.machine(), mode=args.mode, warmup_s=args.warmup,
                  seconds=args.seconds, apk_sha256=digest(apk), rounds=[])
    installed = False
    try:
        report["git_commit"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        report["worktree_changes"] = subprocess.check_output(
            ["git", "status", "--short"], cwd=ROOT, text=True).splitlines()
        device = Device(args.device, 60)
        report["status"] = device.ready()
        require(package_from_apk(device, apk) == PACKAGE, "需要仓库测试 APK")
        require("package:" + PACKAGE not in guest(args.device, "app", "list"), "测试包已存在")
        report["fingerprint"] = device.shell("getprop", "ro.build.fingerprint")
        report["display_size"] = device.shell("wm", "size")
        report["surfaceflinger_gles"] = [line.strip() for line in
            device.shell("dumpsys", "SurfaceFlinger").splitlines() if "GLES:" in line]
        if device.cvd:
            report["cvd_config_sha256"] = digest(device.cvd.config)
        else:
            pid = (device.directory / "qemu.pid").read_text().strip()
            report["qemu_command"] = device.run(["ps", "-ww", "-o", "command=", "-p", pid])
        if platform.system() == "Darwin":
            report["host_model"] = device.run(["sysctl", "-n", "hw.model"])
        guest(args.device, "app", "install", apk)
        installed = True
        guest(args.device, "input", "key", "KEYCODE_WAKEUP")
        guest(args.device, "shell", "wm", "dismiss-keyguard")
        for index in range(1, args.rounds + 1):
            # 普通 CLI shell 的超时短于整轮预热和采样。
            target = Device(args.device, args.seconds + args.warmup + 60)
            target.ready()
            raw = target.shell("am", "instrument", "-w", "-r", "-e", "seconds", str(args.seconds),
                               "-e", "warmup", str(args.warmup), "-e", "mode", args.mode,
                               PACKAGE + "/.FrameProbe")
            (out / f"round-{index}.txt").write_text(raw + "\n")
            report["rounds"].append(summarize(raw, args.mode))
            write_json(out / "result.json", report)
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        try:
            if installed:
                guest(args.device, "app", "uninstall", PACKAGE)
        except Exception as exc:
            report.update(ok=False, cleanup_error=str(exc))
            raise
        finally:
            write_json(out / "result.json", report)
    print(out / "result.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("scroll", "static"), default="scroll")
    parser.add_argument("--warmup", type=int, default=30)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if not (0 <= args.warmup <= 300 and 1 <= args.seconds <= 300 and args.rounds > 0):
        parser.error("预热须为 0–300 秒，采样须为 1–300 秒，轮数须大于 0")
    run(args)
