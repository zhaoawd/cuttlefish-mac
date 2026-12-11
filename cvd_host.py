"""Cuttlefish 实例（1..64）的运行配置、宿主进程和正常关机。"""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import time

from instance_store import LOCAL, lock
from phone import QEMU, ROOT

NAME = "darwin-1" if platform.system() == "Darwin" else "linux-1"
MAX_INSTANCE_NUM = 64


def cvd_prefix():
    return "darwin" if platform.system() == "Darwin" else "linux"


def validate_instance_num(instance_num):
    if type(instance_num) is not int or not 1 <= instance_num <= MAX_INSTANCE_NUM:
        raise ValueError(f"Cuttlefish 实例号须在 1..{MAX_INSTANCE_NUM} 之间")
    return instance_num


def cvd_device_name(instance_num=1):
    return f"{cvd_prefix()}-{validate_instance_num(instance_num)}"


def parse_cvd_device(name):
    if not isinstance(name, str):
        return None
    prefix, sep, suffix = name.partition("-")
    if not (sep and prefix == cvd_prefix() and suffix.isascii() and suffix.isdecimal()):
        return None
    num = int(suffix)
    if suffix != str(num) or not 1 <= num <= MAX_INSTANCE_NUM:
        raise ValueError(f"Cuttlefish 实例号须在 1..{MAX_INSTANCE_NUM} 之间")
    return num


def detect_instance_num(directory):
    config_path = Path(directory) / "cuttlefish/assembly/cuttlefish_config.json"
    if not config_path.is_file():
        return 1
    instances = json.loads(config_path.read_text()).get("instances")
    if not isinstance(instances, dict) or len(instances) != 1:
        raise ValueError("Cuttlefish 配置须包含单个已组装实例")
    key = next(iter(instances))
    if not (isinstance(key, str) and key.isascii() and key.isdecimal()):
        raise ValueError("Cuttlefish 配置中的实例号无效")
    return validate_instance_num(int(key))


def run_directory(instance_num=1):
    validate_instance_num(instance_num)
    specific = os.environ.get(f"CF_RUN_{instance_num}")
    if specific:
        return Path(specific).resolve()
    common = os.environ.get("CF_RUN")
    if common:
        return Path(common).resolve()
    suffix = f"run-{cvd_prefix()}" if instance_num == 1 else f"run-{cvd_prefix()}-{instance_num}"
    return (LOCAL / suffix).resolve()


def configured_extra_cvd_numbers():
    numbers = []
    prefix = f"run-{cvd_prefix()}-"
    for num in range(2, MAX_INSTANCE_NUM + 1):
        specific = os.environ.get(f"CF_RUN_{num}")
        candidate = Path(specific).resolve() if specific else (LOCAL / f"{prefix}{num}").resolve()
        if candidate.is_dir():
            numbers.append(num)
    return numbers


