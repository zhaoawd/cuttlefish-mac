"""运行数据目录解析：优先 CF_DATA_HOME，自动兼容已有 .local-cf，新环境默认落盘至系统用户数据目录。"""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def default_user_data_home(*, platform=None, env=None, home_dir=None):
    plat = sys.platform if platform is None else platform
    environ = os.environ if env is None else env
    user_home = Path.home() if home_dir is None else Path(home_dir)
    if plat == "darwin":
        return (user_home / "Library/Application Support/CuttlefishMac").resolve()
    xdg = environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (user_home / ".local/share")
    return (base / "cuttlefish-mac").resolve()


def legacy_data_home(root=None):
    base = ROOT if root is None else Path(root)
    return base / ".local-cf"


def data_home(*, root=None, platform=None, env=None, home_dir=None):
    environ = os.environ if env is None else env
    override = environ.get("CF_DATA_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    legacy = legacy_data_home(root)
    if legacy.exists() or legacy.is_symlink():
        return legacy.resolve()
    return default_user_data_home(platform=platform, env=environ, home_dir=home_dir)


def qemu_bin_dir(*, data_dir=None, root=None, env=None):
    environ = os.environ if env is None else env
    override = environ.get("QEMU_BINARY_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    base = data_home(root=root, env=environ) if data_dir is None else Path(data_dir)
    return base / "qemu-install/bin"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", choices=("data-home", "qemu-bin"))
    print(qemu_bin_dir().resolve() if parser.parse_args().path == "qemu-bin" else data_home())
