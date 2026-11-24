"""在新解包的专用 Darwin 实例 1 上验证快照加载失败、强制停止和外设重连。"""
import argparse
import json
import mmap
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from parity import ROOT, require
from reconnect_snapshot import instance_cli

sys.path.insert(0, str(ROOT))
from cfctl import qmp_connection
from cvd_host import CvdHost
from cvd_snapshot import peripherals, remove_channel, writable_disks


def damage_stream(path):
    magic = bytes.fromhex("5145564d00000003")
    with path.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as data:
        require(data[:4] == b"QFI\xfb", "测试盘格式不符")
        cluster = 1 << int.from_bytes(data[20:24], "big")
        offsets = [i for i in range(0, len(data), cluster) if data[i:i + len(magic)] == magic]
        require(len(offsets) == 1, f"无法唯一定位测试快照的迁移流头：{offsets}")
        start = offsets[0]
        data[start:start + 4] = b"FAIL"
        data.flush()


def run(directory):
    require(not (directory / "cuttlefish").exists() and not (directory / ".cfctl-reconnect").exists(),
            "故障注入需要新解包且从未启动的专用运行目录")
    cli = instance_cli(directory)
    tag = "fault-" + secrets.token_hex(6)
    partial = "partial-" + secrets.token_hex(6)
    qbin = Path(os.environ.get("QEMU_BINARY_DIR", ROOT / ".local-cf/qemu-install/bin"))
    try:
        cli("device", "start", "--reconnect-snapshots")
        cli("snapshot", "live-save", tag)
        host = CvdHost(directory)
        with qmp_connection(host.monitor, time.monotonic() + 10) as qmp:
            disks = writable_disks(qmp, host)
            streams = [Path(d["file"]).resolve() for d in disks if any(
                s["name"] == tag and s["vm-state-size"] for s in d["image"]["snapshots"])]
        require(len(streams) == 1 and directory in streams[0].parents, "无法确认测试迁移流所在盘")
        require(cli("device", "stop")["port_closed"], "修改快照前实例未停止")
        damage_stream(streams[0])
        cli("device", "start")
        error = cli("snapshot", "live-restore", tag, success=False)
        require("device stop --force" in error, error)
        diag = cli("doctor")
        status = diag["qmp"]["query-status"]
        require(not status["running"] and diag["adb"] != "device", str(diag))
        stopped = cli("device", "stop", "--force")
        require(stopped["forced"] and stopped["port_closed"] and not stopped["guest_shutdown"]
                and not stopped["host_running"], str(stopped))

        sdcard = (host.directory / "sdcard_overlay.img").resolve(strict=True)
        require(directory in sdcard.parents, "SD 卡路径不在测试目录内")
        subprocess.run([qbin / "qemu-img", "snapshot", "-c", partial, sdcard], check=True)
        started = cli("device", "start")
        host = CvdHost(directory)
        with qmp_connection(host.monitor, time.monotonic() + 30) as qmp:
            writable_disks(qmp, host)
            qmp("device_del", {"id": "cf-vsock"})
            until = time.monotonic() + 20
            while "cf-vsock" in peripherals(qmp):
                require(time.monotonic() < until, "测试 vsock 拔除超时")
                time.sleep(.2)
            remove_channel(qmp, "vhost-user-vsock", until)
        try:
            probe = subprocess.run(["adb", "-H", "127.0.0.1", "-P", "5037", "-s", started["serial"],
                                    "shell", "echo", partial], capture_output=True, text=True, timeout=5)
            require(probe.returncode != 0, "拔除 vsock 后 ADB shell 仍可执行命令")
        except subprocess.TimeoutExpired:
            pass
        require(cli("snapshot", "live-reconnect")["reconnected"], "外设未重连")
        require(cli("shell", "echo", partial) == partial, "新 ADB 会话校验失败")
        refusal = cli("snapshot", "live-restore", partial, success=False)
        require("名称不一致" in refusal, refusal)
        require(cli("device", "stop")["guest_shutdown"], "实例未正常关机")
        return dict(load_error=error, qmp=status, adb_after_failure=diag["adb"], forced_stop=stopped,
                    partial_restore_error=refusal, adb_echo=partial, guest_shutdown=True)
    finally:
        state = cli("device", "status")
        if state["host_running"] and not state["conflict"]:
            cli("device", "stop", "--force")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.run.resolve(strict=True)), ensure_ascii=False, indent=2))
