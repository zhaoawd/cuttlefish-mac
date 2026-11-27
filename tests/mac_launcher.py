"""在专用设备通过启动器打开固定方向应用，验证次显示器拒绝和主显示器入口。"""
import argparse
import json
from pathlib import Path
import os
import signal
import subprocess
import sys

from mac_windows import Device, display_for, wait, wake_guest
from desktop_windows import window_helper
from phone import vm_headless
from parity import ROOT, guest, require

PACKAGE = "dev.cuttlefish.benchmark"


def choose(args, action, package=PACKAGE):
    proc = subprocess.Popen([sys.executable, "-B", ROOT / "cfctl.py", "--device", args.device,
                             "window", "launcher", "--search", package], start_new_session=True)
    try:
        def press():
            children = subprocess.run(["pgrep", "-P", str(proc.pid)], text=True, capture_output=True)
            for pid in children.stdout.split():
                cmd = subprocess.run(["ps", "-p", pid, "-o", "command="], capture_output=True, text=True)
                if "/windowctl-" in cmd.stdout and " choose " in cmd.stdout:
                    if subprocess.run([args.action_tool, pid, "Android 应用", action]).returncode == 0:
                        return True
            return False
        wait(press, "未能操作启动器按钮", timeout=45)
        return proc
    except BaseException:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)
        raise


def main(args):
    require("package:" + PACKAGE not in guest(args.device, "app", "list"), "专用测试包已存在")
    wake_guest(args.device)
    guest(args.device,"app","install",args.apk)
    window = None
    mirror_pid = None
    title = args.device + " · Android 主显示器"
    try:
        def current():
            return display_for(guest(args.device,"shell","dumpsys","activity","activities"),PACKAGE)
        window = choose(args,"choose-window")
        did = wait(lambda: current() or None,"未在次显示器启动",timeout=30)
        guest(args.device,"shell","am","start","-S","-W","--display",str(did),"-n",
              PACKAGE+"/.Player","--ez","primary_only","true")
        wait(lambda: current()!=did,"测试应用未退出次显示器")
        guest(args.device,"window","close",PACKAGE)
        require(window.wait(timeout=20)==0,"次显示器未正常关闭")
        primary = choose(args,"choose-main")
        require(primary.wait(timeout=60)==0,"主显示器启动命令失败")
        device = Device(args.device, 30)
        if not device.cvd and vm_headless(device.directory):
            state = json.loads((device.directory / ".control/windows/_primary.json").read_text())
            mirror_pid = str(state["pid"])
            require(subprocess.run([window_helper(), mirror_pid, "visible", title]).returncode == 0,
                    "主显示器回退后宿主镜像不可见")
        def primary_resumed():
            activity = guest(args.device,"shell","dumpsys","activity","activities")
            win = guest(args.device,"shell","dumpsys","window")
            focus = any("mCurrentFocus=Window" in line and PACKAGE+"/" in line for line in win.splitlines())
            if focus and "mTopFocusedDisplayId=0" in win:
                return True
            args.out.with_suffix(".activity.txt").write_text(activity)
            args.out.with_suffix(".window.txt").write_text(win)
            return False
        wait(primary_resumed,"主显示器前台窗口未切换到测试应用")
        args.out.write_text(json.dumps({"ok":True,"fixed_orientation":"landscape",
                              "secondary_display":did,"fallback_display":0,
                              "mirror_pid":mirror_pid},indent=2)+"\n")
    finally:
        if mirror_pid:
            subprocess.run([window_helper(), mirror_pid, "close", title], check=True)
        guest(args.device,"window","close",PACKAGE)
        guest(args.device,"app","uninstall",PACKAGE)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device",required=True)
    parser.add_argument("--apk",required=True,type=Path)
    parser.add_argument("--action-tool",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    main(parser.parse_args())
