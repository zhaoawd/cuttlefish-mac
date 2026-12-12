"""Build and run a cf-qa acceptance case using the current checkout."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
SHARE = ROOT / ".local-cf/parity/share"
SSH_CONFIG = ROOT / ".local-cf/lima/cf-qa/ssh.config"


def stage(case, dest):
    for name in ("guest.sh", "state.sh", case + ".sh"):
        shutil.copyfile(ROOT / "tests/lima" / name, dest / name)
    for name in ("cfctl", "cf_paths", "cvd_host", "cvd_snapshot", "instance_store", "phone", "prepare_phone"):
        shutil.copyfile(ROOT / (name + ".py"), dest / (name + ".py"))
    (dest / "shared").mkdir()
    shutil.copyfile(ROOT / "shared/node_report.py", dest / "shared/node_report.py")
    binaries = {"cf-shared": "."}
    if case == "cluster":
        binaries["cf-cluster"] = "./cmd/cf-cluster"
    if case == "idp":
        binaries["cf-idp-proxy"] = "./cmd/cf-idp-proxy"
        shutil.copyfile(ROOT / "tests/lima/mock_oidc_idp.py", dest / "mock_oidc_idp.py")
    for name, package in binaries.items():
        subprocess.run(["go", "build", "-o", dest / name, package], cwd=ROOT / "shared",
                       env=dict(os.environ, CGO_ENABLED="0", GOOS="linux", GOARCH="arm64"), check=True)


def run_browser(report):
    if shutil.which("node") and subprocess.run(
        ["node", "-e", "require.resolve('playwright')"], cwd=ROOT / "tests",
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0:
        cli = ["node", ROOT / "tests/shared_idp.cjs"]
    else:
        cli = [os.environ.get("CF_PLAYWRIGHT_PYTHON", "/usr/bin/python3"), ROOT / "tests/shared_idp_browser.py"]
    subprocess.run([*cli, "http://127.0.0.1:8943", "idp-revoke-secret-01", report], check=True)


@contextmanager
def keepalive(channel):
    # A disconnected TCP forward may keep sshd's stdin open after the client dies.
    stopped = threading.Event()
    fd = channel.fileno()
    os.set_blocking(fd, False)

    def send():
        while not stopped.is_set():
            try:
                os.write(fd, b"alive\n")
            except BlockingIOError:
                pass
            except BrokenPipeError:
                return
            stopped.wait(5)

    thread = threading.Thread(target=send)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def run_guest(case, dest, report):
    # A dedicated SSH connection owns its forwards and the guest heartbeat channel.
    ssh = ["ssh", "-T", "-F", str(SSH_CONFIG), "-o", "ControlPath=none", "-o", "ControlMaster=no"]
    if case == "idp":
        ssh += ["-o", "ExitOnForwardFailure=yes"]
        for port in (8943, 8910, 18991):
            ssh += ["-L", f"127.0.0.1:{port}:127.0.0.1:{port}"]
    ssh += ["lima-cf-qa", "flock", "-n", "-o", "cf-qa-acceptance.lock", "bash",
            f"/mnt/parity/{dest.name}/guest.sh", case, "--ssh"]
    if case != "idp":
        with report.open("xb") as out:
            with subprocess.Popen(ssh, stdin=subprocess.PIPE, stdout=out) as guest:
                try:
                    with keepalive(guest.stdin):
                        status = guest.wait()
                finally:
                    guest.stdin.close()
                if status:
                    raise subprocess.CalledProcessError(status, ssh)
        return
    with subprocess.Popen(ssh, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as guest:
        try:
            with keepalive(guest.stdin):
                readable, _, _ = select.select([guest.stdout], [], [], 700)
                if not readable or guest.stdout.readline().strip() != b"ready":
                    raise RuntimeError("IdP test gateway did not become ready")
                try:
                    run_browser(report)
                finally:
                    # EOF without "done" tells the guest to abort with TERM,
                    # which would mask a browser failure even after clean teardown.
                    try:
                        os.write(guest.stdin.fileno(), b"done\n")
                    except (BrokenPipeError, BlockingIOError):
                        pass  # Closing stdin and checking SSH status below still applies.
        finally:
            guest.stdin.close()
            if guest.wait() != 0:
                raise RuntimeError("IdP guest setup or cleanup failed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=("multi", "cluster", "idp"))
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    report = args.report.absolute()
    if report.exists():
        raise FileExistsError(report)
    report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cf-check-", dir=SHARE) as directory, \
         tempfile.TemporaryDirectory(dir=report.parent) as tmp:
        dest = Path(directory)
        stage(args.case, dest)
        result = Path(tmp) / "result.json"
        run_guest(args.case, dest, result)
        if json.loads(result.read_text()).get("ok") is not True:
            raise ValueError("验收报告未通过")
        os.link(result, report)
    print(report.read_text(), end="")


if __name__ == "__main__":
    main()
