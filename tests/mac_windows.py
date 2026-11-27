"""在专用 Mac 测试实例验收两个独立窗口、输入目标、调整大小和关闭。"""
import argparse
from contextlib import contextmanager, ExitStack
import errno
import os
from pathlib import Path
import pty
import re
import signal
import subprocess
import sys
import threading
import time

from parity import PACKAGE, ROOT, digest, guest, require, write_json

sys.path.insert(0, str(ROOT))
from cfctl import Device, package_from_apk

PEER = "dev.cuttlefish.cfctl.windowpeer"


@contextmanager
def window_process(device, package, logfile, fps=False, size=None, max_fps=None, video_codec=None, placement=None):
    master, slave = pty.openpty()
    def copy_output():
        with logfile.open("wb", buffering=0) as log:
            while True:
                try:
                    data = os.read(master, 8192)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        return
                    raise
                if not data:
                    return
                log.write(data)
    reader = threading.Thread(target=copy_output, daemon=True)
    try:
        proc = subprocess.Popen([sys.executable, "-B", ROOT / "cfctl.py", "--device", device,
                                 "window", "open", package, "--verbose", *(["--print-fps"] if fps else []),
                                 *(["--size", size] if size else []),
                                 *(["--video-codec", video_codec] if video_codec else []),
                                 *(["--placement", placement] if placement else []),
                                 *(["--max-fps", str(max_fps)] if max_fps is not None else [])], stdout=slave, stderr=slave,
                                start_new_session=True)
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    reader.start()
    try:
        yield proc
    finally:
        try:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
        finally:
            reader.join(timeout=5)
            os.close(master)


