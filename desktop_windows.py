"""Mac 个人版的可启动应用和宿主窗口管理。"""
import base64
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from instance_store import LOCAL, lock
from phone import vm_headless

PACKAGE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*"
PLACEMENTS = {"left": 0, "center": 0.5, "right": 1}


def start_client(device, cmd, env, directory, placement, headless, video_size):
    with ExitStack() as files:
        descriptors = ()
        if headless:
            for slot in ([placement] if placement else PLACEMENTS):
                lease = files.enter_context((directory / ("placement-" + slot + ".lock")).open("a"))
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                # 锁随 scrcpy 的文件描述符释放，多个 cfctl 可同时打开窗口。
                descriptors = (lease.fileno(),)
                placement = slot
                break
        if placement:
            x, y, width, height = map(int, device.run([window_helper(), "desktop"]).split())
            video_width, video_height = video_size
            expected_width = min(video_width, height * video_width // video_height, width)
            offset = round((width - expected_width) * PLACEMENTS[placement])
            cmd.extend([f"--window-x={x + offset}", f"--window-y={y + 8}"])
        return subprocess.Popen(cmd, env=env, stdout=sys.stderr, pass_fds=descriptors)


def window_helper():
    source = Path(__file__).resolve().parent / "mac/windowctl.m"
    name = "windowctl-" + hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    binary = LOCAL / "tools" / name
    if not binary.is_file():
        binary.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=binary.parent) as tmp:
            compiled = Path(tmp) / name
            subprocess.run(["xcrun", "clang", "-fobjc-arc", "-framework", "AppKit", "-framework",
                            "ApplicationServices", source, "-o", compiled], check=True, timeout=30)
            os.replace(compiled, binary)
    return binary


def edit_window(device, package):
    # 只允许一个前台次显示器匹配此包。窗口改变后由来宾再次验证输入控件。
    activities = device.shell("dumpsys", "activity", "activities")
    displays = [int(section.split(" ", 1)[0]) for section in re.split(r"(?m)^\s*Display #", activities)[1:]
                if re.search(r"(?:topResumedActivity|mResumedActivity)[:=].*?\s" + re.escape(package) + "/", section)]
    if len(displays) != 1 or displays[0] <= 0:
        raise RuntimeError("无法唯一定位应用的前台次显示器")

    def invoke(target, operation, **params):
        args = {"pkg": package, "display": str(displays[0]), "operation": operation, **params}
        extras = [part for key, value in args.items() for part in ("-e", key, value)]
        output = target.shell("am", "instrument", "-w", "-r", *extras, "dev.cuttlefish.cfctl.text/.SetText")
        fields = dict(re.findall(r"(?m)^INSTRUMENTATION_RESULT: (\w+)=(.*)$", output))
        if fields.get("cfctl") != "ok" or "INSTRUMENTATION_CODE: -1" not in output.splitlines():
            raise RuntimeError("请安装新版 text.apk 并聚焦该窗口的普通输入框。 " + fields.get("cfctl", ""))
        return fields

    current = invoke(device, "read")
    edited = subprocess.run([window_helper(), "edit"], input=base64.b64decode(current["original"]),
                            capture_output=True, check=True).stdout
    if not edited:
        return {"submitted": False}
    value = base64.b64encode(json.loads(edited)["text"].encode()).decode()
    from cfctl import Device
    target = Device(device.name, 45)
    target.ready()
    invoke(target, "write", original=current["original"], field=current["field"], value=value)
    confirmed = invoke(target, "read")
    if confirmed["field"] != current["field"]:
        raise RuntimeError("提交后目标窗口或输入框标识已改变")
    if confirmed["original"] != value:
        raise RuntimeError("提交后读回的输入内容与提交值不同")
    return {"submitted": True, "display": displays[0]}


def scrcpy_client():
    bundled = LOCAL / "tools/scrcpy-macos-aarch64-v5.0.1/scrcpy"
    binary = str(bundled) if bundled.is_file() else shutil.which("scrcpy")
    if not binary:
        raise RuntimeError("缺少支持 --flex-display 的 scrcpy，安装方法见 README")
    return binary, {**os.environ, "ADB_SERVER_SOCKET": "tcp:127.0.0.1:5037",
                    "ADB": shutil.which("adb") or "adb"}


def show_primary(device):
    directory = device.directory / ".control/windows"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = directory / "_primary.json"
    title = device.name + " · Android 主显示器"
    helper = window_helper()
    with lock(state.with_suffix(".lock"), deadline=device.deadline):
        if state.is_file():
            record = json.loads(state.read_text())
            pid = str(record["pid"])
            signature = device.run(["ps", "-ww", "-p", pid, "-o", "lstart=,command="], check=False)
            if signature and signature == record["signature"] and "--window-title " + title in signature:
                device.run([helper, pid, "focus", title])
                return
        binary, env = scrcpy_client()
        with state.with_suffix(".log").open("w") as log:
            process = subprocess.Popen([binary, "--serial", device.serial, "--display-id=0", "--no-audio",
                                        "--force-adb-forward", "--video-codec=vp8", "--window-title", title],
                                       env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       start_new_session=True)
        try:
            pid = str(process.pid)
            while process.poll() is None and time.monotonic() < device.deadline:
                if subprocess.run([helper, pid, "visible", title]).returncode == 0:
                    signature = device.run(["ps", "-ww", "-p", pid, "-o", "lstart=,command="])
                    with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as temp:
                        json.dump({"pid": process.pid, "signature": signature}, temp)
                    os.replace(temp.name, state)
                    return
                time.sleep(.15)
            raise RuntimeError(f"主显示器窗口未出现，见 {state.with_suffix('.log')}")
        except BaseException:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            raise


