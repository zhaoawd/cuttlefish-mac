"""测量同一 Mac Android 实例的一窗、三窗、单动两静及最小化负载。"""
import argparse
import math
from contextlib import ExitStack
import re
import statistics
import subprocess
import time
from pathlib import Path

from mac_windows import PEER, display_for, wait, wake_guest, window_process
from parity import PACKAGE, digest, guest, require, write_json
from cfctl import Device, LOCAL_ADB
from desktop_windows import window_helper


def guest_cpu(device, packages):
    selected = {}
    for line in device.shell("ps", "-A", "-o", "PID,NAME,TIME,ARGS").splitlines()[1:]:
        fields = line.split(None, 3)
        if len(fields) != 4:
            continue
        pid, name, elapsed, args = fields
        if name == "app_process" and "com.genymobile.scrcpy.Server" in args:
            name = "scrcpy-server"
        elif name not in packages and name not in {"surfaceflinger", "media.swcodec"}:
            continue
        if re.fullmatch(r"\d+:\d{2}:\d{2}", elapsed):
            hour, minute, second = map(int, elapsed.split(":"))
            selected[pid] = {"name": name, "cpu_seconds": hour*3600 + minute*60 + second}
    return selected


def run(args):
    d = Device(args.device, 1800)
    wake_guest(args.device)
    report = dict(ok=False, device=args.device, phases={}, windows={})
    report["warmup_seconds"] = args.warmup
    report["capture_limit_fps"] = args.max_fps
    report["requested_video_codec"] = args.video_codec
    report["online_cpus"] = d.shell("cat", "/sys/devices/system/cpu/online")
    report["fingerprint"] = d.shell("getprop","ro.build.fingerprint")
    packages = {PACKAGE:"v1.apk", PEER:"peer.apk", "dev.cuttlefish.cfctl.windowthird":"third.apk"}
    available = set(guest(d.name,"app","list"))
    require(all("package:"+p not in available for p in packages),"负载测试包已存在")
    args.out.mkdir(mode=0o700)
    observers = {}
    def stop_capture(process):
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)

    pids = {"qemu": int((d.directory/"qemu.pid").read_text())}
    command = subprocess.check_output(["ps", "-ww", "-p", str(pids["qemu"]), "-o", "command="], text=True)
    display = re.search(r"(?:^| )-display (\S+)", command)
    if display:
        report["qemu_display"] = display.group(1)
    encoder_clients = set()

    def record_resources(phase):
        server_ids = {pid for pid, row in guest_cpu(d, packages).items() if row["name"] == "scrcpy-server"}
        dump = d.shell("dumpsys", "media.resource_manager")
        (args.out / (phase + "-codecs.txt")).write_text(dump)
        active = dump.partition("  Processes:")[2].partition("  Process Pid override:")[0]
        blocks = re.split(r"(?m)^\s*Pid:\s*(\d+)\s*$", active)
        video_ids = {pid for pid, block in zip(blocks[1::2], blocks[2::2]) if "video-codec" in block}
        if phase == "before":
            require(not server_ids, "需要没有现存 scrcpy 会话的专用实例")
        elif phase == "after":
            require(not (encoder_clients & (server_ids | video_ids)), "关闭后仍有测试编码器或服务进程")
        else:
            encoder_clients.update(server_ids & video_ids)
            require(len(server_ids & video_ids) == len(report["windows"]), "未核实每个窗口的活动编码器")
        report.setdefault("resources", {})[phase] = {"scrcpy_pids": sorted(server_ids),
                                                     "video_codec_pids": sorted(video_ids)}
        surface = d.shell("dumpsys", "SurfaceFlinger")
        (args.out / (phase + "-surface.txt")).write_text(surface)
        if phase not in ("before", "after"):
            trace = d.shell("atrace", "-t", "3", "-b", "8192", "gfx", "view", "video")
            (args.out / (phase + "-trace.txt")).write_text(trace)

    def mode(pkg, active):
        did = report["windows"][pkg]["display"]
        output = d.shell("am","start","-S","-W","--display",str(did),"-n",pkg+"/"+PACKAGE+".FrameActivity",
                         "--activity-clear-top","--es","mode","scroll" if active else "static")
        require("Status: ok" in output,output)

    def guest_frames():
        counts = {}
        for pkg in report["windows"]:
            text = d.shell("dumpsys", "gfxinfo", pkg)
            match = re.search(r"(?m)^Total frames rendered:\s*(\d+)", text)
            if match:
                counts[pkg] = int(match.group(1))
        return counts

    def sample(name):
        if args.three_only and name != "three_scrolling":
            return
        time.sleep(args.warmup)
        if args.trace_resources:
            record_resources(name)
        cpu_before = guest_cpu(d, packages)
        before = guest_frames()
        offsets = {pkg: file.stat().st_size for pkg,(file,_) in observers.items()}
        fps_logs = {pkg: args.out / (pkg + ".log") for pkg in report["windows"]}
        log_offsets = {pkg: file.stat().st_size for pkg, file in fps_logs.items()}
        start = time.monotonic()
        if args.distinct:
            capture_start = time.clock_gettime(time.CLOCK_UPTIME_RAW)
        samples = []
        profiled = False
        while True:
            elapsed = time.monotonic()-start
            raw = subprocess.check_output(["ps","-p",",".join(map(str,pids.values())),
                                           "-o","pid=,%cpu=,rss="], text=True)
            by_pid = {int(pid):{"cpu_percent":float(cpu),"rss_kib":int(rss)}
                      for pid,cpu,rss in (line.split() for line in raw.splitlines())}
            samples.append({"seconds":round(elapsed,3),"processes":{k:by_pid[v] for k,v in pids.items()}})
            if args.host_threads:
                listing = subprocess.check_output(["ps", "-M", "-p", str(pids["qemu"])], text=True)
                # ps -M 的第一条是主线程。其余行从 PID、%CPU、STAT、PRI 开始。
                busy = []
                for line in listing.splitlines()[2:]:
                    fields = line.split()
                    if len(fields) >= 4 and fields[0] == str(pids["qemu"]):
                        busy.append({"cpu_percent": float(fields[1]), "priority": fields[3]})
                samples[-1]["qemu_busy_threads"] = sorted(busy, key=lambda t: -t["cpu_percent"])[:4]
            if args.sched_trace and not profiled and name == "three_scrolling" and 5 <= elapsed < args.seconds:
                starts = {pkg: file.stat().st_size for pkg, file in fps_logs.items()}
                trace_start = time.monotonic()
                with (args.out / "three-sched.txt").open("wb") as stream:
                    subprocess.run([*LOCAL_ADB, "-s", d.serial, "exec-out", "atrace", "-t", "3", "-b",
                                    "16384", "gfx", "view", "video", "sched"], stdout=stream, check=True, timeout=45)
                trace_end = time.monotonic()
                nearby = {}
                for pkg, file in fps_logs.items():
                    with file.open("rb") as stream:
                        stream.seek(starts[pkg])
                        nearby[pkg] = [int(v) for v in re.findall(rb"INFO: (\d+) fps", stream.read())]
                report["sched_trace"] = {"start_seconds": trace_start - start, "end_seconds": trace_end - start,
                                         "host_fps_during_capture_and_transfer": nearby}
                profiled = True
            if elapsed >= args.seconds:
                break
            time.sleep(max(0, min(5, start + args.seconds - time.monotonic())))
        report["phases"][name] = samples
        rates = {}
        for pkg, file in fps_logs.items():
            with file.open("rb") as stream:
                stream.seek(log_offsets[pkg])
                periods = re.findall(rb"INFO: (\d+) fps(?: \(\+(\d+) frames? skipped\))?", stream.read())
                counts = [int(value) for value, _ in periods]
            rates[pkg] = {"reports": len(counts), "median_fps": statistics.median(counts) if counts else None,
                          "fps": counts, "skipped": [int(skipped or 0) for _, skipped in periods]}
        report.setdefault("scrcpy", {})[name] = rates
        for pkg, (file, proc) in observers.items():
            require(proc.poll() is None, "窗口捕获进程已退出")
            with file.open("rb") as f:
                f.seek(offsets[pkg])
                pts = [float(line) for line in f if line.strip()]
            intervals = sorted((b-a)*1000 for a,b in zip(pts,pts[1:]) if b>a)
            row = {"presented_frames":len(pts), "observed_fps":len(pts)/(time.monotonic()-start),
                   "interval_p95_ms":intervals[math.ceil(.95*len(intervals))-1] if intervals else None}
            if args.distinct:
                per_second = [0] * args.seconds
                for timestamp in pts:
                    index = math.floor(timestamp - capture_start)
                    if 0 <= index < args.seconds:
                        per_second[index] += 1
                row["distinct_fps"] = per_second
                row["interval_max_ms"] = max(intervals, default=None)
                row["interval_p99_ms"] = intervals[math.ceil(.99 * len(intervals)) - 1] if intervals else None
            report.setdefault("capture",{}).setdefault(name,{})[pkg]=row
        after = guest_frames()
        report.setdefault("android_cpu", {})[name] = {"before": cpu_before, "after": guest_cpu(d, packages)}
        report.setdefault("android_frames", {})[name] = {
            pkg: after[pkg] - count for pkg, count in before.items() if pkg in after and after[pkg] >= count
        }
        write_json(args.out/"result.json",report)

    def qemu_sample():
        cpu, rss = subprocess.check_output(["ps", "-p", str(pids["qemu"]), "-o", "%cpu=,rss="],
                                           text=True).split()
        return {"cpu_percent": float(cpu), "rss_kib": int(rss)}

    report["before_windows"] = qemu_sample()
    try:
        if args.trace_resources:
            record_resources("before")
        with ExitStack() as stack:
            for index, (pkg,filename) in enumerate(packages.items()):
                apk=args.apks/filename
                guest(d.name,"app","install",apk)
                stack.callback(guest,d.name,"app","uninstall",pkg)
                proc=stack.enter_context(window_process(d.name,pkg,args.out/(pkg+".log"),fps=True,size=args.size,
                                                        max_fps=args.max_fps,video_codec=args.video_codec,
                                                        placement=("left", "center", "right")[index] if args.spread else None))
                did=wait(lambda:display_for(d.shell("dumpsys","activity","activities"),pkg),
                         "应用未取得次显示器")
                pid=int(subprocess.check_output(["pgrep","-P",str(proc.pid),"-x","scrcpy"],text=True).strip())
                pids[pkg]=pid
                report["windows"][pkg]={"display":did,"size":d.shell("wm","size","-d",str(did)),
                                        "apk_sha256":digest(apk)}
                client_argv = d.run(["ps", "-ww", "-p", str(pid), "-o", "command="])
                report["windows"][pkg]["requested_position"] = {
                    axis: int(value) for axis, value in re.findall(r"--window-([xy])=(-?\d+)", client_argv)
                }
                if args.observer:
                    path = args.out/(pkg+"-pts.txt")
                    stream = stack.enter_context(path.open("wb"))
                    capture = subprocess.Popen([args.observer,str(pid),d.name+" · "+pkg,
                                                "--distinct" if args.distinct else "--cadence"],stdout=stream)
                    stack.callback(stop_capture,capture)
                    observers[pkg]=(path,capture)
                mode(pkg,pkg==PACKAGE)
                if pkg==PACKAGE:
                    sample("single_scrolling")
            sample("one_scrolling_two_static")
            for pkg in packages:
                mode(pkg,True)
            sample("three_scrolling")
            if not args.three_only:
                for pkg in packages:
                    pid = str(pids[pkg])
                    title = d.name + " · " + pkg
                    def minimize():
                        trial = subprocess.run([args.action_tool, pid, title, "minimize"], capture_output=True)
                        if trial.returncode == 0:
                            return True
                        subprocess.run([window_helper(), pid, "focus", title], capture_output=True, timeout=5)
                        return False
                    wait(minimize, "未找到可最小化的测试窗口 " + pkg, timeout=12)
                sample("three_minimized")
            for _, capture in observers.values():
                stop_capture(capture)
            for pkg in packages:
                guest(d.name,"window","close",pkg)
        ids = {v["display"] for v in report["windows"].values()}
        def released():
            current = {int(v) for v in re.findall(r"(?m)^\s*Display (\d+):",d.shell("dumpsys","display"))}
            return bool(current) and not ids.intersection(current)
        wait(released,"次显示器未释放")
        report["released_displays"] = sorted(ids)
        for pkg, window in report["windows"].items():
            log = (args.out / (pkg + ".log")).read_text(errors="replace")
            encoder = re.search(r"Using video encoder: '([^']+)'", log)
            if encoder:
                window["encoder"] = encoder.group(1)
        if args.trace_resources:
            record_resources("after")
        report["after_close"] = qemu_sample()
        report["ok"]=True
    except Exception as e:
        report["error"]=str(e)
        raise
    finally:
        write_json(args.out/"result.json",report)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--device",required=True)
    for opt in ("apks","out","action-tool"):
        p.add_argument("--"+opt,type=Path,required=True)
    p.add_argument("--observer",type=Path,help="ScreenCaptureKit 时间戳采集程序")
    p.add_argument("--distinct", action="store_true", help="逐秒统计窗口中央发生像素变化的完整帧")
    p.add_argument("--max-fps", type=int, help="本轮逐窗口的捕获帧率上限")
    p.add_argument("--video-codec", choices=("h264", "vp8"))
    p.add_argument("--three-only", action="store_true", help="仅测三窗同时滚动并验证关闭")
    p.add_argument("--sched-trace", action="store_true", help="在三窗采样期记录三秒 Android 图形和线程调度事件")
    p.add_argument("--host-threads", action="store_true", help="采样 QEMU 中 CPU 占用最高的四个辅助线程的宿主优先级")
    p.add_argument("--spread", action="store_true", help="分开放置三个窗口，保持 Android 分辨率")
    p.add_argument("--trace-resources",action="store_true",help="保存显示与编码资源状态及三秒 Android 图形跟踪")
    p.add_argument("--size", default="720x1280", help="每个应用虚拟显示器的初始像素尺寸")
    p.add_argument("--warmup",type=int,default=30)
    p.add_argument("--seconds",type=int,default=120)
    a=p.parse_args()
    if a.seconds<1 or a.warmup<0:
        p.error("采样时长须为正，预热时长须非负")
    if a.distinct and not a.observer:
        p.error("--distinct 需要 --observer")
    run(a)
