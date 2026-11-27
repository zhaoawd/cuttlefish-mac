"""采样指定 CVD 运行目录和网关的 Linux CPU 时间及驻留内存，输出 JSONL。"""
import argparse
import json
import os
from pathlib import Path
import time


def read_processes(run, gateway):
    rows = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            exe = (entry / "exe").resolve(strict=True)
            if exe != gateway and not (exe.is_relative_to(run / "bin") and exe.name in
                                       ("crosvm", "webRTC", "webrtc_operator")):
                continue
            stat = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            rows.append({"pid": int(entry.name), "name": exe.name, "start_ticks": int(stat[19]),
                         "cpu_ticks": int(stat[11]) + int(stat[12]), "rss_pages": int(stat[21])})
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return rows


def node_totals():
    ticks = [int(n) for n in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    memory = Path("/proc/meminfo").read_text().splitlines()
    available = next(int(line.split()[1]) for line in memory if line.startswith("MemAvailable:"))
    return {"cpu_ticks": sum(ticks), "idle_and_iowait_ticks": ticks[3] + ticks[4],
            "mem_available_kib": available}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("gateway", type=Path)
    parser.add_argument("--seconds", type=int, default=510)
    options = parser.parse_args()
    start = time.monotonic()
    run = options.run.resolve(strict=True)
    gateway = options.gateway.resolve(strict=True)
    try:
        while time.monotonic() - start <= options.seconds:
            print(json.dumps({"monotonic": time.monotonic(), "ticks_per_second": os.sysconf("SC_CLK_TCK"),
                              "page_bytes": os.sysconf("SC_PAGE_SIZE"), "node": node_totals(),
                              "rows": read_processes(run, gateway)}),
                  flush=True)
            time.sleep(5)
    except BrokenPipeError:
        os._exit(0)
