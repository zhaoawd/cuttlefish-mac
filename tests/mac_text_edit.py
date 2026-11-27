"""验证按窗口编辑 Unicode、取消及输入框内容。使用专用实例和两个仓库测试包。"""
import argparse
import base64
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

from mac_windows import display_for, wait, wake_guest, window_process
from parity import PACKAGE, ROOT, guest, require


def main(args):
    wake_guest(args.device)
    packages = [PACKAGE, "dev.cuttlefish.cfctl.text"]
    installed = set(guest(args.device,"app","list"))
    require(all("package:"+p not in installed for p in packages),"请使用未安装测试包的专用实例")
    args.out.mkdir(mode=0o700, exist_ok=False)
    own = []

    def shell(*cmd):
        return guest(args.device,"shell",*cmd)

    def dialog(action):
        proc = subprocess.Popen([sys.executable,"-B",ROOT/"cfctl.py","--json","--device",args.device,
                                 "window","edit",PACKAGE], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True,start_new_session=True)
        try:
            def press():
                if proc.poll() is not None:
                    raise RuntimeError("编辑框提前退出 " + str(proc.communicate()))
                children = subprocess.run(["pgrep","-P",str(proc.pid)],text=True,capture_output=True)
                for pid in children.stdout.split():
                    cmd = subprocess.run(["ps","-p",pid,"-o","command="],text=True,capture_output=True)
                    if "/windowctl-" in cmd.stdout and cmd.stdout.strip().endswith(" edit"):
                        if subprocess.run([args.action_tool,pid,"编辑 Android 输入框",action]).returncode == 0:
                            return True
                return False
            wait(press,"未能操作 Mac 文本编辑框",timeout=25)
            stdout,stderr = proc.communicate(timeout=20)
            if proc.returncode:
                observed = shell("am","instrument","-w","-r","-e","pkg",PACKAGE,"-e","display",str(did),
                                 "-e","operation","read","dev.cuttlefish.cfctl.text/.SetText")
                (args.out / "fixture-after-failure.log").write_text(observed)
            require(proc.returncode==0,stdout+stderr)
            return json.loads(stdout)["result"]
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid,signal.SIGTERM)
                proc.wait(timeout=10)

    try:
        for pkg,apk in zip(packages,[args.apk,args.helper]):
            guest(args.device,"app","install",apk)
            own.append(pkg)
        with window_process(args.device,PACKAGE,args.out/"window.log"):
            did=wait(lambda: display_for(shell("dumpsys","activity","activities"),PACKAGE),"缺少次显示器")
            # 测试 Activity 的 EditText 在布局完成后响应 ACTION_FOCUS。
            shell("am","start","-S","-W","--display",str(did),"-n",PACKAGE+"/.Main","--ez","focus_input","true")
            def read_field():
                output = shell("am","instrument","-w","-r","-e","pkg",PACKAGE,"-e","display",str(did),
                               "-e","operation","read","dev.cuttlefish.cfctl.text/.SetText")
                key = "INSTRUMENTATION_RESULT: original="
                for line in output.splitlines():
                    if line.startswith(key):
                        return base64.b64decode(line[len(key):]).decode()
                raise RuntimeError("无法读回目标输入框")

            composition = {}
            if args.pinyin:
                require(dialog("ime-confirm")["submitted"],"选词提交失败")
                value=read_field()
                require(any("\u3400" <= char <= "\u9fff" for char in value),"当前输入方式未产生汉字")
                require(not dialog("ime-cancel")["submitted"] and read_field()==value,"取消组合后原值改变")
                composition={"pinyin_result":value,"composition_cancel_preserved":True}
            result=dialog("submit-unicode")
            require(result["submitted"] and result["display"]==did,"提交未到达目标显示器")
            cancel=dialog("cancel-unicode")
            require(not cancel["submitted"],"取消未生效")
            require(read_field()=="窗口中文🙂","目标输入内容不符")
            (args.out/"result.json").write_text(json.dumps({"ok":True,"display":did,"unicode":"窗口中文🙂",
                                                       "cancel_preserved":True,**composition},ensure_ascii=False)+"\n")
            guest(args.device,"window","close",PACKAGE)
    finally:
        for pkg in reversed(own):
            guest(args.device,"app","uninstall",pkg)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--device",required=True)
    p.add_argument("--pinyin",action="store_true",help="当前 Mac 输入法已启用拼音时检验实际选词及取消")
    for name in ("apk","helper","action-tool","out"):
        p.add_argument("--"+name,type=Path,required=True)
    main(p.parse_args())
