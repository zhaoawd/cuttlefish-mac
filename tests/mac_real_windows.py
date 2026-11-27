"""在专用无主窗口实例验证真实应用的次显示器和主显示器窗口。"""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import subprocess

from mac_launcher import choose
from mac_windows import Device, display_for, wait, wake_guest, window_process
from parity import digest, guest, require, write_json
from real_app import APP, APK_SHA256
from phone import vm_headless
from desktop_windows import window_helper


def run(args):
    device = Device(args.device, 180)
    device.ready()
    require(args.device == "perf-baseline" and vm_headless(device.directory), "需要独立窗口测试实例")
    require(digest(args.apk) == APK_SHA256, "APK 摘要不符")
    require("package:" + APP not in guest(args.device, "app", "list"), "实例已有测试应用")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {"device": args.device, "apk_sha256": APK_SHA256, "secondary": {}, "primary": {}}
    mirror = device.directory / ".control/windows/_primary.json"
    helper = window_helper()
    title = args.device + " · Android 主显示器"
    mirror_pid = None

    def display(package):
        return display_for(device.shell("dumpsys", "activity", "activities"), package)

    wake_guest(args.device)
    with ExitStack() as cleanup:
        guest(args.device, "app", "install", args.apk)
        cleanup.callback(guest, args.device, "app", "uninstall", APP)
        try:
            packages = ("com.android.settings", APP)
            with ExitStack() as windows:
                for package in packages:
                    log = args.out / (package + ".log")
                    proc = windows.enter_context(window_process(args.device, package, log))
                    windows.callback(guest, args.device, "window", "close", package)
                    if package == APP:
                        def first_screen():
                            activity = device.shell("dumpsys", "activity", "activities")
                            did = display_for(activity, "com.android.permissioncontroller")
                            if did and f"(id={did})" in log.read_text(errors="replace") and "GrantPermissionsActivity" in activity:
                                device.shell("pm", "set-permission-flags", APP,
                                             "android.permission.POST_NOTIFICATIONS", "user-set", "user-fixed")
                                device.shell("input", "-d", str(did), "keyevent", "KEYCODE_BACK")
                                report["permission_prompt_display"] = did
                                return True
                            return False
                        wait(first_screen, "未定位首次启动页面")
                    did = wait(lambda: display(package), f"{package} 未在次显示器恢复")
                    wait(lambda: "Texture:" in log.read_text(errors="replace"), "Mac 未收到视频纹理")
                    pid = int(subprocess.check_output(["pgrep", "-P", str(proc.pid), "-x", "scrcpy"]))
                    dims = device.shell("wm", "size", "-d", str(did))
                    subprocess.run([args.action_tool, str(pid), args.device + " · " + package,
                                    "landscape"], check=True, timeout=10)
                    def resized():
                        size = device.shell("wm", "size", "-d", str(did))
                        if size != dims and (match := re.search(r"(\d+)x(\d+)", size)):
                            if int(match[1]) > int(match[2]) and match[0] in log.read_text(errors="replace"):
                                return match[0]
                    landscape = wait(resized, f"{package} 横向尺寸未同步")
                    wait(lambda: display(package) == did, "调整大小后应用未在原次显示器恢复")
                    report["secondary"][package] = {"id": did, "initial": dims, "landscape": landscape}
                snapshot = device.shell("dumpsys", "activity", "activities")
                (args.out / "activities.txt").write_text(snapshot)
                sections = re.split(r"(?m)^\s*Display #", snapshot)[1:]
                ids = [report["secondary"][p]["id"] for p in packages]
                require(len(set(ids)) == len(packages), "两个应用共用次显示器")
                for package, did in zip(packages, ids):
                    section = next(s for s in sections if s.startswith(str(did) + " "))
                    require(re.search(r"Hist\s+#\d+: ActivityRecord\{[^\n]* " + re.escape(package) + "/", section),
                            f"{package} 的任务离开次显示器 {did}")
            for package in packages:
                launcher = choose(args, "choose-main", package)
                require(launcher.wait(timeout=60) == 0, "启动器主显示器入口失败")
                record = json.loads(mirror.read_text())
                pid = str(record["pid"])
                require(mirror_pid in (None, pid), "主显示器镜像重复创建")
                mirror_pid = pid
                require(subprocess.run([helper, pid, "visible", title]).returncode == 0, "宿主镜像不可见")
                wait(lambda: display(package) == 0, f"{package} 未在主显示器恢复")
                report["primary"][package] = {"id": 0, "visible_pid": int(pid)}
        finally:
            if mirror_pid:
                subprocess.run([helper, mirror_pid, "close", title], check=True)
                wait(lambda: subprocess.run(["ps", "-p", mirror_pid], capture_output=True).returncode != 0,
                     "主显示器镜像进程仍存在")
    report["ok"] = True
    write_json(args.out / "result.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--action-tool", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    run(parser.parse_args())
