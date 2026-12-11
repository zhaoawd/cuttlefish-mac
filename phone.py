#!/usr/bin/env python3
"""在 macOS 上直接用 Meta QEMU 启动已准备好的 Cuttlefish phone。"""

import argparse
import base64
import fcntl
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from cf_paths import data_home, qemu_bin_dir


ROOT = Path(__file__).resolve().parent
DATA_HOME = data_home(root=ROOT)
PHONE = Path(os.environ.get("CF_PHONE", DATA_HOME / "aosp-volume/phone")).resolve()
QEMU = qemu_bin_dir(data_dir=DATA_HOME)
ADB_PORT = int(os.environ.get("CF_ADB_PORT", 16521))
if not 1 <= ADB_PORT <= 65535:
    raise ValueError("CF_ADB_PORT 必须在 1 到 65535 之间。")
SERIAL = f"127.0.0.1:{ADB_PORT}"


def adb(*args, connect=False, check=True):
    prefix = ["adb"] if connect else ["adb", "-s", SERIAL]
    result = subprocess.run(prefix + list(args), capture_output=True, text=True, timeout=20)
    if check and result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout.strip()


def disk_directory(directory):
    active = directory / ".active-disks"
    if active.is_symlink():
        target = active.resolve(strict=True)
        if target.parent != directory / ".disk-sets":
            raise ValueError(f"无效的磁盘目录：{target}")
        return target
    return directory


def persistent_disk(disks):
    qcow = disks / "persistent.qcow2"
    raw = disks / "persistent.raw"
    if qcow.is_file() and raw.is_file():
        raise ValueError(f"实例有两个持久分区磁盘：{disks}")
    return (qcow, "qcow2") if qcow.is_file() else (raw, "raw")


def network_enabled():
    raw = os.environ.get("CF_PHONE_NETWORK", "off").strip().lower()
    if raw in ("on", "1", "true", "yes"):
        return True
    if raw in ("off", "0", "false", "no", ""):
        return False
    raise ValueError("CF_PHONE_NETWORK 须为 on 或 off")


def instance_id(directory=None):
    target = PHONE if directory is None else Path(directory)
    control = target / ".control"
    control.mkdir(mode=0o700, exist_ok=True)
    marker = control / "instance-id"
    if marker.is_file():
        value = marker.read_text().strip()
        if re.fullmatch(r"[0-9a-f]{16}", value):
            return value
    value = secrets.token_hex(8)
    marker.write_text(value + "\n")
    return value


def phone_timeout(default):
    raw = os.environ.get("CF_PHONE_TIMEOUT")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("CF_PHONE_TIMEOUT 须为正数") from exc
    if value <= 0:
        raise ValueError("CF_PHONE_TIMEOUT 须为正数")
    return value


