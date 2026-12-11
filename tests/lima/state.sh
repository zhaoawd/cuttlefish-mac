# Guest lifecycle for tests sharing the cf-qa CVD data volume.
instance_ctl() {
  local num=$1 dir=$run1
  shift
  if [[ $num == 2 ]]; then dir=$run2; fi
  PATH="$dir/bin:$run1/bin:$PATH" python3 -B cfctl.py --json --timeout "${cvd_timeout:-600}" --device "linux-$num" "$@"
}

cvd() {
  local num=$1
  shift
  case $1 in start|stop) touched_vm[$num]=1;; esac
  instance_ctl "$num" device "$@"
}

vm_state() {
  local info
  info=$(cvd "$1" status) || return 1
  python3 -c 'import json,sys
s=json.load(sys.stdin)["result"]
if s["conflict"]: sys.exit("CVD ownership conflict")
print("ready" if s["boot_completed"] else "partial" if s["host_running"] else "off")' <<<"$info"
}

save_state() {
  local num unit state
  for num in "$@"; do
    initial_vm[$num]=$(vm_state "$num") || return 1
    if [[ ${initial_vm[$num]} == partial ]]; then
      echo "实例尚未就绪，无法记录稳定的初始状态: linux-$num" >&2
      return 1
    fi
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

restore_instance() {
  local num=$1 want=${2:-${initial_vm[$1]}} current
  current=$(vm_state "$num") || return 1
  if [[ $current == partial ]]; then
    [[ ${touched_vm[$num]:-0} == 1 ]] || return 1
    # Allow an in-progress boot to finish before considering forced shutdown.
    cvd_timeout=20 cvd "$num" wait >/dev/null 2>&1 || :
    current=$(vm_state "$num") || return 1
    if [[ $current == partial ]]; then
      cvd "$num" stop --force >&2 || return 1
      current=$(vm_state "$num") || return 1
      [[ $current == off ]] || return 1
    fi
  fi
  if [[ $current != "$want" ]]; then
    if [[ $want == ready ]]; then cvd "$num" start >&2 || return 1
    else cvd "$num" stop >&2 || return 1
    fi
    current=$(vm_state "$num") || return 1
  fi
  [[ $current == "$want" ]]
}

restore_state() {
  local num result=0
  for num in "${!initial_vm[@]}"; do
    if ! restore_instance "$num"; then
      echo "未能恢复 linux-$num 的初始状态 ${initial_vm[$num]}" >&2
      result=1
    fi
  done
  return "$result"
}
