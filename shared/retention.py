"""预览或执行已关停网关的任务和诊断保留策略。"""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

REQUEST_ID = re.compile(r"[a-fA-F0-9-]{32,36}")
FINISHED = {"succeeded", "failed", "interrupted"}


def replace_record(path, record):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        try:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def maintain(run, job_days, diagnostic_days, apply=False, now=None):
    if not 0 < diagnostic_days <= job_days:
        raise ValueError("诊断保留天数须为正且不超过任务保留天数")
    now = now or datetime.now(timezone.utc)
    directory = run / ".cf-shared"
    with (directory / "gateway.lock").open("rb") as lock:
        if apply:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        planned = []
        for path in sorted(directory.glob("*.json")):
            if path.is_symlink() or not REQUEST_ID.fullmatch(path.stem):
                continue
            record = json.loads(path.read_text())
            if record.get("id") != path.stem or record.get("state") not in FINISHED:
                continue
            finished = datetime.fromisoformat(record["finished"].replace("Z", "+00:00"))
            age = now - finished
            diag = path.with_suffix(".diagnostic")
            expire_diag = age >= timedelta(days=diagnostic_days) and diag.is_file()
            expire_job = age >= timedelta(days=job_days)
            if expire_diag or expire_job:
                planned.append((path, expire_diag, expire_job))
        for path, expire_diag, expire_job in planned:
            if apply:
                if expire_diag:
                    path.with_suffix(".diagnostic").unlink()
                if expire_job:
                    # 仅保留请求标识，网关会拒绝使用相同标识再次执行操作。
                    replace_record(path, {"id": path.stem, "state": "expired"})
        if apply and planned:
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return {"applied": apply, "diagnostics": sum(d for _, d, _ in planned),
                "jobs": sum(j for _, _, j in planned), "request_ids": [p.stem for p, _, _ in planned]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--job-days", type=int, required=True)
    parser.add_argument("--diagnostic-days", type=int, required=True)
    parser.add_argument("--apply", action="store_true", help="执行清理，要求先关闭共享网关")
    args = parser.parse_args()
    print(json.dumps(maintain(args.run, args.job_days, args.diagnostic_days, args.apply), indent=2))