def start_vm(console_input, boot_log):
    disks = disk_directory(PHONE)
    display = os.environ.get("CF_PHONE_DISPLAY", "cocoa")
    if display not in ("cocoa", "none"):
        raise ValueError("CF_PHONE_DISPLAY 须为 cocoa 或 none")
    outbound = network_enabled()
    persist, fmt = persistent_disk(disks)
    for name in ("kernel", "initrd", "userdata-overlay.qcow2", persist.name, "system.qcow2"):
        if not (disks / name).is_file():
            raise RuntimeError(f"缺少 {disks / name}，请先准备设备镜像。")
    (PHONE / ".control").mkdir(mode=0o700, exist_ok=True)
    args = [
        str(QEMU / "qemu-system-aarch64"), "-name", f"Cuttlefish Android 16 (ADB {ADB_PORT})",
        "-machine", "virt,accel=hvf,gic-version=3", "-cpu", "host", "-smp", "4", "-m", "3072",
        "-nodefaults", "-display", "cocoa,use-bgra=on" if display == "cocoa" else display,
        "-monitor", "none", "-qmp", "unix:.control/qmp.sock,server=on,wait=off",
        "-pidfile", str(PHONE / "qemu.pid"),
        "-serial", "file:kernel.log", "-no-reboot",
        "-kernel", str(disks / "kernel"), "-initrd", str(disks / "initrd"),
        "-append", "console=ttyAMA0 earlycon=pl011,mmio32,0x09000000 printk.devkmsg=on init=/init bootconfig panic=-1",
        "-device", "virtio-gpu-pci,xres=720,yres=1280", "-device", "virtio-rng-pci",
        "-device", "virtio-keyboard-pci", "-device", "virtio-tablet-pci",
        "-drive", f"if=none,id=os,format=qcow2,file={disks}/userdata-overlay.qcow2",
        "-device", "virtio-blk-pci,drive=os",
        "-drive", f"if=none,id=persist,format={fmt},file={persist}",
        "-device", "virtio-blk-pci,drive=persist",
        "-nic", f"user,model=virtio-net-pci,restrict=on,hostfwd=tcp:{SERIAL}-10.0.2.15:5555",
        "-device", "virtio-serial-pci,id=virtser,max_ports=31",
    ]
    if outbound:
        # 独立第二张 SLIRP 网卡保留为 eth1，由 Android EthernetNetworkFactory 自动完成 DHCP/DNS 与默认网络注册。
        args.extend(["-nic", "user,model=virtio-net-pci,net=10.0.3.0/24,dhcpstart=10.0.3.15"])
    if display == "cocoa":
        args.extend(["-g", "720x1280"])
    for n in range(17):
        backend = "stdio,id=hvc1" if n == 1 else f"null,id=hvc{n}"
        args.extend(["-chardev", backend, "-device", f"virtconsole,chardev=hvc{n},bus=virtser.0"])
    with (PHONE / "qemu.log").open("ab") as log:
        return subprocess.Popen(args, cwd=PHONE, stdin=console_input, stdout=boot_log,
                                stderr=log, start_new_session=True)


def vm_command(directory=PHONE):
    pidfile = directory / "qemu.pid"
    if not pidfile.is_file():
        return ""
    pid = pidfile.read_text().strip()
    if not pid.isdecimal():
        return ""
    state = subprocess.run(["ps", "-ww", "-o", "command=", "-p", pid], capture_output=True, text=True)
    persist, fmt = persistent_disk(disk_directory(directory))
    if (state.returncode == 0 and "qemu-system-aarch64" in state.stdout
            and f"id=persist,format={fmt},file={persist} " in state.stdout):
        return state.stdout
    return ""


def vm_running(directory=PHONE):
    return bool(vm_command(directory))


def vm_headless(directory):
    return " -display none " in vm_command(directory)


def vm_network(directory):
    return "net=10.0.3.0/24" in vm_command(directory)


def guest_matches_instance(directory=None):
    if adb("shell", "getprop", "ro.serialno", check=False) != "CUTTLEFISH-DIRECT":
        return False
    expected = instance_id(directory)
    actual = adb("shell", "getprop", "debug.cfctl.instance", check=False)
    return not actual or actual == expected


