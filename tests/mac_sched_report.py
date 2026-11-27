"""从同一 Android atrace 汇总三个窗口的线程运行、可运行等待及阻塞时间。"""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re

EVENT = re.compile(r"^\s*.+?-(\d+)\s+\(\s*(\d+|-----+)\)\s+\[\d+\]\s+\S+\s+(\d+\.\d+): (\w+): (.*)")
SWITCH = re.compile(r".*?prev_pid=(\d+) .*?prev_state=(\S+) ==> .*?next_pid=(\d+)")
WAKE = re.compile(r".*? pid=(\d+) ")
STAGES = {"drawLayers", "QueueSubmit", "eglSwapBuffersWithDamageKHR", "MediaCodec::dequeueOutputBuffer#native"}
STATES = ("running", "runnable", "blocked")


def summarize(trace, names):
    clocks = {}
    state = {}
    totals = defaultdict(lambda: [0., 0., 0.])
    owners = {}
    switches = Counter()
    outputs = Counter()
    forks = Counter()
    stacks = defaultdict(list)
    stages = defaultdict(list)
    lo = hi = None

    def advance(tid, ts):
        if tid in state:
            totals[tid][state[tid]] += ts - clocks[tid]
        clocks[tid] = ts

    for line in trace:
        if "LOST EVENTS" in line:
            raise ValueError("调度跟踪中存在丢失事件")
        event = EVENT.match(line)
        if not event:
            continue
        tid, pid, timestamp, kind, fields = event.groups()
        ts = float(timestamp)
        if lo is None:
            lo = ts
        hi = ts
        if pid.isdecimal():
            owners[tid] = pid
        if kind == "sched_switch":
            prev, flag, nxt = SWITCH.match(fields).groups()
            if prev != "0":
                advance(prev, ts)
                switches[prev] += 1
                state[prev] = 1 if flag.startswith("R") else 2
            if nxt != "0":
                advance(nxt, ts)
                state[nxt] = 0
        elif kind in ("sched_wakeup", "sched_wakeup_new"):
            target = WAKE.match(fields).group(1)
            if state.get(target) != 0:
                advance(target, ts)
                state[target] = 1
        elif kind == "task_newtask":
            forks[pid] += 1
        elif kind == "tracing_mark_write":
            marker = fields.split("|", 2)
            if len(marker) == 3 and marker[0] == "B":
                label = marker[2]
                if label.startswith("CCodecBufferChannel::onWorkDone(") and "@ts=" in label:
                    outputs[pid] += 1
                if label.startswith("DrawFrames "):
                    label = "DrawFrames"
                if label in STAGES or label == "DrawFrames":
                    advance(tid, ts)
                    stacks[tid].append((label, ts, totals[tid].copy(), tid in state))
                else:
                    stacks[tid].append(None)
            elif marker[0] == "E" and stacks[tid]:
                entry = stacks[tid].pop()
                if entry and entry[3]:
                    advance(tid, ts)
                    label, begin, initial, _ = entry
                    stages[pid, label].append([(ts-begin)*1000] +
                                              [(a-b)*1000 for a, b in zip(totals[tid], initial)])
    if not outputs or not switches or hi <= lo:
        raise ValueError("缺少编码输出或调度记录")
    # 不外推线程在最后一个事件后的状态，各 vCPU 停止记录的时刻可能不同。
    process = defaultdict(Counter)
    for tid, counts in totals.items():
        pid = owners.get(tid)
        if pid not in names:
            continue
        row = process[pid]
        row["running_cpu_ms"] += counts[0]*1000
        row["runnable_thread_ms"] += counts[1]*1000
        row["switch_out"] += switches[tid]
    result = []
    for (pid, label), rows in sorted(stages.items()):
        if pid not in names:
            continue
        entry = {"pid": pid, "process": names[pid], "stage": label, "count": len(rows)}
        for name, column in zip(("wall", *STATES), zip(*rows)):
            ordered = sorted(column)
            entry[name+"_p95_ms"] = round(ordered[math.ceil(.95*len(ordered))-1], 3)
        result.append(entry)
    processes = {}
    for pid, row in process.items():
        processes[pid] = {"name": names[pid], **{k: round(v, 2) for k, v in row.items()},
                          "new_tasks": forks[pid], "encoded_outputs": outputs[pid]}
    return {"seconds": hi - lo, "processes": processes, "stages": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    run = json.loads((args.directory / "result.json").read_text())
    if not run["ok"]:
        parser.error("三窗试验未完整结束")
    cpu = run["android_cpu"]["three_scrolling"]["before"]
    with (args.directory / "three-sched.txt").open() as trace:
        print(json.dumps(summarize(trace, {pid: row["name"] for pid, row in cpu.items()}), indent=2))
