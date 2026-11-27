"""复核本机候选版本性能门槛。每次接受一个完整实验目录。"""
import argparse
import json
import math
from pathlib import Path
import sys


def read(path):
    report = json.loads(path.read_text())
    if report.get("ok") is not True:
        raise ValueError(f"{path} 未成功完成")
    return report


def percentile95(samples):
    if len(samples) != 100 or not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in samples):
        raise ValueError("每轮需要 100 个有效输入耗时")
    return sorted(samples)[94]


def evaluate(mode, directory):
    results = []
    def limit(metric, value, target, minimum=False):
        valid = isinstance(value, (int, float)) and math.isfinite(value)
        passed = valid and (value >= target if minimum else value <= target)
        results.append({"metric": metric, "value": value, "threshold": target, "passed": passed})

    if mode == "web-input":
        for kind in ("local", "https"):
            for idx in range(1, 4):
                name = f"{kind}{idx}"
                rounds = read(directory / (name + ".json"))["rounds"]
                if len(rounds) != 1:
                    raise ValueError(name + " 轮次不完整")
                limit(name + "_p95_ms", percentile95(rounds[0]["samples_ms"]), 220)
    elif mode == "mac-input":
        for kind in ("cocoa", "window"):
            for idx in range(1, 4):
                name = f"paired-{idx}-{kind}"
                report = read(directory / name / "result.json")
                if report["timeouts"] != 0:
                    raise ValueError(name + " 有超时")
                limit(name + "_p95_ms", percentile95(report["samples_ms"]), 150)
    elif mode in ("web-frames", "web-video"):
        for scene in (("video",) if mode == "web-video" else ("video", "3d")):
            rounds = read(directory / (scene + ".json"))["rounds"]
            if len(rounds) != 3:
                raise ValueError(scene + " 需要三个稳态样本")
            for idx, row in enumerate(rounds, 1):
                if row["elapsed_ms"] < 120000 or row["distinct_samples"] < 3 or row["after"]["framesDecoded"] <= row["before"]["framesDecoded"]:
                    raise ValueError(scene + " 缺少足够的连续解码或画面变化")
                limit(f"{scene}_{idx}_p95_ms", row["p95_ms"], 40)
    elif mode in ("mac-windows", "mac-visible"):
        report = read(directory / "result.json")
        phase = report["phases"]["three_scrolling"]
        if not phase or phase[-1]["seconds"] - phase[0]["seconds"] < 120 or report.get("warmup_seconds", 0) < 30:
            raise ValueError("三窗门槛需要 30 秒预热和 120 秒稳态采样")
        rates = report["scrcpy"]["three_scrolling"]
        if set(rates) != set(report["windows"]) or any("Physical size: 720x1280" != w["size"].strip()
                                                      for w in report["windows"].values()):
            raise ValueError("需要每窗 720 × 1280 的匹配数据")
        if len(rates) != 3:
            raise ValueError("需要三个同时滚动的应用窗口")
        for package, row in rates.items():
            counts = row["fps"]
            elapsed = phase[-1]["seconds"] - phase[0]["seconds"]
            if (len(counts) < math.floor(elapsed) - 1 or len(counts) > math.ceil(elapsed) + 1
                    or not all(type(v) is int and v >= 0 for v in counts)):
                raise ValueError(package + " 逐秒帧率记录不完整")
            limit(package + "_minimum_fps", min(counts), 30, minimum=True)
        if mode == "mac-visible":
            observed = report["capture"]["three_scrolling"]
            if set(observed) != set(rates):
                raise ValueError("缺少对应窗口的像素采样")
            for package, row in observed.items():
                counts = row["distinct_fps"]
                if (len(counts) < 120 or abs(len(counts) - elapsed) >= 1
                        or not all(type(v) is int and v >= 0 for v in counts)):
                    raise ValueError("需要至少 120 个完整的逐秒像素变化计数")
                limit(package + "_visible_minimum_fps", min(counts), 30, minimum=True)
    return {"ok": all(r["passed"] for r in results), "criteria": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("web-input", "mac-input", "web-frames", "web-video", "mac-windows", "mac-visible"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        result = evaluate(args.mode, args.directory)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["ok"] else 2)
