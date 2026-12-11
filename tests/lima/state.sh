# Guest lifecycle for tests sharing the cf-qa CVD data volume.
cvd() {
  local num=$1 dir=$run1
  shift
  if [[ $num == 2 ]]; then dir=$run2; fi
  PATH="$dir/bin:$PATH" python3 -B cfctl.py --json --timeout 600 --device "linux-$num" device "$@"
}

running() {
  local info
  info=$(cvd "$1" status) || return 1
  python3 -c 'import json,sys
s=json.load(sys.stdin)["result"]
if s["conflict"]: sys.exit("CVD ownership conflict")
print(int(s["host_running"]))' <<<"$info"
}

save_state() {
  local num unit state
  for num in "$@"; do
    initial_vm[$num]=$(running "$num") || return 1
  done
  for unit in cf-shared.service cf-node-report.timer; do
    state=$(systemctl --user show --property=ActiveState --value "$unit") || return 1
    case $state in
      active) active_units+=("$unit");;
      inactive|failed) ;;
      *) echo "服务正在切换状态: $unit $state" >&2; return 1;;
    esac
  done
}

restore_state() {
  local num current result=0
  for num in "${!initial_vm[@]}"; do
    current=$(running "$num") || { result=1; continue; }
    if [[ $current != "${initial_vm[$num]}" ]]; then
      if [[ ${initial_vm[$num]} == 1 ]]; then cvd "$num" start >&2 || result=1
      else cvd "$num" stop >&2 || result=1
      fi
    fi
  done
  return "$result"
}
