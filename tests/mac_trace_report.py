"""按 Android 进程汇总窗口实验的 BLAST 和编码输入缓冲计数器。"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re

COUNTER = re.compile(r"tracing_mark_write: C\|(\d+)\|(QueuedBuffer - VRI\[FrameActivity\][^|]*|GraphicBufferSource)\|(\d+)\s*$")


def counters(report_dir):
    run = json.loads((report_dir / "result.json").read_text())
    if not run["ok"]:
        raise ValueError("窗口试验未完整结束")
    result = {}
    for phase, phase_cpu in run["android_cpu"].items():
        tracks = {}
        with (report_dir / (phase + "-trace.txt")).open() as trace:
            for line in trace:
                match = COUNTER.search(line)
                if not match:
                    continue
                pid, name, value = match.groups()
                key = (pid, name)
                value = int(value)
                row = tracks.setdefault(key, {"pid": pid, "counter": name,
                    "process": phase_cpu["before"].get(pid, {}).get("name"),
                    "events": 0, "minimum": value, "maximum": value})
                row["events"] += 1
                row["minimum"] = min(row["minimum"], value)
                row["maximum"] = max(row["maximum"], value)
        result[phase] = list(tracks.values())
    return result


# 同步 B/E 按线程嵌套。窗口边界处没有配对标记的区间不计入分位数。
SLICE = re.compile(r"-(\d+)\s+\( *[\d-]+\) +\[\d+\] +\S+ +(\d+\.\d+): tracing_mark_write: ([BE])(?:\|(\d+)(?:\|(.*))?)?$")
STAGES = {"drawLayers", "eglSwapBuffersWithDamageKHR", "QueueSubmit",
          "MediaCodec::dequeueOutputBuffer#native", "dequeueBuffer - LegacyVirtualDisplaySurface"}


def stage_times(directory):
    run = json.loads((directory / "result.json").read_text())
    if not run["ok"]:
        raise ValueError("窗口试验未完整结束")
    result = {}
    for phase, cpu in run["android_cpu"].items():
        stacks = defaultdict(list)
        durations = defaultdict(list)
        with (directory / (phase + "-trace.txt")).open() as trace:
            for line in trace:
                m = SLICE.search(line.rstrip())
                if not m:
                    continue
                tid, when, marker, pid, name = m.groups()
                if marker == "B":
                    stacks[tid].append((pid, name, float(when)))
                elif stacks[tid]:
                    pid, name, start = stacks[tid].pop()
                    if name in STAGES:
                        durations[pid, name].append((float(when) - start) * 1000)
        rows = []
        for (pid, name), values in sorted(durations.items()):
            values.sort()
            rows.append({"pid": pid, "process": cpu["before"].get(pid, {}).get("name"),
                         "stage": name, "count": len(values),
                         "p50_ms": round(values[math.ceil(.5 * len(values)) - 1], 3),
                         "p95_ms": round(values[math.ceil(.95 * len(values)) - 1], 3)})
        result[phase] = rows
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--stages", action="store_true", help="输出每个进程的同步阶段耗时")
    args = parser.parse_args()
    analyze = stage_times if args.stages else counters
    print(json.dumps(analyze(args.directory), ensure_ascii=False, indent=2))