def window_command(d, args):
    if sys.platform != "darwin":
        raise ValueError("独立窗口需要 macOS 图形会话")
    if args.action in ("list", "launcher"):
        d.ready()
        output = d.shell("cmd", "package", "query-activities", "--components", "-a",
                         "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER")
        packages = sorted({m[1] for line in output.splitlines()
                       if (m := re.fullmatch(f"({PACKAGE})/[^\\s]+", line.strip()))})
        if args.action == "list":
            return packages
        if not packages:
            raise ValueError("设备没有可启动应用")
        mode = "main" if args.main_display else "window"
        selected = subprocess.run([window_helper(), "choose", args.search, mode, *packages],
                                  capture_output=True, text=True, check=True).stdout.strip()
        if not selected:
            return {"opened": False}
        mode, _, selection = selected.partition(" ")
        if selection not in packages or mode not in ("main", "window"):
            raise ValueError("无效的应用选择")
        if mode == "main":
            from cfctl import Device
            device = Device(d.name, 45)
            device.ready()
            result = device.launch(selection, display=0)
            if not device.cvd and vm_headless(device.directory):
                show_primary(device)
            return result
        return subprocess.run([sys.executable, "-B", Path(__file__).with_name("cfctl.py"),
                               "--device", d.name, "window", "open", selection], check=True).returncode
    if not re.fullmatch(PACKAGE, args.package):
        raise ValueError("需要 Android 包名")
    directory = d.directory / ".control/windows"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = directory / (args.package + ".json")
    guard = state.with_suffix(".lock")
    title = f"{d.name} · {args.package}"
    if args.action == "edit":
        with lock(guard, deadline=d.deadline):
            if not state.is_file():
                raise ValueError("请先打开指定包的应用窗口")
            record = json.loads(state.read_text())
            pid = str(record["pid"])
            signature = d.run(["ps", "-ww", "-p", pid, "-o", "lstart=,command="], check=False)
            if not signature or signature != record["signature"] or f"--window-title {title}" not in signature:
                raise ValueError("应用窗口已结束")
            d.run([window_helper(), pid, "focus", title])
        return edit_window(d, args.package)
    with lock(guard, deadline=d.deadline):
        if state.is_file():
            record = json.loads(state.read_text())
            pid = str(record["pid"])
            signature = d.run(["ps", "-ww", "-p", pid, "-o", "lstart=,command="], check=False)
            if signature and signature == record["signature"] and f"--window-title {title}" in signature:
                # AppKit 以 PID 定位对应的 scrcpy 应用；每个进程管理一个独立窗口。
                operation = "close" if args.action == "close" else "focus"
                d.run([window_helper(), pid, operation, title])
                return {"device": d.name, "package": args.package, "operation": operation, "pid": int(pid)}
            state.unlink()
        if args.action == "close":
            return {"device": d.name, "package": args.package, "closed": True}
        d.ready()
        if not d.shell("pm", "path", args.package).startswith("package:"):
            raise ValueError(f"未安装 {args.package}")
        scrcpy, env = scrcpy_client()
        size = re.fullmatch(r"(\d{1,4})x(\d{1,4})", args.size)
        if not size or not all(64 <= int(n) <= 8192 for n in size.groups()):
            raise ValueError("--size 需要 64 至 8192 之间的宽和高，例如 720x1280")
        if args.dpi is not None and not 72 <= args.dpi <= 1000:
            raise ValueError("--dpi 需要 72 至 1000 之间的整数")
        display = args.size + (f"/{args.dpi}" if args.dpi else "")
        cmd = [scrcpy, "--serial", d.serial, "--new-display=" + display, "--flex-display",
               "--no-audio", "--start-app=" + args.package, "--window-title", title]
        codec = getattr(args, "video_codec", None)
        headless = not d.cvd and vm_headless(d.directory)
        if headless:
            cmd.append("--force-adb-forward")
            codec = codec or "vp8"
        if codec:
            cmd.append("--video-codec=" + codec)
        if getattr(args, "max_fps", None) is not None:
            if args.max_fps <= 0:
                raise ValueError("--max-fps 需要正整数")
            cmd.append(f"--max-fps={args.max_fps}")
        if getattr(args, "print_fps", False):
            cmd.append("--print-fps")
        if args.verbose:
            cmd.append("--verbosity=verbose")
        process = start_client(d, cmd, env, directory, getattr(args, "placement", None),
                               headless, tuple(map(int, size.groups())))
        try:
            signature = d.run(["ps", "-ww", "-p", str(process.pid), "-o", "lstart=,command="], check=False)
            if not signature or process.poll() is not None:
                raise RuntimeError("scrcpy 启动失败")
            with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as temp:
                json.dump({"pid": process.pid, "signature": signature}, temp)
            os.replace(temp.name, state)
        except BaseException:
            if process.poll() is None:
                process.terminate()
            process.wait()
            raise
    try:
        result = process.wait()
        if result:
            raise RuntimeError(f"scrcpy 退出码 {result}")
    finally:
        with lock(guard, deadline=time.monotonic() + 5):
            if state.exists() and json.loads(state.read_text())["pid"] == process.pid:
                state.unlink()
    return {"device": d.name, "package": args.package, "closed": True}
