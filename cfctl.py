#!/usr/bin/env python3
"""按名称控制本机 Android 直启或 Cuttlefish 实例。"""
import argparse
import base64
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from cvd_host import (
    CvdHost, NAME as CVD_NAME, configured_extra_cvd_numbers,
    cvd_device_name, parse_cvd_device, run_directory, tcp_listeners,
)
from instance_store import BUILTINS, LOCAL, OVERLAY, clone, delete_clone, devices, lock, snapshot, valid_name
from phone import ROOT, disk_directory, persistent_disk, vm_headless, vm_network, vm_running

LOCAL_ADB = ["adb", "-H", "127.0.0.1", "-P", "5037"]


class UiNotReady(RuntimeError):
    pass


class Device:
    def __init__(self, name, timeout):
        entries = devices()
        self.cvd = None
        cvd_num = parse_cvd_device(name) if name not in entries else None
        if cvd_num is not None:
            host_dir = run_directory() if cvd_num == 1 else run_directory(cvd_num)
            self.bind_cvd(CvdHost(host_dir, cvd_num))
        elif name not in entries:
            raise ValueError(f"未知实例：{name}")
        else:
            self.directory, self.port = entries[name]
        self.last_tree = None
        self.name = name
        self.serial = f"127.0.0.1:{self.port}"
        self.deadline = time.monotonic() + timeout

    def bind_cvd(self, host):
        self.cvd = host
        self.directory, self.port = host.directory, host.port
        self.serial = f"127.0.0.1:{self.port}"

    def run(self, args, *, check=True, binary=False, limit=None, env=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("操作超时")
        p = subprocess.run(args, capture_output=True, env=env, timeout=min(remaining, limit) if limit else remaining)
        if check and p.returncode:
            raise RuntimeError((p.stderr or p.stdout).decode(errors="replace").strip() or
                               f"{args[0]} exited {p.returncode}")
        return p.stdout if binary else (p.stdout or p.stderr).decode(errors="replace").strip()

    def adb(self, *args, **kwargs):
        return self.run([*LOCAL_ADB, "-s", self.serial, *args], **kwargs)

    def shell(self, *args):
        return self.adb("shell", shlex.join(args))

    def status(self):
        extra = {}
        if self.cvd:
            extra = self.cvd.processes(self)
            running = extra.pop("qemu")
            owner = extra.pop("owns_port")
        else:
            running = vm_running(self.directory)
            owner = False
        if running and not self.cvd:
            pid = (self.directory / "qemu.pid").read_text().strip()
            owner = tcp_listeners(self, self.port) == {pid}
        boot = False
        # 嵌套 Linux 首次启动时，ADB 已在线但拉起 shell 仍可能需要数秒。
        probe_timeout = 20 if self.cvd and self.name.startswith("linux-") else 2
        state = "unknown"
        try:
            state = self.adb("get-state", check=False, limit=2)
            if self.cvd and owner and state == "device":
                actual = self.adb("shell", "getprop", "ro.serialno", limit=probe_timeout)
                extra["serial_matches"] = actual == self.cvd.serial
            if ((running or extra.get("crosvm")) and owner and not extra.get("conflict")
                    and state == "device" and extra.get("serial_matches", True)):
                boot = self.adb("shell", "getprop", "sys.boot_completed", limit=probe_timeout) == "1"
        except subprocess.TimeoutExpired:
            if state == "unknown":
                state = "timeout"
        return dict(name=self.name, serial=self.serial, qemu=running, owns_port=owner,
                    adb=state, boot_completed=boot, **extra)

    def ready(self, wait=False):
        while True:
            state = self.status()
            if state["boot_completed"]:
                return state
            if not wait:
                raise RuntimeError(f"{self.name} 未就绪：{state}")
            if state["owns_port"] and state["adb"] != "device":
                try:
                    if "Connection refused" in state["adb"] or "cannot connect to daemon" in state["adb"]:
                        self.run(["adb", "start-server"], check=False, limit=5)
                    elif state["adb"] in ("offline", "timeout"):
                        self.run([*LOCAL_ADB, "disconnect", self.serial], check=False, limit=2)
                    self.run([*LOCAL_ADB, "connect", self.serial], check=False, limit=2)
                except subprocess.TimeoutExpired:
                    pass
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待设备启动超时")
            time.sleep(min(0.5, remaining))

    def launch(self, package, display=None):
        component = self.shell("cmd", "package", "resolve-activity", "--brief",
                               "-a", "android.intent.action.MAIN", "-c",
                               "android.intent.category.LAUNCHER", "-p", package).splitlines()
        if not component or not component[-1].startswith(package + "/"):
            raise RuntimeError(f"{package} 缺少启动 Activity")
        target = [] if display is None else ["--display", str(display)]
        result = self.shell("am", "start", "-W", *target, "-n", component[-1])
        if "Status: ok" not in result.splitlines():
            raise RuntimeError(result)
        return result

    def tree(self):
        output = self.adb("exec-out", "uiautomator", "dump", "/dev/tty")
        end = "</hierarchy>"
        if "<hierarchy" not in output or end not in output:
            if "could not get idle state" in output or "null root node" in output:
                raise UiNotReady(output)
            raise RuntimeError("无法获取 UI 层次：" + output[:160])
        root = ET.fromstring(output[output.index("<hierarchy"):output.index(end) + len(end)])
        self.last_tree = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        return root


def package_from_apk(device, apk):
    aapt = shutil.which("aapt2")
    if not aapt:
        sdk = Path(os.environ.get("ANDROID_HOME", Path.home() / "Library/Android/sdk"))
        tools = sorted(sdk.glob("build-tools/*/aapt2"), key=lambda p: tuple(
            int(x) for x in re.findall(r"\d+", p.parent.name)))
        aapt = str(tools[-1]) if tools else shutil.which("aapt")
        if not aapt:
            raise RuntimeError("--launch 需要 aapt2 或 aapt")
    info = device.run([aapt, "dump", "badging", str(apk)])
    match = re.search(r"^package: name='([^']+)'", info, re.M)
    if not match:
        raise RuntimeError("无法读取 APK 包名")
    return match[1]


def matching_nodes(device, key, value):
    return [node.attrib for node in device.tree().iter("node") if node.get(key) == value]


def tap_node(device, node):
    bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node["bounds"])
    if not bounds:
        raise RuntimeError("控件缺少可用坐标")
    x, y, right, bottom = map(int, bounds.groups())
    if right <= x or bottom <= y:
        raise RuntimeError("控件当前没有可点击区域")
    device.shell("input", "tap", str((x + right) // 2), str((y + bottom) // 2))


def replace_text(device, node, key, value, text):
    if node["class"] != "android.widget.EditText" or node.get("password") == "true":
        raise ValueError("set-text 需要普通 EditText")
    if key == "text":
        raise ValueError("set-text 请按 id、desc 或焦点选择控件")
    use_helper = re.fullmatch(r"[a-zA-Z0-9 ._@+-]*", text) is None
    helper = "dev.cuttlefish.cfctl.text"
    if use_helper and not device.shell("pm", "list", "instrumentation", helper):
        raise RuntimeError("Unicode 输入需要先在所选设备安装 android/text/build.sh 生成的 text.apk")
    if node.get("focused") != "true":
        tap_node(device, node)
    selected = matching_nodes(device, key, value)
    while len(selected) != 1 or selected[0]["focused"] != "true":
        if time.monotonic() + 1 >= device.deadline:
            raise TimeoutError("目标输入框未获得焦点")
        time.sleep(0.2)
        selected = matching_nodes(device, key, value)
    identity = ("class", "package", "resource-id", "content-desc", "password")
    if any(selected[0].get(k) != node.get(k) for k in identity):
        raise RuntimeError("目标输入框已改变")
    if use_helper:
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        output = device.shell("am", "instrument", "-w", "-r", "-e", "pkg", node["package"],
                              "-e", "key", key, "-e", "selector", value, "-e", "value", encoded,
                              f"{helper}/.SetText")
        if not {"INSTRUMENTATION_RESULT: cfctl=ok", "INSTRUMENTATION_CODE: -1"}.issubset(output.splitlines()):
            raise RuntimeError(f"Unicode 输入失败：{output}")
    else:
        device.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
        device.shell("input", "keyevent", "KEYCODE_DEL")
        if text:
            device.shell("input", "text", text.replace(" ", "%s"))
    selected = matching_nodes(device, key, value)
    if (len(selected) != 1 or selected[0].get("text") != text
            or any(selected[0].get(k) != node.get(k) for k in identity)):
        raise RuntimeError("输入框的实际文本与请求不符")
    return selected


def ui(device, args):
    if args.action == "tree":
        return ET.tostring(device.tree(), encoding="unicode")
    key, value = next((k, v) for k, v in (("resource-id", args.id), ("text", args.text),
                                           ("content-desc", args.desc),
                                           ("focused", "true" if getattr(args, "focused", False) else None)) if v is not None)
    while True:
        try:
            matches = matching_nodes(device, key, value)
        except UiNotReady:
            if args.action == "find":
                raise
            matches = []
        if matches:
            break
        if args.action == "find":
            raise RuntimeError("未找到控件")
        time.sleep(0.2)
    if args.action in ("find", "wait"):
        return matches
    if len(matches) != 1:
        raise RuntimeError("选择器匹配多个控件")
    if args.action == "set-text":
        return replace_text(device, matches[0], key, value, args.value)
    tap_node(device, matches[0])
    return matches


def serial_echo(directory, deadline):
    fifo = directory / "console.in"
    if not fifo.is_fifo():
        return False
    token = "CFCTL" + secrets.token_hex(6)
    until = min(deadline, time.monotonic() + 2)
    with lock(directory / "serial.lock", deadline=until), (directory / "boot.log").open("rb") as log:
        log.seek(0, os.SEEK_END)
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, f"\necho {token}\n".encode())
        finally:
            os.close(fd)
        data = b""
        while time.monotonic() < until:
            data += log.read(65536)
            if token.encode() in data.splitlines():
                return True
            time.sleep(0.05)
    return False


@contextmanager
def qmp_connection(path, deadline):
    with socket.socket(socket.AF_UNIX) as conn:
        def set_remaining_timeout():
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("QMP 操作超时")
            conn.settimeout(left)

        set_remaining_timeout()
        if len(os.fsencode(path)) >= 104:
            # Darwin 的 sockaddr_un.sun_path 只有 104 字节。
            with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
                short = Path(tmp) / "qmp"
                short.symlink_to(path.resolve())
                conn.connect(str(short))
        else:
            conn.connect(str(path))
        with conn.makefile("rb") as stream:
            def receive():
                set_remaining_timeout()
                return json.loads(stream.readline())

            greeting = receive()
            while "event" in greeting:
                greeting = receive()
            if "QMP" not in greeting:
                raise RuntimeError(f"无效 QMP 握手：{greeting}")
            def execute(command, arguments=None):
                request = {"execute": command, "id": command}
                if arguments is not None:
                    request["arguments"] = arguments
                payload = json.dumps(request).encode() + b"\n"
                set_remaining_timeout()
                conn.sendall(payload)
                while True:
                    msg = receive()
                    if msg.get("id") == command:
                        if "error" in msg:
                            raise RuntimeError(f"{command}: {msg['error']}")
                        return msg["return"]

            execute("qmp_capabilities")
            yield execute


def qmp_status(path, timeout=3, *, include_kvm=False):
    with qmp_connection(path, time.monotonic() + timeout) as execute:
        state = {cmd: execute(cmd) for cmd in ("query-status", "query-block")}
        if include_kvm:
            state["query-kvm"] = execute("query-kvm")
        try:
            state["query-migrate"] = execute("query-migrate")
        except RuntimeError as exc:
            state["query-migrate-error"] = str(exc)
    return state


def live_snapshot(device, action, name):
    if name is not None:
        valid_name(name)
    directory = device.directory
    with lock(directory / "control.lock", deadline=device.deadline):
        disks = disk_directory(directory)
        persist, fmt = persistent_disk(disks)
        if device.name in BUILTINS or fmt != "qcow2":
            raise ValueError("运行中快照需要使用 device clone --clean 创建独立的 qcow2 实例")
        if not device.status()["owns_port"]:
            raise RuntimeError("所选直启实例未持有其 ADB 端口")
        with qmp_connection(directory / ".control/qmp.sock", device.deadline) as execute:
            if action in ("live-save", "live-restore") and not execute("query-status")["running"]:
                raise RuntimeError("保存或恢复运行中快照需要 QEMU 处于 running 状态")
            blocks = {b["device"]: b["inserted"] for b in execute("query-block") if "inserted" in b}
            expected = {"os": disks / OVERLAY, "persist": persist}
            if blocks.keys() != expected.keys():
                raise RuntimeError("QMP 磁盘集合与所选直启实例不符")
            tags = {}
            for key, path in expected.items():
                block = blocks[key]
                if block["drv"] != "qcow2" or not path.samefile(block["file"]):
                    raise RuntimeError("QMP 磁盘路径或格式与所选直启实例不符")
                tags[key] = {s["name"]: s for s in block["image"].get("snapshots", [])}
            if tags["os"].keys() != tags["persist"].keys():
                raise RuntimeError("两个磁盘上的快照名称不一致，请保留磁盘并检查")
            if action == "live-list":
                return sorted(tags["os"])
            exists = name in tags["os"]
            if action == "live-save" and exists:
                raise ValueError(f"快照已存在：{name}")
            if action != "live-save" and not exists:
                raise ValueError(f"找不到快照：{name}")
            if action == "live-restore":
                os_snap, persist_snap = tags["os"][name], tags["persist"][name]
                clock = ("vm-clock-sec", "vm-clock-nsec", "date-sec", "date-nsec")
                if (not any(s["vm-state-size"] for s in (os_snap, persist_snap))
                        or any(os_snap[k] != persist_snap[k] for k in clock)):
                    raise RuntimeError("快照缺少虚拟机状态，或两个磁盘的快照时间不一致")
            commands = {"live-save": "savevm", "live-restore": "loadvm", "live-delete": "delvm"}
            message = execute("human-monitor-command", {"command-line": f"{commands[action]} {name}"})
            if message.strip():
                if action == "live-restore":
                    raise RuntimeError(f"{message.strip()}。请用 doctor 查看状态；如需退出，请执行 device stop --force")
                raise RuntimeError(message.strip())
        if action == "live-restore":
            device.run([*LOCAL_ADB, "disconnect", device.serial], check=False)
            device.ready(wait=True)
    return {"device": device.name, "snapshot": name}


def force_stop(device):
    directory = device.directory
    with lock(directory / "control.lock", deadline=device.deadline):
        pidfile = directory / "qemu.pid"
        if not vm_running(directory):
            raise RuntimeError("未找到所选实例的 QEMU 进程")
        pid = pidfile.read_text().strip()
        if tcp_listeners(device, device.port) != {pid}:
            raise RuntimeError("QEMU 进程未独占所选端口")
        disks = disk_directory(directory)
        expected = {"os": disks / OVERLAY, "persist": persistent_disk(disks)[0]}
        with qmp_connection(directory / ".control/qmp.sock", device.deadline) as execute:
            blocks = {b["device"]: Path(b["inserted"]["file"]) for b in execute("query-block") if "inserted" in b}
            if blocks.keys() != expected.keys() or any(not path.samefile(blocks[key]) for key, path in expected.items()):
                raise RuntimeError("QMP 磁盘与所选实例不符")
            execute("quit")
        while time.monotonic() < device.deadline:
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                if not pidfile.exists() and not tcp_listeners(device, device.port):
                    return {"device": device.name, "forced": True, "guest_shutdown": False}
            time.sleep(0.1)
        raise TimeoutError("等待 QEMU 退出并释放端口超时")


def diagnose(device):
    state = device.status()
    directory = device.directory
    state["free_bytes"] = shutil.disk_usage(directory).free if directory.exists() else None
    path = device.cvd.monitor if device.cvd else directory / ".control/qmp.sock"
    if state["qemu"] and not state.get("conflict") and path and path.is_socket():
        try:
            remaining = device.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("QMP 诊断超时")
            state["qmp"] = qmp_status(path, min(remaining, 3),
                                      include_kvm=bool(device.cvd and device.name.startswith("linux-")))
        except (OSError, ValueError, RuntimeError) as exc:
            state["qmp_error"] = str(exc)
    else:
        state["qmp"] = None
    if state["qemu"] and not device.cvd:
        state["network"] = vm_network(directory)
        try:
            state["serial_echo"] = serial_echo(directory, device.deadline)
        except OSError as exc:
            state["serial_error"] = str(exc)
    return state


def screenshot(device):
    data = device.adb("exec-out", "screencap", "-p", binary=True)
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("截图返回了无效 PNG")
    return data


class UiTimeout(TimeoutError):
    def __init__(self, device, action, root):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix=device.name + "-", dir=root))
        self.artifacts = {}
        self.capture_errors = {}
        capture_timeout = 60 if device.name.startswith("linux-") and os.environ.get("CF_LINUX_ACCEL") == "tcg" else 5
        for name in ("tree.xml", "screen.png"):
            try:
                capture = Device(device.name, capture_timeout)
                if name == "screen.png":
                    capture.ready()
                    data = screenshot(capture)
                elif device.last_tree is not None:
                    data = device.last_tree
                else:
                    capture.ready()
                    capture.tree()
                    data = capture.last_tree
                (folder / name).write_bytes(data)
                self.artifacts[name] = str(folder / name)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, ET.ParseError) as exc:
                self.capture_errors[name] = str(exc)
        super().__init__(f"{device.name} 的 ui {action} 超时，诊断目录为 {folder}")