def launch_and_connect():
    fifo = PHONE / "console.in"
    if not fifo.exists():
        os.mkfifo(fifo, 0o600)
    if not stat.S_ISFIFO(fifo.stat().st_mode):
        raise RuntimeError(f"{fifo} 应为命名管道。")
    with os.fdopen(os.open(fifo, os.O_RDWR), "wb", buffering=0) as console:
        # QEMU 的标准输入固定从本实例的管道读取，可在 ADB 就绪后关闭控制端。
        boot = PHONE / "boot.log"
        vm = None
        if not vm_running():
            if boot.is_file() and boot.stat().st_size:
                boot.replace(PHONE / "boot.previous.log")
            with boot.open("wb") as output:
                vm = start_vm(console, output)
        with boot.open("rb") as output:
            output.seek(0, os.SEEK_END)
            deadline = time.monotonic() + phone_timeout(180)
            while time.monotonic() < deadline:
                if vm is not None and vm.poll() is not None:
                    raise RuntimeError(
                        f"QEMU 启动失败（退出码 {vm.returncode}），日志见 {PHONE / 'qemu.log'} 和 {PHONE / 'kernel.log'}"
                    )
                console.write(b"\necho CFREADY$(getprop sys.boot_completed)\n")
                time.sleep(1)
                if re.search(rb"(?:^|\n)CFREADY1\r*\n", output.read()):
                    break
            else:
                raise RuntimeError(f"等待 sys.boot_completed 超时，日志见 {boot}")
        inst = instance_id(PHONE)
        config = [f"setprop debug.cfctl.instance {inst}",
                  "ip link set buried_eth0 up", "ip addr replace 10.0.2.15/24 dev buried_eth0",
                  "ip route get 10.0.2.2 >/dev/null 2>&1 || ip rule add pref 9999 to 10.0.2.0/24 lookup main"]
        if network_enabled():
            # Cuttlefish 默认把 eth1 标记为受限网络；改名为 eth2 后由 EthernetNetworkFactory 自动注册为非受限默认网络并跑 DHCP/DNS。
            config.extend([
                "if ip link show eth1 >/dev/null 2>&1; then ip link set eth1 down; ip link set eth1 name eth2; ip link set eth2 up; fi",
            ])
        pub = Path.home() / ".android/adbkey.pub"
        if pub.is_file():
            # 只把开发机的公钥加入本次 userdebug 来宾。
            key = pub.read_text().split()[0]
            base64.b64decode(key, validate=True)
            keys = "/data/misc/adb/adb_keys"
            config.extend([f"grep -qsF {key} {keys} || echo {key} >> {keys}",
                           f"chown system:shell {keys}", f"chmod 640 {keys}", f"restorecon {keys}"])
        config.extend(["setprop service.adb.tcp.port 5555", "setprop ctl.restart adbd"])
        console.write(("su 0 sh -c '" + "; ".join(config) + "'\n").encode())
        for _ in range(45):
            adb("connect", SERIAL, connect=True, check=False)
            if adb("shell", "getprop", "sys.boot_completed", check=False) == "1":
                print(f"Android 16 已启动，ADB 设备为 {SERIAL}")
                return
            time.sleep(1)
    raise RuntimeError("Android 已启动，ADB 尚未就绪。请查看 Cocoa 窗口中的 ADB 授权提示。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "verify", "stop"])
    action = parser.parse_args().action
    if action == "start":
        if not PHONE.is_dir():
            parser.error(f"缺少设备目录 {PHONE}，请先挂载 AOSP 卷或组装镜像。")
        with (PHONE / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if adb("shell", "getprop", "ro.serialno", check=False) == "CUTTLEFISH-DIRECT":
                if not vm_running() or not guest_matches_instance(PHONE):
                    parser.error(f"{SERIAL} 已被其他实例使用。")
                print(f"ADB 已连接 {SERIAL}")
                return
            launch_and_connect()
    elif not vm_running():
        parser.error(f"未找到设备目录 {PHONE} 对应的运行中实例。")
    elif action == "stop":
        with (PHONE / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not vm_running():
                parser.error("实例已经停止。")
            if not guest_matches_instance(PHONE):
                parser.error("当前 ADB 设备的序列号或实例标识与本实例不符。")
            adb("shell", "su", "0", "reboot", "-p", check=False)
            stop_deadline = time.monotonic() + phone_timeout(60)
            while time.monotonic() < stop_deadline:
                if not (PHONE / "qemu.pid").exists():
                    print("Android 已关机。")
                    return
                time.sleep(1)
            raise RuntimeError("等待本实例关机超时。")
    else:
        for prop, expected in [("sys.boot_completed", "1"), ("ro.build.version.release", "16"),
                               ("ro.product.cpu.abi", "arm64-v8a"), ("ro.hardware", "cutf_cvm")]:
            value = adb("shell", "getprop", prop)
            print(f"{prop}={value}")
            if value != expected:
                raise SystemExit(1)
        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        adb("shell", "wm", "dismiss-keyguard")
        result = adb("shell", "am", "start", "-W", "-a", "android.settings.SETTINGS")
        print(result)
        if "Status: ok" not in result:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
