#!/bin/bash
# Ensure both instances are online (reuses running VMs if already started).
PATH="$run1/bin:$PATH" python3 -B cfctl.py --json --timeout 600 --device linux-1 device start >/dev/null
PATH="$run2/bin:$PATH" python3 -B cfctl.py --json --timeout 600 --device linux-2 device start >/dev/null

export CF_CLUSTER_NODE_TOKEN="cluster-node-secret-01"
export CF_CLUSTER_CLIENT_TOKEN="cluster-client-secret-01"

"$PWD/cf-cluster" -bind 127.0.0.1:8780 -heartbeat-ttl 2s -max-per-host 1 -min-free-gib 2 >"$work/cf-cluster.log" 2>&1 &
cluster_pid=$!
children+=("$cluster_pid")

PATH="$run1/bin:$PATH" "$PWD/cf-shared" -run "$run1" -cfctl "$PWD/cfctl.py" \
  -accounts /mnt/parity/web-accounts.json -port 8790 -media-port 8791 \
  -cluster-url http://127.0.0.1:8780 -node-id host-a -public-url http://127.0.0.1:8790 \
  -heartbeat-interval 500ms >"$work/cluster-gw1.log" 2>&1 &
gw1_pid=$!
children+=("$gw1_pid")

PATH="$run2/bin:$PATH" "$PWD/cf-shared" -run "$run2" -cfctl "$PWD/cfctl.py" \
  -accounts /mnt/parity/web-accounts.json -port 8890 -media-port 8891 \
  -cluster-url http://127.0.0.1:8780 -node-id host-b -public-url http://127.0.0.1:8890 \
  -heartbeat-interval 500ms >"$work/cluster-gw2.log" 2>&1 &
gw2_pid=$!
children+=("$gw2_pid")

python3 - "$gw1_pid" "$gw2_pid" <<'PY'
import json, os, signal, time, urllib.error, urllib.request, sys

gateway_pids = dict(zip(("host-a", "host-b"), map(int, sys.argv[1:])))
base = "http://127.0.0.1:8780"
tok = os.environ["CF_CLUSTER_CLIENT_TOKEN"]

def api(method, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {tok}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode())

# Wait for both host-a/linux-1 and host-b/linux-2 to report ready
deadline = time.monotonic() + 20
while True:
    try:
        code, snap = api("GET", "/api/cluster/status")
        if code == 200 and snap["cluster"]["ready_slots"] == 2:
            break
    except OSError:
        pass
    if time.monotonic() >= deadline:
        raise RuntimeError("timed out waiting for 2 ready slots in cf-cluster")
    time.sleep(0.25)

initial_cluster = snap["cluster"]

# 1. Place alice -> lands on one host; sticky re-acquire returns exact same slot.
code, r1 = api("POST", "/api/placements/acquire", {"user": "alice"})
assert code == 200 and r1["ok"], r1
p_alice = r1["placement"]
assert not p_alice["reused"] and not p_alice["failover"]

code, r1_sticky = api("POST", "/api/placements/acquire", {"user": "alice"})
assert code == 200 and r1_sticky["placement"]["reused"] and r1_sticky["placement"]["slot_id"] == p_alice["slot_id"]

# 2. Place bob -> isolated onto the OTHER host!
code, r2 = api("POST", "/api/placements/acquire", {"user": "bob"})
assert code == 200 and r2["ok"], r2
p_bob = r2["placement"]
assert p_bob["slot_id"] != p_alice["slot_id"] and p_bob["host"] != p_alice["host"]

# 3. Charlie rejected with 409 because both hosts reached max-per-host=1 quota!
code_c, r3 = api("POST", "/api/placements/acquire", {"user": "charlie"})
assert code_c == 409 and not r3["ok"], (code_c, r3)

# Verify assigned gateway URLs actually respond on their live endpoints
for placement in (p_alice, p_bob):
    with urllib.request.urlopen(placement["public_url"] + "/auth-mode", timeout=5) as resp:
        assert resp.status == 200

# 4. Release Bob's slot before stopping Alice's gateway.
assert {p_alice["host"], p_bob["host"]} == set(gateway_pids)

code_rel, rel_bob = api("POST", "/api/placements/release", {"user": "bob"})
assert code_rel == 200 and rel_bob["released"]

t_kill = time.monotonic()
os.kill(gateway_pids[p_alice["host"]], signal.SIGTERM)

# Wait until heartbeat-ttl (2s) marks host-a/linux-1 lost
while True:
    _, snap_after = api("GET", "/api/cluster/status")
    if snap_after["cluster"]["lost_slots"] == 1:
        break
    if time.monotonic() - t_kill > 8:
        raise RuntimeError(f"host-a not marked lost within timeout: {snap_after}")
    time.sleep(0.2)
detect_seconds = round(time.monotonic() - t_kill, 2)

# 5. Alice requests placement -> automatically failed over to surviving host-b/linux-2!
code_fo, r_fo = api("POST", "/api/placements/acquire", {"user": "alice"})
assert code_fo == 200 and r_fo["ok"], r_fo
p_failover = r_fo["placement"]
assert p_failover["failover"] is True
assert p_failover["previous_slot"] == p_alice["slot_id"]
assert p_failover["slot_id"] == p_bob["slot_id"]

with urllib.request.urlopen(p_failover["public_url"] + "/auth-mode", timeout=5) as resp:
    assert resp.status == 200

_, final_snap = api("GET", "/api/cluster/status")
print(json.dumps({
    "ok": True,
    "initial_ready_slots": initial_cluster["ready_slots"],
    "alice_initial": p_alice,
    "bob_isolated": p_bob,
    "quota_rejection_status": code_c,
    "node_loss_detected_seconds": detect_seconds,
    "alice_failover": p_failover,
    "failover_events": final_snap["cluster"]["failover_events"],
}, ensure_ascii=False, indent=2))
PY