def wait(probe, message, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(.25)
    raise TimeoutError(message)


def wake_guest(device):
    guest(device,"input","key","KEYCODE_WAKEUP")
    guest(device,"shell","wm","dismiss-keyguard")
    if "mDreamingLockscreen=true" in guest(device,"shell","dumpsys","window"):
        guest(device,"shell","input","swipe","360","1100","360","200","320")
        wait(lambda: "mDreamingLockscreen=true" not in guest(device,"shell","dumpsys","window"),
             "专用来宾主显示器仍然锁定")


def display_for(activities, package):
    for section in re.split(r"(?m)^\s*Display #", activities)[1:]:
        if re.search(r"(?:topResumedActivity|mResumedActivity)[:=].*?\s" + re.escape(package) + "/", section):
            return int(section.split(" ", 1)[0])
    return None


def run(args):
    device = Device(args.device, 300)
    subprocess.run([args.action_tool, "--check"], check=True)
    device.ready()
    packages = (PACKAGE, PEER)
    available = set(guest(args.device, "app", "list"))
    for package, apk in zip(packages, (args.apk, args.peer)):
        require(package_from_apk(device, apk) == package and "package:" + package not in available,
                f"请检查测试包和目标实例已有应用：{package}")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = dict(ok=False, device=args.device, apks=[digest(p) for p in (args.apk, args.peer)], windows={})
    processes = {}

    def display(package):
        return display_for(device.shell("dumpsys", "activity", "activities"), package)

    def action(package, command):
        pid = report["windows"][package]["pid"]
        subprocess.run([args.action_tool, str(pid), f"{args.device} · {package}", command],
                       check=True, timeout=10)

    try:
        with ExitStack() as stack:
            for package, apk in zip(packages, (args.apk, args.peer)):
                guest(args.device, "app", "install", apk)
                stack.callback(guest, args.device, "app", "uninstall", package)
            launchable = guest(args.device, "window", "list")
            require(all(p in launchable for p in packages), "可启动应用列表缺少测试应用")
            for package in packages:
                proc = stack.enter_context(window_process(args.device, package, args.out / (package + ".log")))
                processes[package] = proc

                def active():
                    require(proc.poll() is None, f"{package} 窗口退出，见窗口日志")
                    return display(package)

                did = wait(active, f"等待 {package} 次显示器超时")
                pids = subprocess.check_output(["pgrep", "-P", str(proc.pid), "-x", "scrcpy"], text=True)
                report["windows"][package] = {"display": did, "pid": int(pids.strip())}
                output = device.shell("am", "start", "-W", "--display", str(did), "-n",
                                      package + "/" + PACKAGE + ".FrameActivity", "--ez", "trace_input", "true")
                require("Status: ok" in output, output)
            ids = [report["windows"][p]["display"] for p in packages]
            require(len(set(ids)) == 2 and min(ids) > 0, "两个应用没有独立显示器")

            def input_records():
                return [line for line in device.adb("logcat", "-d", "-v", "raw", "-s", "CfWindowInput:I").splitlines()
                        if line.split(" ", 1)[0] in packages]

            def click_and_check(package):
                before = input_records()
                action(package, "click")
                destination = f'{package} {report["windows"][package]["display"]} '
                try:
                    records = wait(lambda: input_records()[len(before):], "未收到新的点击记录", timeout=5)
                    require(len(records) == 1 and records[0].startswith(destination), f"输入目标不符：{records}")
                    report.setdefault("clicks", []).extend(records)
                except TimeoutError:
                    for service in ("activity", "input", "window"):
                        (args.out / (service + ".txt")).write_text(device.shell("dumpsys", service))
                    (args.out / "logcat.txt").write_text(device.adb("logcat", "-d", "-t", "350"))
                    raise

            refocus = guest(args.device, "window", "open", PACKAGE)
            require(refocus.get("operation") == "focus" and refocus["pid"] == report["windows"][PACKAGE]["pid"],
                    "重复打开应用未聚焦原窗口")
            report["refocused"] = refocus
            for package in packages:
                click_and_check(package)
            def check_aux(package, command):
                def records():
                    lines = device.adb("logcat", "-d", "-v", "raw", "-s", "CfWindowAux:I").splitlines()
                    return [line for line in lines if line.split(" ", 1)[0] in packages]
                before = len(records())
                action(package, command)
                expected = f'{package} {report["windows"][package]["display"]} {command}'
                received = wait(lambda: records()[before:], f"未收到 {command}", timeout=5)
                require(all(line == expected for line in received), f"输入目标不符：{received}")
                report.setdefault("aux", []).extend(received)

            for package in packages:
                guest(args.device, "window", "open", package)
                check_aux(package, "space")
                click_and_check(package)
                try:
                    check_aux(package, "scroll")
                except TimeoutError as exc:
                    report.setdefault("input_errors", []).append(f"{package}: {exc}")
                    (args.out / (package + "-input.txt")).write_text(device.shell("dumpsys", "input"))


            def resources():
                result = {}
                for package in packages:
                    pid = str(report["windows"][package]["pid"])
                    raw = subprocess.check_output(["ps", "-p", pid, "-o", "%cpu=,rss="], text=True)
                    cpu, rss = raw.split()
                    result[package] = {"cpu_percent": float(cpu), "rss_kib": int(rss)}
                return result

            def sample_phase(label):
                if args.sample_seconds <= 0:
                    return
                started = time.monotonic()
                samples = []
                while True:
                    elapsed = time.monotonic() - started
                    samples.append({"elapsed_seconds": round(elapsed, 3), "processes": resources()})
                    if elapsed >= args.sample_seconds:
                        break
                    time.sleep(min(5, args.sample_seconds - elapsed))
                report.setdefault("resource_samples", {})[label] = samples

            report["visible_processes"] = resources()
            sample_phase("visible")
            for package in packages:
                action(package, "minimize")
            time.sleep(2)
            report["minimized_processes"] = resources()
            sample_phase("minimized")
            for package in packages:
                action(package, "restore")
            def resize_and_verify(command):
                before = device.shell("wm", "size", "-d", str(ids[0]))
                action(PACKAGE, command)

                def resized():
                    size = device.shell("wm", "size", "-d", str(ids[0]))
                    return size if size != before and re.search(r"\d+x\d+", size) else None

                after = wait(resized, "Android 显示尺寸未随窗口更新")
                dimensions = re.search(r"\d+x\d+", after).group()
                if command == "landscape":
                    width, height = map(int, dimensions.split("x"))
                    require(width > height, "新尺寸未切换为横向")
                wait(lambda: re.search(r"Texture[^\n]*: " + dimensions + r"\b",
                                       (args.out / (PACKAGE + ".log")).read_text()), "窗口未呈现新尺寸的纹理")
                report[command] = [before, after]
                click_and_check(PACKAGE)

            resize_and_verify("resize")
            resize_and_verify("landscape")
            output = device.shell("am", "start", "-S", "-W", "--display", str(ids[0]), "-n",
                                  PACKAGE + "/.FrameActivity", "--ez", "trace_input", "true")
            require("Status: ok" in output and display(PACKAGE) == ids[0], output)
            click_and_check(PACKAGE)
            click_and_check(PEER)
            report["restarted_display"] = ids[0]
            action(PACKAGE, "close")
            require(processes[PACKAGE].wait(timeout=15) == 0, "窗口关闭失败")
            click_and_check(PEER)
            require(display(PEER) == ids[1], "关闭第一个窗口影响另一应用")
            report["cli_close"] = guest(args.device, "window", "close", PEER)
            require(processes[PEER].wait(timeout=15) == 0, "第二个窗口关闭失败")
        def displays_gone():
            output = device.shell("dumpsys", "display")
            active = {int(v) for v in re.findall(r"(?m)^\s*Display (\d+):", output)}
            return bool(active) and all(did not in active for did in ids)
        wait(displays_gone, "关闭窗口后 Android 仍列出次显示器")
        report["displays_released"] = ids
        require(not report.get("input_errors"), str(report.get("input_errors")))
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        write_json(args.out / "result.json", report)
    print(args.out / "result.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--peer", type=Path, required=True)
    parser.add_argument("--action-tool", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sample-seconds", type=int, default=0, help="每种窗口可见状态的采样时长，单位为秒")
    args = parser.parse_args()
    if args.sample_seconds < 0:
        parser.error("采样时长须非负")
    run(args)
