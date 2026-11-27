"""测量宿主调用 ADB 点击到收到指定 Mac 窗口变色通知的延迟。"""
import argparse
from contextlib import ExitStack
import math
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from mac_windows import display_for, wait, window_process
from parity import PACKAGE, ROOT, digest, guest, require, write_json

sys.path.insert(0, str(ROOT))
from cfctl import Device, LOCAL_ADB, package_from_apk


def measure(device, observer, trials, report, pid, title, display):
    events = queue.Queue()
    with subprocess.Popen([observer, pid, title], stdout=subprocess.PIPE, text=True) as capture:
        def collect():
            for line in capture.stdout:
                events.put((line.strip(), time.monotonic_ns()))
            events.put(("eof", time.monotonic_ns()))

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            require(events.get(timeout=15)[0] == "black", "测试窗口初始颜色不符或采集器退出")
            for i in range(trials):
                expected = "blue" if i % 2 == 0 else "black"
                begin = time.monotonic_ns()
                subprocess.run([*LOCAL_ADB, "-s", device.serial, "shell", "input", "-d", str(display), "tap", "200", "300"],
                               check=True, timeout=5)
                try:
                    color, received = events.get(timeout=5)
                except queue.Empty:
                    report["timeouts"] += 1
                    raise RuntimeError(f"第 {i + 1} 次输入后未观测到目标颜色")
                require(color == expected and received >= begin, "输入与窗口颜色序列不符")
                report["samples_ms"].append((received - begin) / 1e6)
                time.sleep(0.1)
        finally:
            capture.terminate()
            reader.join(timeout=2)


def run(args):
    device = Device(args.device, 60)
    require(sys.platform == "darwin" and device.cvd is None, "需要 Darwin Cocoa 直启实例")
    subprocess.run([args.observer, "--check"], check=True)
    device.ready()
    require(package_from_apk(device, args.apk) == PACKAGE, "需要仓库测试 APK")
    require("package:" + PACKAGE not in guest(args.device, "app", "list"), "测试包已存在")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = dict(ok=False, device=args.device, trials=args.trials, timeouts=0, samples_ms=[],
                  path=args.path, apk_sha256=digest(args.apk), fingerprint=device.shell("getprop", "ro.build.fingerprint"),
                  metric="host_adb_invocation_to_window_color_notification_ms")
    installed = False
    try:
        guest(args.device, "app", "install", args.apk)
        installed = True
        guest(args.device, "input", "key", "KEYCODE_WAKEUP")
        guest(args.device, "shell", "wm", "dismiss-keyguard")
        with ExitStack() as stack:
            if args.path == "window":
                log = args.out / "scrcpy.log"
                proc = stack.enter_context(window_process(args.device, PACKAGE, log))
                display = wait(lambda: display_for(device.shell("dumpsys", "activity", "activities"), PACKAGE),
                               "没有找到应用虚拟显示器")
                pid = subprocess.check_output(["pgrep", "-P", str(proc.pid), "-x", "scrcpy"], text=True).strip()
                title = f"{args.device} · {PACKAGE}"
                wait(lambda: log.exists() and "Texture" in log.read_text(), "未收到解码纹理")
            else:
                display = 0
                pid = (device.directory / "qemu.pid").read_text().strip()
                title = f"QEMU Cuttlefish Android 16 (ADB {device.port})"
            activity = device.shell("am", "start", "-W", "--display", str(display), "-n", PACKAGE + "/.FrameActivity")
            require("Status: ok" in activity, activity)
            if display == 0:
                require(PACKAGE in guest(args.device, "ui", "tree"), "测试界面未进入可交互状态")
            report["display"] = display
            report["android_size"] = device.shell("wm", "size", "-d", str(display))
            measure(device, args.observer, args.trials, report, pid, title, display)
        ordered = sorted(report["samples_ms"])
        for p in (50, 95):
            report[f"p{p}_ms"] = ordered[math.ceil(len(ordered) * p / 100) - 1]
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc) or type(exc).__name__
        if installed:
            try:
                guest(args.device, "screen", "capture", args.out / "failure.png")
                report["focus_on_failure"] = [line.strip() for line in
                    guest(args.device, "shell", "dumpsys", "window").splitlines() if "mCurrentFocus=" in line]
            except Exception as capture_error:
                report["capture_error"] = str(capture_error)
        raise
    finally:
        try:
            if installed:
                guest(args.device, "app", "uninstall", PACKAGE)
        except Exception as exc:
            report.update(ok=False, cleanup_error=str(exc))
            raise
        finally:
            write_json(args.out / "result.json", report)
    print(args.out / "result.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--observer", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--path", choices=("cocoa", "window"), default="cocoa")
    parser.add_argument("--trials", type=int, default=100)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("采样次数须大于 0")
    run(args)