def execute(args, *, artifacts=None, max_timeout=None):
    if args.timeout is None:
        args.timeout = 240 if args.group == "snapshot" or (
            args.group == "device" and args.action in ("clone", "start", "stop")) else 30
        if args.device and re.fullmatch(r"linux-[1-9][0-9]*", args.device):
            if args.group == "device" and args.action in ("start", "wait"):
                args.timeout = 2400
            elif os.environ.get("CF_LINUX_ACCEL") == "tcg":
                args.timeout = 300
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError("--timeout 必须为有限正数")
    if max_timeout is not None and args.timeout > max_timeout:
        args.timeout = max_timeout
    if args.group == "api":
        from cf_api import serve
        return serve(args.port, args.ws_port)
    if args.group == "setup":
        from setup_env import run_setup
        return run_setup(args)
    if args.group == "device" and args.action == "list":
        names = [name for name, (directory, _) in devices().items()
                 if name not in BUILTINS or directory.is_dir()]
        if CVD_NAME not in names and run_directory().is_dir():
            names.append(CVD_NAME)
        for num in configured_extra_cvd_numbers():
            extra_name = cvd_device_name(num)
            if extra_name not in names:
                names.append(extra_name)
        return [Device(name, args.timeout).status() for name in names]
    if args.device is None:
        raise ValueError("请用 --device 指定实例")
    d = Device(args.device, args.timeout)
    action = args.action
    app_windows = args.group == "device" and action == "start" and args.app_windows
    if app_windows and (d.cvd or sys.platform != "darwin"):
        raise ValueError("--app-windows 仅适用于 Mac 直启实例")
    enable_network = args.group == "device" and action == "start" and args.network
    if enable_network and d.cvd:
        raise ValueError("--network 仅适用于直启实例")
    if args.group == "device" and action == "stop" and args.force:
        if d.cvd:
            return d.cvd.lifecycle(d, action, force=True)
        return force_stop(d)
    if args.group == "device" and action == "start" and args.reconnect_snapshots:
        if not d.cvd:
            raise ValueError("该选项仅用于 Darwin CVD")
        return d.cvd.lifecycle(d, action, reconnect_snapshots=True)
    if d.cvd:
        if args.group == "snapshot" and action.startswith("live-"):
            if d.name.startswith("darwin-") and (d.cvd.run / ".cfctl-reconnect").is_dir():
                from cvd_snapshot import operate
                return operate(d, action, getattr(args, "name", None), qmp_connection)

            raise ValueError("需要独立直启实例，或使用 device start --reconnect-snapshots 启用的 Darwin CVD")
        if args.group == "snapshot" or (args.group == "device" and action in ("clone", "delete")):
            raise ValueError("此操作仅适用于直启实例的磁盘布局")
        if args.group == "device" and action in ("start", "stop"):
            return d.cvd.lifecycle(d, action)
    if args.group == "device":
        if action == "clone":
            return clone(d, args.name, args.port, args.clean)
        if action == "delete":
            return delete_clone(d)
        if action in ("start", "stop"):
            if action == "stop":
                d.ready()
            elif vm_running(d.directory):
                if app_windows and not vm_headless(d.directory):
                    raise ValueError("当前实例已使用 Cocoa 主窗口，请先正常关机再切换到独立窗口模式")
                if enable_network and not vm_network(d.directory):
                    raise ValueError("当前实例以离线网络启动，请先正常关机再使用 --network 启动")
                state = d.status()
                if state["boot_completed"]:
                    return state
                if not state["owns_port"]:
                    raise RuntimeError("QEMU 进程未持有所选端口")
            env = dict(os.environ, CF_PHONE=str(d.directory), CF_ADB_PORT=str(d.port),
                       CF_PHONE_TIMEOUT=str(max(10, int(d.deadline - time.monotonic()))))
            if app_windows:
                env["CF_PHONE_DISPLAY"] = "none"
            if enable_network:
                env["CF_PHONE_NETWORK"] = "on"
            for key in ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_ADB_SERVER_PORT",
                        "CF_API_TOKEN"):
                env.pop(key, None)
            result = d.run([sys.executable, "-B", ROOT / "phone.py", action], env=env)
            return d.ready(wait=True) if action == "start" else result
        return d.status() if action == "status" else d.ready(wait=True)
    if args.group == "snapshot":
        if action == "live-reconnect":
            raise ValueError("live-reconnect 仅用于 Darwin CVD 重连快照")
        if action.startswith("live-"):
            return live_snapshot(d, action, getattr(args, "name", None))
        return snapshot(d, action, getattr(args, "name", None))
    if args.group == "doctor":
        return diagnose(d)
    if args.group == "ui":
        try:
            d.ready()
            return ui(d, args)
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            directory = d.cvd.run if d.cvd else LOCAL
            raise UiTimeout(d, action, artifacts or directory / "artifacts") from exc
    if args.group == "window":
        from desktop_windows import window_command
        return window_command(d, args)
    d.ready()
    if args.group == "app":
        if action == "install":
            files = [p.resolve(strict=True) for p in args.apks]
            package = package_from_apk(d, files[0]) if args.launch else None
            command = "install" if len(files) == 1 else "install-multiple"
            result = d.adb(command, "-r", *map(str, files))
            if "Success" not in result.splitlines():
                raise RuntimeError(result)
            return d.launch(package) if package else result
        if action == "launch":
            return d.launch(args.package)
        if action == "uninstall":
            return d.adb("uninstall", args.package)
        return d.shell("pm", "list", "packages").splitlines()
    if args.group == "screen":
        data = screenshot(d)
        with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as tmp:
            try:
                tmp.write(data)
                tmp.close()
                os.replace(tmp.name, args.output)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        return str(args.output)
    if args.group == "input":
        if action == "text":
            return d.shell("input", "text", args.values[0].replace(" ", "%s"))
        return d.shell("input", "keyevent" if action == "key" else action, *args.values)
    if args.group == "logs":
        if args.lines < 1:
            raise ValueError("--lines 必须为正整数")
        return d.adb("logcat", "-d", "-t", str(args.lines))
    if not args.command:
        raise ValueError("shell 需要命令及其参数")
    return d.shell(*args.command)


