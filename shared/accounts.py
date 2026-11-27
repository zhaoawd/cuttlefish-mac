"""在新的私有目录生成共享服务的本地测试账号。"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets


def create(directory, entries):
    accounts = []
    names = set()
    for entry in entries:
        name, separator, role = entry.partition("=")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name) or name in names or not separator or role not in ("user", "admin"):
            raise ValueError("账号使用 name=user 或 name=admin，名称须唯一")
        names.add(name)
        token = secrets.token_urlsafe(32)
        accounts.append((name, role, token))
    directory.mkdir(mode=0o700, exist_ok=False)
    public = []
    for name, role, token in accounts:
        (directory / (name + ".token")).write_text(token + "\n")
        (directory / (name + ".token")).chmod(0o600)
        public.append(dict(Name=name, Role=role, SHA256=hashlib.sha256(token.encode()).hexdigest()))
    (directory / "accounts.json").write_text(json.dumps(public, indent=2) + "\n")
    return directory / "accounts.json"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_directory", type=Path)
    parser.add_argument("accounts", nargs="+")
    args = parser.parse_args()
    print(create(args.new_directory, args.accounts))
