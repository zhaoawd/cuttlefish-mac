#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
case $1 in multi|cluster) nums=(1 2);; idp) nums=(1);; *) exit 2;; esac
mode=$1
work=$(mktemp -d)
volume="$HOME/cf-validation.btrfs"
target="$HOME/cvd-qa"
run1="$target/web-crosvm-01"
run2="$target/web-crosvm-02"
policy=/sys/kernel/mm/transparent_hugepage/shmem_enabled
adb_was_absent=0
mount_attempted=0
loop_dev=""
restore=0
old_policy=""
staging=""
marker=""
marker_values=()
children=()
initial_vm=()
touched_vm=()
active_units=()
cleanup() {
  local result=$? pid
  trap - EXIT
  trap '' HUP INT TERM PIPE
  exec 3>&2 2>"$work/cleanup.stderr"
  set +e
  if (( ${#children[@]} )); then
    for pid in "${children[@]}"; do kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; done
  fi
  local num
  for num in "${!marker_values[@]}"; do
    if ! restore_instance "$num" ready ||
       ! instance_ctl "$num" shell sh -c \
         'if [ -f "$1" ] && [ "$(cat "$1")" = "$2" ]; then rm -f "$1"; fi' \
         sh "$marker" "${marker_values[$num]}" >&2; then
      echo "未能清理 linux-$num 的隔离标记: $marker" >&2
      result=1
    fi
  done
  if (( restore )); then restore_state || result=1; fi
  if (( adb_was_absent )); then
    listener=$(ss -Hltnp 'sport = :5037') || result=1
    if [[ $listener =~ pid=([0-9]+) ]]; then
      exe=/proc/${BASH_REMATCH[1]}/exe
      if [[ $exe -ef $run1/bin/adb || $exe -ef $run2/bin/adb ]]; then
        "$exe" -H 127.0.0.1 -P 5037 kill-server || result=1
      fi
    fi
  fi
  if [[ -n $old_policy ]]; then echo "$old_policy" | sudo tee "$policy" >/dev/null || result=1; fi
  if [[ -n $staging && -d $staging ]]; then rm -rf "$staging" || result=1; fi
  if (( mount_attempted )) && mountpoint -q "$target"; then
    local source loops
    if source=$(findmnt -rn --nofsroot -o SOURCE --mountpoint "$target") &&
       loops=$(sudo losetup -j "$volume" -n -O NAME) &&
       [[ -n $source ]] && grep -Fxq -- "$source" <<<"$loops"; then
      sudo umount "$target" || result=1
    else
      echo "无法确认挂载源，保留挂载: $target" >&2
      result=1
    fi
  fi
  if [[ -n $loop_dev ]]; then
    sudo losetup -d "$loop_dev" || result=1
  fi
  if (( restore && ${#active_units[@]} )); then
    systemctl --user start "${active_units[@]}" || result=1
  fi
  if (( result != 0 )); then
    for log in "$work"/*.log; do [[ ! -f $log ]] || tail -8 "$log" >&2; done
  fi
  cat "$work/cleanup.stderr" >&3 || :
  cd /
  rm -rf "$work"
  exit "$result"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 141' PIPE
# The host can discard its share as soon as its SSH client exits.
cp -R . "$work/fixture"
cd "$work/fixture"
source ./state.sh
if [[ ${2:-} == --ssh ]]; then
  # sshd can close the channel without signalling a non-PTY command.
  owner=$$
  (
    while IFS= read -t 30 -r line; do
      case $line in
        alive) ;;
        done) [[ $mode == idp ]] && { touch "$work/browser-finished"; exit 0; }; break ;;
        *) break ;;
      esac
    done
    kill -TERM "$owner"
  ) <&0 &
  children+=("$!")
  exec </dev/null
fi
if ! mountpoint -q "$target"; then
  mount_attempted=1
  loop_dev=$(sudo losetup --find --show --direct-io=on "$volume")
  sudo mount -o compress-force=zstd:1 "$loop_dev" "$target"
  sudo losetup -d "$loop_dev"
  loop_dev=""
fi
export CF_RUN="$run1" CF_RUN_1="$run1" CF_RUN_2="$run2" CF_LINUX_VM_MANAGER=crosvm CF_LINUX_ACCEL=kvm
listener=$(ss -Hltn 'sport = :5037')
if [[ -z $listener ]]; then adb_was_absent=1; fi
save_state "${nums[@]}"
restore=1
if (( ${#active_units[@]} )); then systemctl --user stop "${active_units[@]}"; fi
current_policy=$(sed -n 's/.*\[\([^]]*\)\].*/\1/p' "$policy")
if [[ $current_policy != force ]]; then
  [[ -n $current_policy ]]
  old_policy=$current_policy
  echo force | sudo tee "$policy" >/dev/null
fi
source "$mode.sh"