def parser(add_help=True):
    cli = argparse.ArgumentParser(description=__doc__, add_help=add_help)
    cli.add_argument("--device", metavar="NAME")
    cli.add_argument("--timeout", type=float)
    cli.add_argument("--json", action="store_true")
    cli.set_defaults(action=None)
    groups = cli.add_subparsers(dest="group", required=True)

    def actions(name, commands):
        subs = groups.add_parser(name, add_help=add_help).add_subparsers(dest="action", required=True)
        return {cmd: subs.add_parser(cmd, add_help=add_help) for cmd in commands.split()}

    device = actions("device", "list status wait start stop clone delete")
    device["start"].add_argument("--reconnect-snapshots", action="store_true", help="为此 Darwin CVD 运行目录启用重连快照")
    device["start"].add_argument("--app-windows", action="store_true", help="启动 Mac 直启实例，仅通过独立应用窗口显示")
    device["start"].add_argument("--network", action="store_true", help="为直启实例启用 SLIRP 外网 NAT 与 DNS")
    device["stop"].add_argument("--force", action="store_true", help="跳过 Android 关机并强制停止实例")
    device["clone"].add_argument("name")
    device["clone"].add_argument("--port", type=int)
    device["clone"].add_argument("--clean", action="store_true")
    snaps = actions("snapshot", "save list restore delete live-save live-list live-restore live-delete live-reconnect")
    for cmd in ("save", "restore", "delete", "live-save", "live-restore", "live-delete"):
        snaps[cmd].add_argument("name")
    server = actions("api", "serve")["serve"]
    server.add_argument("--port", type=int, default=8765)
    server.add_argument("--ws-port", type=int)
    app = actions("app", "install list launch uninstall")
    app["install"].add_argument("apks", nargs="+", type=Path)
    app["install"].add_argument("--launch", action="store_true")
    for cmd in ("launch", "uninstall"):
        app[cmd].add_argument("package")
    actions("screen", "capture")["capture"].add_argument("output", type=Path)
    inputs = actions("input", "tap swipe key text")
    for cmd, n in (("tap", 2), ("swipe", 4), ("key", 1), ("text", 1)):
        inputs[cmd].add_argument("values", nargs=n)
    selectors = actions("ui", "tree find wait click set-text")
    selectors["set-text"].add_argument("value")
    for cmd in ("find", "wait", "click", "set-text"):
        selection = selectors[cmd].add_mutually_exclusive_group(required=True)
        for flag in ("--id", "--text", "--desc"):
            selection.add_argument(flag)
        if cmd == "set-text":
            selection.add_argument("--focused", action="store_true")
    groups.add_parser("logs", add_help=add_help).add_argument("--lines", type=int, default=100)
    groups.add_parser("shell", add_help=add_help).add_argument("command", nargs=argparse.REMAINDER)
    groups.add_parser("doctor", add_help=add_help)
    setup_cmd = groups.add_parser("setup", add_help=add_help,
                                  help="检查本机环境、安装缺失依赖、生成 Cuttlefish.app 并可选组装设备镜像")
    setup_cmd.add_argument("--check-only", action="store_true", help="仅检查环境，不安装依赖、不编译助手或组装镜像")
    setup_cmd.add_argument("--strict", action="store_true", help="存在任意缺失项时返回非零退出码")
    setup_cmd.add_argument("--install-deps", action="store_true",
                           help="macOS：自动通过 Homebrew 安装缺失依赖（adb、scrcpy、lz4，及缺失的构建依赖）")
    setup_cmd.add_argument("--build-qemu", action="store_true",
                           help="macOS：拉取固定提交并构建 Meta QEMU 9.2.3 至数据目录/qemu-install（已就绪时跳过）")
    setup_cmd.add_argument("--prebuilt-qemu", action="store_true",
                           help="macOS ARM64：从预编译镜像包安装 Meta QEMU 9.2.3（免本机编译）")
    setup_cmd.add_argument("--qemu-archive", type=Path,
                           help="macOS ARM64：从本地预编译 Meta QEMU tar.gz 安装")
    setup_cmd.add_argument("--qemu-url",
                           help="macOS ARM64：指定预编译 Meta QEMU tar.gz 下载地址")
    setup_cmd.add_argument("--qemu-sha256",
                           help="配合 --prebuilt-qemu / --qemu-archive / --qemu-url 使用：校验预编译包 SHA-256")
    setup_cmd.add_argument("--download-image", action="store_true",
                           help="自动下载并校验默认 Android 16 CI 设备镜像 ZIP（构建 14781626，已缓存时复用）")
    setup_cmd.add_argument("--image-url",
                           help="配合 --download-image 使用：优先尝试的镜像源 URL（失败自动回退默认源）")
    setup_cmd.add_argument("--migrate-data", action="store_true",
                           help="将仓库内旧版 .local-cf 运行数据安全迁移至系统用户数据目录")
    setup_cmd.add_argument("--install-app", action="store_true",
                           help="macOS：将生成的 Cuttlefish.app 同步安装至 ~/Applications（或 --app-dir）")
    setup_cmd.add_argument("--app-dir", type=Path,
                           help="配合 --install-app 使用：Cuttlefish.app 的安装目录（默认 ~/Applications）")
    setup_cmd.add_argument("--image", type=Path, help="可选：Android CI 设备 ZIP 路径")
    setup_cmd.add_argument("--name", help="配合 --image / --download-image 使用：组装并注册为命名实例")
    setup_cmd.add_argument("--port", type=int, help="配合 --name 使用：指定本机 ADB 端口")
    setup_cmd.add_argument("--dest", type=Path, help="配合 --image / --download-image 使用：组装到指定目录")
    setup_cmd.add_argument("--sha256", help="配合 --image / --download-image 使用：校验设备 ZIP 的 SHA-256")
    setup_cmd.add_argument("--aosp", type=Path, help="配合 --image / --download-image 使用：AOSP 源码目录（默认数据目录/aosp-volume/aosp）")
    setup_cmd.add_argument("--unpack-bootimg", type=Path, help="配合 --image / --download-image 使用：unpack_bootimg.py 路径")
    window = actions("window", "open list close launcher edit paste status menubar")
    window["launcher"].add_argument("--search", default="", help="筛选包名")
    window["launcher"].add_argument("--main-display", action="store_true", help="在 Android 主显示器启动")
    window["open"].add_argument("package")
    window["close"].add_argument("package")
    window["edit"].add_argument("package")
    window["paste"].add_argument("package")
    window["paste"].add_argument("--text", default=None, help="直接粘贴指定文本；省略时弹出系统输入法输入框")
    window["menubar"].add_argument("-d", "--detach", action="store_true", help="在后台常驻 macOS 菜单栏并立即返回终端")
    window["open"].add_argument("-d", "--detach", action="store_true", help="在后台托管应用窗口并立即返回终端")
    window["open"].add_argument("--size", default="720x1280")
    window["open"].add_argument("--dpi", type=int)
    window["open"].add_argument("--max-fps", type=int, help="限制新窗口的捕获帧率")
    window["open"].add_argument("--video-codec", choices=("h264", "vp8"), help="选择独立窗口的视频编码格式")
    window["open"].add_argument("--placement", choices=("left", "center", "right"), help="新窗口在主显示器的初始位置")
    window["open"].add_argument("--audio", action="store_true", help="启用独立窗口的音频转发")
    window["open"].add_argument("--no-auto-pause", action="store_true", help="禁用窗口最小化时的来宾编码自动挂起")
    window["open"].add_argument("--auto-reconnect", action="store_true", help="ADB 断连或休眠唤醒后自动重连窗口（--detach 默认开启）")
    window["open"].add_argument("--no-auto-reconnect", action="store_true", help="禁用后台窗口断线自动重连")
    window["open"].add_argument("--print-fps", action="store_true", help="输出 scrcpy 的呈现帧率")
    window["open"].add_argument("--verbose", action="store_true")
    return cli


def failure(exc):
    result = {"ok": False, "error": str(exc)}
    if isinstance(exc, UiTimeout):
        result.update(artifacts=exc.artifacts, capture_errors=exc.capture_errors)
    return result


def main():
    args = parser().parse_args()
    try:
        result = execute(args)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, ET.ParseError) as exc:
        if args.json:
            print(json.dumps(failure(exc), ensure_ascii=False))
        else:
            print(exc, file=sys.stderr)
        sys.exit(1)
    if args.json:
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
    elif isinstance(result, str):
        print(result)
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