def tcp_listeners(device, port):
    if platform.system() != "Darwin":
        lsof = shutil.which("lsof") or "/usr/sbin/lsof"
        return set(device.run([lsof, "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
                              check=False).splitlines())
    # netstat 的 TCP PCB 查询在部分宿主进程环境中会返回空表。
    table = device.run(["/usr/bin/nettop", "-n", "-m", "tcp", "-L", "1", "-J", "state"], limit=3,
                       env=dict(os.environ, LC_ALL="C"))
    header, _, rows = table.partition("\n")
    if header != ",state,":
        detail = f"：{header}" if header else ""
        raise RuntimeError(f"nettop 未返回 TCP 表头{detail}")
    owners = set()
    pid = ""
    for line in rows.splitlines():
        try:
            label, state, _ = line.rsplit(",", 2)
        except ValueError as exc:
            raise RuntimeError("无法识别 nettop TCP 表的列") from exc
        if not state:
            # 每个进程的套接字行紧跟在 name.pid 之后。
            pid = label.rpartition(".")[2]
            continue
        if state.casefold() != "listen":
            continue
        local, separator, _ = label.partition("<->")
        if not separator:
            raise RuntimeError("无法识别 nettop 的 TCP 监听地址")
        if not local.endswith((f":{port}", f".{port}")):
            continue
        if not pid.isascii() or not pid.isdecimal() or int(pid) <= 0:
            raise RuntimeError(f"nettop 未返回端口 {port} 的有效监听进程 PID")
        owners.add(pid)
    return owners


class CvdHost:
    def __init__(self, directory, instance_num=1):
        validate_instance_num(instance_num)
        self.instance_num = instance_num
        self.cvd_id = f"cvd-{instance_num}"
        key = str(instance_num)
        self.run = directory
        self.directory = directory / f"cuttlefish/instances/{self.cvd_id}"
        self.config = directory / "cuttlefish/assembly/cuttlefish_config.json"
        self.port = 6520 + instance_num - 1
        raw_cid = os.environ.get(f"CF_VSOCK_CID_{instance_num}") or os.environ.get("CF_VSOCK_CID")
        if raw_cid is not None:
            if not (raw_cid.isascii() and raw_cid.isdecimal() and int(raw_cid) >= 3):
                raise ValueError("Cuttlefish 的 vsock CID 须为不小于 3 的整数")
            self.vsock_cid = int(raw_cid)
        else:
            self.vsock_cid = 15 + instance_num
        self.webrtc_device_id = self.cvd_id
        self.webrtc_sig_port = 8443 + instance_num - 1
        self.serial = None
        self.monitor = None
        self.vm_manager = None
        self.crosvm_socket = None
        if self.config.exists():
            config = json.loads(self.config.read_text())
            item = config.get("instances", {}).get(key, {})
            if not all(item.get(field) for field in ("instance_dir", "adb_host_port", "serial_number")):
                raise ValueError(f"Cuttlefish 配置缺少实例 {key} 的目录、端口或序列号")
            if (Path(item["instance_dir"]).resolve() != self.directory or
                    Path(config.get("root_dir", "")).resolve() != directory / "cuttlefish"):
                raise ValueError("Cuttlefish 配置指向其他运行目录")
            if platform.system() == "Linux" and set(config["instances"]) != {key}:
                raise ValueError(f"Linux 运行目录须仅包含 Cuttlefish 实例 {key}")
            self.vm_manager = item.get("vm_manager") or config.get("vm_manager", "qemu_cli")
            self.port = item["adb_host_port"]
            self.serial = item["serial_number"]
            if type(self.port) != int or not 1 <= self.port <= 65535 or not self.serial:
                raise ValueError("Cuttlefish 的 ADB 配置无效")
            if type(item.get("vsock_guest_cid")) is int and item["vsock_guest_cid"] >= 3:
                self.vsock_cid = item["vsock_guest_cid"]
            if item.get("webrtc_device_id"):
                self.webrtc_device_id = item["webrtc_device_id"]
            sig_port = config.get("webrtc_sig_server_port")
            if (not item.get("webrtc_start_sig_server") and not item.get("webrtc_start_sig_server_proxy")
                    and type(sig_port) is int and 1 <= sig_port <= 65535 and sig_port != 443):
                self.webrtc_sig_port = sig_port
            if config.get("instances_uds_dir"):
                internal = Path(config["instances_uds_dir"]) / f"{self.cvd_id}/internal"
                if self.vm_manager == "crosvm":
                    self.crosvm_socket = internal / "crosvm_control.sock"
                else:
                    self.monitor = internal / "qemu_monitor.sock"

    def darwin_processes(self, device):
        def pids(*args):
            result = device.run(["/usr/bin/pgrep", *args], check=False, limit=3)
            if any(not line.isdecimal() for line in result.splitlines()):
                raise RuntimeError(f"pgrep 查询失败：{result}")
            return set(result.splitlines())

        listeners = tcp_listeners(device, self.port)
        registry = Path(f"/tmp/cuttlefish_instances_{os.getuid()}.json")
        members = set()
        foreign = False
        if registry.is_file():
            entry = json.loads(registry.read_text()).get("instances", {}).get(str(self.instance_num), {})
            pid = str(entry.get("run_cvd_pid", ""))
            if pid.isdecimal() and pid in pids("-x", "run_cvd"):
                if Path(entry.get("config_path", "")).resolve() == self.config.resolve():
                    members.add(pid)
                else:
                    foreign = True
        children = members.copy()
        while children:
            children = pids("-P", ",".join(sorted(children)), ".") - members
            members.update(children)
        vm = bool(members and members & pids("-x", "qemu-system-aarch64"))
        owner = bool(listeners) and listeners <= members
        return dict(host_running=bool(members), qemu=vm, owns_port=owner,
                    conflict=foreign or bool(listeners and not owner))

    def processes(self, device):
        # run_cvd、VM 和 ADB 代理属于同一棵进程树。端口和来宾序列号均可能复用。
        if platform.system() == "Darwin":
            return self.darwin_processes(device)
        rows = device.run(["ps", "-axo", "pid=,ppid=,comm="]).splitlines()
        procs = {}
        for line in rows:
            fields = line.strip().split(None, 2)
            if len(fields) == 3:
                procs[fields[0]] = (fields[1], Path(fields[2]).name)
        listeners = tcp_listeners(device, self.port)
        roots = set()
        foreign = False
        for pid, (_, process) in procs.items():
            if process != "run_cvd":
                continue
            try:
                directory = (Path("/proc") / pid / "cwd").readlink()
            except (PermissionError, FileNotFoundError, ProcessLookupError):
                continue
            if directory == self.directory:
                roots.add(pid)
            elif directory.parts[-3:] == ("cuttlefish", "instances", self.cvd_id):
                foreign = True

        def belongs(pid):
            while pid in procs and pid != procs[pid][0]:
                if pid in roots:
                    return True
                pid = procs[pid][0]
            return False

        vm = any(name in ("qemu-system-aarch64", "qemu-system-aar") and belongs(p)
                 for p, (_, name) in procs.items())
        owner = bool(listeners) and all(belongs(p) for p in listeners)
        state = dict(host_running=bool(roots), qemu=vm, owns_port=owner,
                     conflict=foreign or bool(listeners and not owner))
        if self.vm_manager == "crosvm":
            state["crosvm"] = False
            for pid, (_, name) in procs.items():
                if name != "crosvm" or not belongs(pid) or not self.crosvm_socket:
                    continue
                try:
                    argv = (Path("/proc") / pid / "cmdline").read_bytes().split(b"\0")
                except (PermissionError, FileNotFoundError, ProcessLookupError):
                    continue
                if b"run" in argv and os.fsencode(f"--socket={self.crosvm_socket}") in argv:
                    state["crosvm"] = True
                    break
        return state

    @staticmethod
    def client_environment():
        env = os.environ.copy()
        for key in ("CF_API_TOKEN", "ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_ADB_SERVER_PORT"):
            env.pop(key, None)
        return env

    def environment(self):
        env = self.client_environment()
        key = str(self.instance_num)
        env.update(HOME=str(self.run), CF_RUN=str(self.run), ANDROID_HOST_OUT=str(self.run),
                   ANDROID_PRODUCT_OUT=str(self.run), CUTTLEFISH_INSTANCE=key, CF_INSTANCE_NUM=key)
        if platform.system() == "Darwin":
            env["QEMU_BINARY_DIR"] = str(QEMU.resolve())
        env.pop("CUTTLEFISH_CONFIG_FILE", None)
        return env

    def lifecycle(self, d, action, *, reconnect_snapshots=False, force=False):
        if not self.run.is_dir():
            raise ValueError(f"缺少宿主运行目录 {self.run}")
        with lock(self.run / ".cfctl-control.lock", deadline=d.deadline):
            state = self.processes(d)
            if state["conflict"]:
                raise RuntimeError("实例号或 ADB 端口已被其他进程占用")
            if reconnect_snapshots:
                if platform.system() != "Darwin":
                    raise ValueError("重连快照需要 Darwin CVD")
                mode = self.run / ".cfctl-reconnect"
                if state["host_running"] and not mode.is_dir():
                    raise ValueError("启用重连快照前请先正常关闭实例")
                mode.mkdir(mode=0o700, exist_ok=True)
            if action == "start":
                if platform.system() == "Linux":
                    manager = os.environ.get("CF_LINUX_VM_MANAGER", self.vm_manager or "qemu_cli")
                    if manager not in ("qemu_cli", "crosvm"):
                        raise ValueError("CF_LINUX_VM_MANAGER 需要 qemu_cli 或 crosvm")
                    if self.vm_manager and manager != self.vm_manager:
                        raise ValueError("切换 VM 管理器需要独立的 CF_RUN 目录")
                # 使用当前用户的 ADB 密钥，包括从节点重启或宿主已启动的状态恢复时。
                d.run(["adb", "-L", "tcp:localhost:5037", "start-server"], env=self.client_environment())
                if not state["host_running"]:
                    if platform.system() == "Darwin":
                        cmd = [ROOT / "cf.sh", "start"]
                    else:
                        accel = os.environ.get("CF_LINUX_ACCEL", "kvm")
                        virt_wifi = os.environ.get("CF_KVM_VIRT_WIFI") == "1"
                        if manager == "crosvm" and (accel != "kvm" or os.environ.get("CF_KVM_HUGETLBFS") or virt_wifi):
                            raise ValueError("crosvm 需要 KVM，并使用独立于 QEMU 的内存和网络配置")
                        cmd = [self.run / "bin/launch_cvd", "--daemon",
                               f"--base_instance_num={self.instance_num}",
                               f"--vm_manager={manager}", "--gpu_mode=guest_swiftshader",
                               "--start_webrtc=true", f"--webrtc_device_id={self.cvd_id}",
                               f"--vsock_guest_cid={self.vsock_cid}",
                               "--cpus=2", "--memory_mb=3072", "--report_anonymous_usage_stats=n"]
                        if virt_wifi and accel != "kvm":
                            raise ValueError("CF_KVM_VIRT_WIFI 需要 Linux KVM")
                        if accel == "tcg":
                            cmd.append(f"--qemu_binary_dir={ROOT / 'linux-tcg'}")
                            # 同架构的 TCG 也使用 Cuttlefish 为软件模拟提供的超时倍率。
                            cmd.append("--extra_bootconfig_args=androidboot.hw_timeout_multiplier=50")
                        elif accel != "kvm":
                            raise ValueError("CF_LINUX_ACCEL 需要 kvm 或 tcg")
                        elif os.environ.get("CF_KVM_HUGETLBFS"):
                            pages = Path(os.environ["CF_KVM_HUGETLBFS"])
                            if not pages.is_absolute() or not pages.is_dir() or not os.access(pages, os.W_OK):
                                raise ValueError("CF_KVM_HUGETLBFS 需要可写的绝对目录")
                            if d.run(["findmnt", "-n", "-o", "FSTYPE", "-T", pages]) != "hugetlbfs":
                                raise ValueError("CF_KVM_HUGETLBFS 须位于已挂载的 hugetlbfs")
                        if accel == "kvm" and (os.environ.get("CF_KVM_HUGETLBFS") or virt_wifi):
                            cmd.append(f"--qemu_binary_dir={ROOT / 'linux-kvm'}")
                        if virt_wifi:
                            cmd.append("--extra_bootconfig_args=androidboot.wifi_impl=virt_wifi")
                    # launch_cvd 派生的宿主进程会继承描述符，避免经捕获管道等待 EOF。
                    with (self.run / "cfctl-launch.log").open("ab") as out:
                        proc = subprocess.run(cmd, cwd=self.run, stdin=subprocess.DEVNULL,
                                              stdout=out, stderr=out, env=self.environment(),
                                              timeout=max(0.01, d.deadline - time.monotonic()))
                    if proc.returncode:
                        raise RuntimeError(f"launch_cvd 启动失败，见 {out.name}")
                    d.bind_cvd(CvdHost(self.run, self.instance_num))
                return d.ready(wait=True)
            if force:
                if not state["host_running"]:
                    raise RuntimeError("未找到所选 Cuttlefish 宿主进程")
            else:
                identity = d.status()
                if identity.get("adb") == "timeout" and identity.get("host_running") and identity.get("owns_port"):
                    time.sleep(0.5)
                    identity = d.status()
                if (identity["conflict"] or not identity["host_running"] or not (identity["qemu"] or identity.get("crosvm"))
                        or not identity["owns_port"] or not identity.get("serial_matches")):
                    raise RuntimeError(f"{d.name} 的 ADB 未就绪：{identity}")
                log = self.directory / "logs/kernel.log"
                with log.open("rb") as stream:
                    stream.seek(0, os.SEEK_END)
                    try:
                        d.adb("shell", "su", "0", "reboot", "-p", check=False, limit=30)
                    except subprocess.TimeoutExpired:
                        # 关机可能已提交，继续等待本次内核关机记录。
                        pass
                    data = b""
                    while b"reboot: Power down" not in data:
                        if time.monotonic() >= d.deadline:
                            raise TimeoutError("本次来宾关机未收到 Power down，保留宿主")
                        data = data[-256:] + stream.read()
                        time.sleep(0.1)
            cmd = [self.run / "bin/stop_cvd"]
            env = self.environment()
            if platform.system() == "Darwin":
                cmd.append(f"--instance_num={self.instance_num}")
            else:
                env["CUTTLEFISH_CONFIG_FILE"] = str(self.config)
            d.run(cmd, env=env)
            while True:
                after = self.processes(d)
                if not after["host_running"] and not after["owns_port"] and not after["conflict"]:
                    result = {"guest_shutdown": not force, "host_running": False, "port_closed": True}
                    if force:
                        result["forced"] = True
                    return result
                if time.monotonic() >= d.deadline:
                    raise TimeoutError("等待 Cuttlefish 宿主停止超时")
                time.sleep(0.2)
