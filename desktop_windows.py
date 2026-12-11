"""Mac 个人版的可启动应用和宿主窗口管理。"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from instance_store import BUILTINS, LOCAL, devices, lock
from phone import vm_headless, vm_running

PACKAGE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*"
PLACEMENTS = {"left": 0, "center": 0.5, "right": 1}
MINIMIZE_DEBOUNCE_SECONDS = 1.0
MINIMIZE_POLL_SECONDS = 0.4
MAX_RECONNECT_ATTEMPTS = 5
STABLE_SESSION_SECONDS = 15.0
MENUBAR_APP_NAME = "Cuttlefish"
MENUBAR_BUNDLE_ID = "dev.cuttlefish.menubar"
HOMEBREW_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")


def find_binary(name):
    found = shutil.which(name)
    if found:
        return found
    if sys.platform == "darwin":
        for directory in HOMEBREW_BIN_DIRS:
            candidate = Path(directory) / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def discover_scid(scrcpy_pid, runner=None):
    """从 macOS scrcpy 子进程 (adb shell ... scid=<hex>) 读取该窗口专属的 scid。"""
    cmd = ["ps", "-ww", "-eo", "ppid=,command="]
    if runner is not None:
        output = runner(cmd, check=False)
    else:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        output = proc.stdout
    target = str(scrcpy_pid)
    for line in output.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or parts[0] != target:
            continue
        match = re.search(r"\bscid=([0-9a-fA-F]+)\b", parts[1])
        if match:
            return match.group(1).lower()
    return None


def write_state(path, record):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as temp:
        try:
            json.dump(record, temp)
            temp.flush()
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def live_record(device, state, title):
    if not state.is_file():
        return None
    try:
        record = json.loads(state.read_text())
    except (OSError, ValueError):
        state.unlink(missing_ok=True)
        return None
    pid = str(record.get("pid", ""))
    signature = device.run(["ps", "-ww", "-p", pid, "-o", "lstart=,command="], check=False) if pid.isdecimal() else ""
    if signature and signature == record.get("signature") and f"--window-title {title}" in signature:
        return record
    state.unlink(missing_ok=True)
    return None


def live_windows(device, directory):
    """扫描并清理已结束的窗口状态文件，返回存活窗口的 {package: record}。"""
    active = {}
    if not directory.is_dir():
        return active
    for state in sorted(directory.glob("*.json")):
        if state.name.startswith("_"):
            continue
        package = state.stem
        if not re.fullmatch(PACKAGE, package):
            continue
        record = live_record(device, state, f"{device.name} · {package}")
        if record is not None:
            active[package] = record
    return active


def choose_placement(placement, headless, occupied=()):
    if placement:
        return placement
    if not headless:
        return None
    for slot in PLACEMENTS:
        if slot not in occupied:
            return slot
    return None


def start_client(device, cmd, env, directory, placement, headless, video_size, *, occupied=None):
    """按存活窗口占用情况计算初始坐标并启动 scrcpy（不传递任何锁 FD，避免被 adb 继承泄漏）。"""
    if occupied is None:
        occupied = {rec.get("placement") for rec in live_windows(device, directory).values() if rec.get("placement")}
    slot = choose_placement(placement, headless, occupied)
    launch_cmd = list(cmd)
    if slot:
        x, y, width, height = map(int, device.run([window_helper(), "desktop"]).split())
        video_width, video_height = video_size
        expected_width = min(video_width, height * video_width // video_height, width)
        offset = round((width - expected_width) * PLACEMENTS[slot])
        launch_cmd.extend([f"--window-x={x + offset}", f"--window-y={y + 8}"])
    return subprocess.Popen(launch_cmd, env=env, stdout=sys.stderr), slot


def _helper_digest(*paths):
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def window_helper():
    root = Path(__file__).resolve().parent
    source = root / "mac/windowctl.m"
    header = root / "mac/pasteboard.h"
    name = "windowctl-" + _helper_digest(source, header)
    binary = LOCAL / "tools" / name
    if not binary.is_file():
        binary.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=binary.parent) as tmp:
            compiled = Path(tmp) / name
            subprocess.run(["xcrun", "clang", "-fobjc-arc", "-framework", "AppKit", "-framework",
                            "ApplicationServices", source, "-o", compiled], check=True, timeout=30)
            os.replace(compiled, binary)
    return binary


def _stable_app_path():
    parts = []
    seen = set()
    tool_dirs = []
    for name in ("scrcpy", "adb"):
        binary = find_binary(name)
        if binary:
            tool_dirs.append(str(Path(binary).absolute().parent))
    sources = [str(Path(sys.executable).resolve().parent), str(Path(sys.executable).parent),
               *tool_dirs, *HOMEBREW_BIN_DIRS, "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    for item in sources:
        if item and item not in seen:
            seen.add(item)
            parts.append(item)
    return os.pathsep.join(parts)


def _default_menubar_device(existing_app=None):
    if existing_app is not None:
        cfg_file = Path(existing_app) / "Contents/Resources/config.json"
        if cfg_file.is_file():
            try:
                existing = json.loads(cfg_file.read_text(encoding="utf-8"))
                saved = existing.get("device")
                if isinstance(saved, str) and saved:
                    return saved
            except (OSError, ValueError):
                pass
    known = {name: entry for name, entry in devices().items()
             if name not in BUILTINS or entry[0].is_dir()}
    if "recovered" in known:
        return "recovered"
    return next(iter(known), "my-phone")


def _menubar_config(device_name=None, existing_app=None):
    resolved_device = device_name or _default_menubar_device(existing_app)
    extra_env = {}
    for key in ("CF_DATA_HOME", "QEMU_BINARY_DIR", "CF_INSTANCE_HOME"):
        val = os.environ.get(key)
        if val:
            extra_env[key] = val
    config = {
        "python": sys.executable,
        "cfctl": str(Path(__file__).resolve().with_name("cfctl.py")),
        "device": resolved_device,
        "path": _stable_app_path(),
    }
    if extra_env:
        config["env"] = extra_env
    return config


def _codesign_bundle(bundle):
    signer = shutil.which("codesign")
    if not signer:
        return
    subprocess.run([signer, "--force", "--sign", "-", "--identifier", MENUBAR_BUNDLE_ID, str(bundle)],
                   check=True, capture_output=True, text=True, timeout=30)


def _swap_bundle(staged, target, tmp_dir):
    backup = Path(tmp_dir) / "previous.app"
    had_existing = target.exists() or target.is_symlink()
    if had_existing:
        os.replace(target, backup)
    try:
        os.replace(staged, target)
    except BaseException:
        if had_existing and backup.exists() and not target.exists():
            os.replace(backup, target)
        raise


def _bundle_is_current(app_path, digest, config_text):
    executable = app_path / "Contents/MacOS" / MENUBAR_APP_NAME
    plist_file = app_path / "Contents/Info.plist"
    stamp_file = app_path / "Contents/Resources/build-digest.txt"
    config_file = app_path / "Contents/Resources/config.json"
    if not (executable.is_file() and plist_file.is_file() and stamp_file.is_file() and config_file.is_file()):
        return False
    try:
        return (stamp_file.read_text(encoding="utf-8").strip() == digest
                and config_file.read_text(encoding="utf-8") == config_text)
    except OSError:
        return False


def menubar_app(device_name=None, target=None):
    root = Path(__file__).resolve().parent
    source = root / "mac/menubar.m"
    header = root / "mac/pasteboard.h"
    plist = root / "mac/menubar-Info.plist"
    digest = _helper_digest(source, header, plist)
    app_path = Path(target) if target is not None else (LOCAL / "tools" / f"{MENUBAR_APP_NAME}.app")
    app_path.parent.mkdir(mode=0o755, exist_ok=True, parents=True)
    guard = app_path.parent / f".{app_path.name}.lock"
    with lock(guard, deadline=time.monotonic() + 60):
        config_text = json.dumps(_menubar_config(device_name, existing_app=app_path),
                                 indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if _bundle_is_current(app_path, digest, config_text):
            return app_path
        with tempfile.TemporaryDirectory(dir=app_path.parent, prefix=".stage-app-") as tmp:
            staged = Path(tmp) / f"{MENUBAR_APP_NAME}.app"
            macos_dir = staged / "Contents/MacOS"
            resources_dir = staged / "Contents/Resources"
            macos_dir.mkdir(parents=True)
            resources_dir.mkdir(parents=True)
            shutil.copyfile(plist, staged / "Contents/Info.plist")
            (resources_dir / "config.json").write_text(config_text, encoding="utf-8")
            (resources_dir / "build-digest.txt").write_text(digest + "\n", encoding="utf-8")
            executable = macos_dir / MENUBAR_APP_NAME
            subprocess.run(["xcrun", "clang", "-fobjc-arc", "-framework", "AppKit", "-framework",
                            "ApplicationServices", "-framework", "Carbon",
                            source, "-o", executable],
                           check=True, timeout=30)
            _codesign_bundle(staged)
            _swap_bundle(staged, app_path, tmp)
    return app_path


def install_menubar_app(app_dir=None, device_name=None):
    source_app = menubar_app(device_name=device_name)
    dest_dir = Path(app_dir).expanduser().resolve() if app_dir is not None else (Path.home() / "Applications")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_app = dest_dir / f"{MENUBAR_APP_NAME}.app"
    if dest_app.resolve(strict=False) == source_app.resolve(strict=False):
        return dest_app
    digest = (source_app / "Contents/Resources/build-digest.txt").read_text(encoding="utf-8").strip()
    config_text = (source_app / "Contents/Resources/config.json").read_text(encoding="utf-8")
    lock_dir = LOCAL / "tools"
    lock_dir.mkdir(mode=0o755, exist_ok=True, parents=True)
    guard = lock_dir / ".install-menubar-app.lock"
    with lock(guard, deadline=time.monotonic() + 60):
        if _bundle_is_current(dest_app, digest, config_text):
            return dest_app
        with tempfile.TemporaryDirectory(dir=dest_dir, prefix=".stage-app-") as tmp:
            staged = Path(tmp) / f"{MENUBAR_APP_NAME}.app"
            shutil.copytree(source_app, staged)
            _codesign_bundle(staged)
            _swap_bundle(staged, dest_app, tmp)
    return dest_app


def menubar_helper():
    return menubar_app() / "Contents/MacOS" / MENUBAR_APP_NAME


def paste_window(device, pid, title, text=None):
    helper = window_helper()
    if text is None:
        prompted = subprocess.run([helper, "input"], capture_output=True, check=True).stdout
        if not prompted:
            return {"submitted": False}
        text = json.loads(prompted)["text"]
        if not text:
            return {"submitted": False}
    proc = subprocess.run([helper, str(pid), "paste", title], input=text.encode(),
                          capture_output=True, check=True)
    result = json.loads(proc.stdout.decode())
    return {"submitted": True, "pasted": result["pasted"], "copied": result["copied"]}


def launch_menubar(device, detach=False):
    directory = device.directory / ".control/windows"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = directory / "_menubar.json"
    guard = directory / "_menubar.lock"
    helper = menubar_helper()
    cfctl_path = str(Path(__file__).with_name("cfctl.py"))
    with lock(guard, deadline=device.deadline):
        if state.is_file():
            try:
                record = json.loads(state.read_text())
            except (OSError, ValueError):
                record = None
            if record:
                pid = str(record.get("pid", ""))
                sig = device.run(["ps", "-ww", "-p", pid, "-o", "lstart=,command="], check=False) if pid.isdecimal() else ""
                if sig and sig == record.get("signature"):
                    return {"device": device.name, "pid": int(pid), "running": True, "already_running": True}
            state.unlink(missing_ok=True)
        cmd = [str(helper), sys.executable, cfctl_path, device.name]
        if detach:
            log_path = directory / "_menubar.log"
            with log_path.open("w") as log:
                process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                           start_new_session=True)
            time.sleep(0.25)
            sig = device.run(["ps", "-ww", "-p", str(process.pid), "-o", "lstart=,command="], check=False)
            if not sig or process.poll() is not None:
                raise RuntimeError(f"菜单栏启动失败，详见 {log_path}")
            write_state(state, {"pid": process.pid, "signature": sig})
            return {"device": device.name, "pid": process.pid, "running": True, "detached": True, "log": str(log_path)}
        process = subprocess.Popen(cmd)
        sig = device.run(["ps", "-ww", "-p", str(process.pid), "-o", "lstart=,command="], check=False)
        if sig:
            write_state(state, {"pid": process.pid, "signature": sig})
    try:
        rc = process.wait()
        if rc:
            raise RuntimeError(f"菜单栏退出码 {rc}")
    finally:
        with lock(guard, deadline=time.monotonic() + 5):
            if state.exists() and json.loads(state.read_text()).get("pid") == process.pid:
                state.unlink()
    return {"device": device.name, "closed": True}


def query_window_state(helper, pid, title):
    try:
        proc = subprocess.run([helper, str(pid), "state", title], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return proc.stdout.strip() or ("gone" if proc.returncode else "unknown")


def find_scrcpy_server_pids(serial, scid):
    if not scid:
        return []
    cmd = ["adb", "-H", "127.0.0.1", "-P", "5037", "-s", serial, "shell", "ps", "-A", "-o", "PID,ARGS"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    token = f"scid={scid.lower()}"
    pids = []
    for line in proc.stdout.splitlines():
        lower = line.lower()
        if "com.genymobile.scrcpy.server" not in lower or token not in lower:
            continue
        first = line.split(None, 1)[0]
        if first.isdecimal():
            pids.append(int(first))
    return pids


def signal_scrcpy_server(serial, scid, sig):
    pids = find_scrcpy_server_pids(serial, scid)
    if not pids:
        return False
    cmd = ["adb", "-H", "127.0.0.1", "-P", "5037", "-s", serial, "shell",
           "kill", f"-{sig}", *(str(p) for p in pids)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def update_window_fields(guard, state, pid, **fields):
    try:
        with lock(guard, deadline=time.monotonic() + 2):
            if not state.is_file():
                return
            record = json.loads(state.read_text())
            if record.get("pid") != pid:
                return
            changed = any(record.get(k) != v for k, v in fields.items())
            if changed:
                record.update(fields)
                write_state(state, record)
    except (OSError, RuntimeError, ValueError):
        pass


class MinimizeThrottler:
    """监听宿主窗口最小化状态，最小化防抖后挂起对应的 Android scrcpy-server，恢复或退出时立即唤醒。"""

    def __init__(self, serial, scid, pid, title, guard, state, helper, *,
                 debounce=MINIMIZE_DEBOUNCE_SECONDS, poll_interval=MINIMIZE_POLL_SECONDS):
        self.serial = serial
        self.scid = scid
        self.pid = pid
        self.title = title
        self.guard = guard
        self.state = state
        self.helper = helper
        self.debounce = debounce
        self.poll_interval = poll_interval
        self.stop_event = threading.Event()
        self.seen_visible = False
        self.minimized_since = None
        self.paused = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def ensure_scid(self):
        if not self.scid:
            found = discover_scid(self.pid)
            if found:
                self.scid = found
                update_window_fields(self.guard, self.state, self.pid, scid=found)
        return self.scid

    def step(self, window_state, now):
        if window_state == "visible":
            self.seen_visible = True
            self.minimized_since = None
            self.ensure_scid()
            if self.paused:
                signal_scrcpy_server(self.serial, self.scid, "CONT")
                self.paused = False
                update_window_fields(self.guard, self.state, self.pid, paused=False)
        elif window_state == "minimized" and self.seen_visible:
            if self.minimized_since is None:
                self.minimized_since = now
            elif not self.paused and now - self.minimized_since >= self.debounce:
                scid = self.ensure_scid()
                if scid and signal_scrcpy_server(self.serial, scid, "STOP"):
                    self.paused = True
                    update_window_fields(self.guard, self.state, self.pid, paused=True)
        elif window_state == "gone":
            return False
        return True

    def _run(self):
        while not self.stop_event.wait(self.poll_interval):
            status = query_window_state(self.helper, self.pid, self.title)
            if not self.step(status, time.monotonic()):
                return

    def close(self):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        if self.paused and self.scid:
            signal_scrcpy_server(self.serial, self.scid, "CONT")
            self.paused = False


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
    binary = str(bundled) if bundled.is_file() else find_binary("scrcpy")
    if not binary:
        raise RuntimeError("缺少支持 --flex-display 的 scrcpy，请运行 cfctl setup --install-deps 或参阅 README")
    return binary, {**os.environ, "ADB_SERVER_SOCKET": "tcp:127.0.0.1:5037",
                    "ADB": find_binary("adb") or "adb"}


def show_primary(device):
    directory = device.directory / ".control/windows"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = directory / "_primary.json"
    title = device.name + " · Android 主显示器"
    helper = window_helper()
    with lock(state.with_suffix(".lock"), deadline=device.deadline):
        record = live_record(device, state, title)
        if record is not None:
            device.run([helper, str(record["pid"]), "focus", title])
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
                    write_state(state, {"pid": process.pid, "signature": signature})
                    return
                time.sleep(.15)
            raise RuntimeError(f"主显示器窗口未出现，见 {state.with_suffix('.log')}")
        except BaseException:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            raise


def spawn_detached_window(d, args, directory, state, title):
    """拉起独立的后台窗口托管进程，等待窗口记录就绪后立即返回终端控制权。"""
    log_path = directory / (args.package + ".log")
    cmd = [sys.executable, "-B", str(Path(__file__).with_name("cfctl.py")),
           "--device", d.name, "window", "open", args.package, "--size", args.size]
    if args.dpi is not None:
        cmd.extend(["--dpi", str(args.dpi)])
    if getattr(args, "max_fps", None) is not None:
        cmd.extend(["--max-fps", str(args.max_fps)])
    if getattr(args, "video_codec", None):
        cmd.extend(["--video-codec", args.video_codec])
    if getattr(args, "placement", None):
        cmd.extend(["--placement", args.placement])
    if getattr(args, "audio", False):
        cmd.append("--audio")
    if getattr(args, "no_auto_pause", False):
        cmd.append("--no-auto-pause")
    if getattr(args, "no_auto_reconnect", False):
        cmd.append("--no-auto-reconnect")
    else:
        cmd.append("--auto-reconnect")
    if getattr(args, "print_fps", False):
        cmd.append("--print-fps")
    if getattr(args, "verbose", False):
        cmd.append("--verbose")
    with log_path.open("w") as log:
        supervisor = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    helper = window_helper()
    while time.monotonic() < d.deadline:
        record = live_record(d, state, title)
        if record is not None:
            if query_window_state(helper, record["pid"], title) in ("visible", "minimized"):
                return {"device": d.name, "package": args.package, "pid": record["pid"],
                        "placement": record.get("placement"), "detached": True, "log": str(log_path)}
        if supervisor.poll() is not None:
            detail = log_path.read_text(errors="replace").strip().splitlines()
            tail = detail[-1] if detail else f"退出码 {supervisor.returncode}"
            raise RuntimeError(f"后台窗口启动失败：{tail}（详见 {log_path}）")
        time.sleep(0.15)
    raise RuntimeError(f"等待后台窗口出现超时，详见 {log_path}")


def window_command(d, args):
    if sys.platform != "darwin":
        raise ValueError("独立窗口需要 macOS 图形会话")
    directory = d.directory / ".control/windows"
    if args.action == "menubar":
        return launch_menubar(d, detach=getattr(args, "detach", False))
    if args.action == "status":
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        helper = window_helper()
        with lock(directory / "_slots.lock", deadline=d.deadline):
            active = live_windows(d, directory)
        rows = []
        for package, record in active.items():
            title = f"{d.name} · {package}"
            rows.append({
                "package": package,
                "pid": record["pid"],
                "placement": record.get("placement"),
                "scid": record.get("scid"),
                "state": query_window_state(helper, record["pid"], title),
                "paused": bool(record.get("paused", False)),
                "reconnects": int(record.get("reconnects", 0)),
                "log": str(directory / (package + ".log")) if (directory / (package + ".log")).is_file() else None,
            })
        return rows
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
        launched = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("cfctl.py")),
                                   "--json", "--device", d.name, "window", "open", "--detach", selection],
                                  capture_output=True, text=True, check=True)
        return json.loads(launched.stdout)["result"]
    if not re.fullmatch(PACKAGE, args.package):
        raise ValueError("需要 Android 包名")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = directory / (args.package + ".json")
    guard = state.with_suffix(".lock")
    closing = state.with_suffix(".closing")
    slots_lock = directory / "_slots.lock"
    title = f"{d.name} · {args.package}"
    if args.action == "paste":
        with lock(guard, deadline=d.deadline):
            record = live_record(d, state, title)
            if record is None:
                raise ValueError("请先打开指定包的应用窗口")
            if record.get("paused") and record.get("scid"):
                signal_scrcpy_server(d.serial, record["scid"], "CONT")
            pid = int(record["pid"])
        return paste_window(d, pid, title, text=getattr(args, "text", None))
    if args.action == "edit":
        with lock(guard, deadline=d.deadline):
            record = live_record(d, state, title)
            if record is None:
                raise ValueError("请先打开指定包的应用窗口")
            if record.get("paused") and record.get("scid"):
                signal_scrcpy_server(d.serial, record["scid"], "CONT")
            d.run([window_helper(), str(record["pid"]), "focus", title])
        return edit_window(d, args.package)
    if args.action == "open" and getattr(args, "detach", False):
        with lock(guard, deadline=d.deadline):
            record = live_record(d, state, title)
            if record is not None:
                if record.get("paused") and record.get("scid"):
                    signal_scrcpy_server(d.serial, record["scid"], "CONT")
                d.run([window_helper(), str(record["pid"]), "focus", title])
                return {"device": d.name, "package": args.package, "operation": "focus", "pid": int(record["pid"])}
        return spawn_detached_window(d, args, directory, state, title)

    throttler = None
    auto_reconnect = bool(getattr(args, "auto_reconnect", False)) and not getattr(args, "no_auto_reconnect", False)
    with lock(guard, deadline=d.deadline):
        record = live_record(d, state, title)
        if record is not None:
            if record.get("paused") and record.get("scid"):
                signal_scrcpy_server(d.serial, record["scid"], "CONT")
            # AppKit 以 PID 定位对应的 scrcpy 应用；每个进程管理一个独立窗口。
            operation = "close" if args.action == "close" else "focus"
            if operation == "close":
                closing.touch()
            d.run([window_helper(), str(record["pid"]), operation, title])
            return {"device": d.name, "package": args.package, "operation": operation, "pid": int(record["pid"])}
        if args.action == "close":
            closing.unlink(missing_ok=True)
            return {"device": d.name, "package": args.package, "closed": True}
        closing.unlink(missing_ok=True)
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
               "--start-app=" + args.package, "--window-title", title]
        if not getattr(args, "audio", False):
            cmd.append("--no-audio")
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
        requested_placement = getattr(args, "placement", None)
        video_size = tuple(map(int, size.groups()))

        def spawn_once(device_ctx, preferred_slot, reconnect_count):
            with lock(slots_lock, deadline=device_ctx.deadline):
                occupied = {rec.get("placement") for pkg_name, rec in live_windows(device_ctx, directory).items()
                            if pkg_name != args.package and rec.get("placement")}
                proc, chosen_slot = start_client(device_ctx, cmd, env, directory, preferred_slot,
                                                 headless, video_size, occupied=occupied)
                try:
                    signature = device_ctx.run(["ps", "-ww", "-p", str(proc.pid), "-o", "lstart=,command="], check=False)
                    if not signature or proc.poll() is not None:
                        raise RuntimeError("scrcpy 启动失败")
                    scid = discover_scid(proc.pid, runner=device_ctx.run)
                    write_state(state, {"pid": proc.pid, "signature": signature, "placement": chosen_slot,
                                        "scid": scid, "paused": False, "reconnects": reconnect_count})
                except BaseException:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait()
                    raise
            local_throttler = None
            if not getattr(args, "no_auto_pause", False):
                try:
                    helper = window_helper()
                except (OSError, subprocess.SubprocessError):
                    helper = None
                if helper is not None:
                    local_throttler = MinimizeThrottler(device_ctx.serial, scid, proc.pid, title, guard, state, helper)
                    local_throttler.start()
            return proc, chosen_slot, local_throttler

        process, slot, throttler = spawn_once(d, requested_placement, 0)
    reconnect_total = 0
    consecutive_failures = 0
    try:
        while True:
            started_at = time.monotonic()
            result = process.wait()
            if throttler is not None:
                throttler.close()
                throttler = None
            if result == 0 or closing.exists() or not auto_reconnect:
                if result and not closing.exists():
                    raise RuntimeError(f"scrcpy 退出码 {result}")
                break
            if time.monotonic() - started_at >= STABLE_SESSION_SECONDS:
                consecutive_failures = 0
            consecutive_failures += 1
            if consecutive_failures > MAX_RECONNECT_ATTEMPTS:
                raise RuntimeError(f"scrcpy 连续异常退出 {consecutive_failures} 次（最后退出码 {result}）")
            if not d.cvd and not vm_running(d.directory):
                break
            backoff = min(1.0 * (2 ** (consecutive_failures - 1)), 4.0)
            print(f"[cfctl] 窗口 {args.package} 异常断开（退出码 {result}），{backoff:.0f}s 后尝试第 "
                  f"{consecutive_failures}/{MAX_RECONNECT_ATTEMPTS} 次自动重连…", file=sys.stderr, flush=True)
            time.sleep(backoff)
            if closing.exists() or (not d.cvd and not vm_running(d.directory)):
                break
            from cfctl import Device
            recovery = Device(d.name, 25)
            try:
                recovery.ready(wait=True)
            except (OSError, RuntimeError, TimeoutError, subprocess.SubprocessError):
                continue
            reconnect_total += 1
            try:
                with lock(guard, deadline=recovery.deadline):
                    if closing.exists():
                        break
                    process, slot, throttler = spawn_once(recovery, slot or requested_placement, reconnect_total)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                continue
    finally:
        if throttler is not None:
            throttler.close()
        closing.unlink(missing_ok=True)
        with lock(guard, deadline=time.monotonic() + 5):
            if state.exists() and json.loads(state.read_text()).get("pid") == process.pid:
                state.unlink()
    return {"device": d.name, "package": args.package, "closed": True, "reconnects": reconnect_total}
