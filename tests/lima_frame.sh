#!/bin/bash
# 只在专用 Linux 测试节点设置 Android 变色页。
set -euo pipefail
serial=127.0.0.1:6520
guest(){ adb -s "$serial" shell "$@" </dev/null; }
[[ $(guest getprop sys.boot_completed) == 1 ]]
guest pm path dev.cuttlefish.cfctl.fixture | grep '^package:'
start_fixture(){
  guest input keyevent KEYCODE_WAKEUP
  guest wm dismiss-keyguard
  if guest dumpsys window | grep -E 'mDreamingLockscreen=true' >/dev/null; then
    guest input swipe 360 1100 360 200 300
  fi
  guest input keyevent KEYCODE_HOME
  guest am start -S -W -n dev.cuttlefish.cfctl.fixture/.FrameActivity --ez test_audio true --ez trace_input true
}
shade_blocks(){
  local dump
  dump=$(guest dumpsys input) || exit 2
  [[ $dump == *"DispatchEnabled: true"* ]] || { echo "输入分发未就绪" >&2; exit 2; }
  awk '/name=.* NotificationShade,/{if ($0 !~ /NOT_TOUCHABLE|NOT_VISIBLE/ && $0 ~ /touchableRegion=\[0,0\]\[720,1280\]/) found=1} END {exit !found}' <<< "$dump"
}
start_fixture
sleep 1
if shade_blocks; then
  echo "检测到 NotificationShade 覆盖整个测试显示器，重新唤醒 Android 虚拟屏幕"
  guest input keyevent KEYCODE_SLEEP
  sleep 1
  start_fixture
  sleep 1
fi
if shade_blocks; then echo "Android 系统窗口仍在拦截触摸" >&2; exit 1; fi
