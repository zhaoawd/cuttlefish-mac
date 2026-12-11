#!/bin/bash
PATH="$run1/bin:$PATH" python3 -B cfctl.py --json --timeout 600 --device linux-1 device start >/dev/null

cat > "$work/proxy-accounts.json" <<'JSON'
[
  {"Name": "alpha", "Role": "user"},
  {"Name": "bravo", "Role": "user"},
  {"Name": "admin", "Role": "admin"}
]
JSON
chmod 600 "$work/proxy-accounts.json"

python3 -B "$PWD/mock_oidc_idp.py" --host 127.0.0.1 --port 8910 --issuer http://127.0.0.1:8910 >"$work/idp.log" 2>&1 &
children+=("$!")

PATH="$run1/bin:$PATH" "$PWD/cf-shared" \
  -run "$run1" -cfctl "$PWD/cfctl.py" \
  -accounts "$work/proxy-accounts.json" \
  -proxy-socket "$work/session.sock" \
  -proxy-logout-url "/auth/logout" \
  -media-ip 127.0.0.1 -media-port 18991 \
  -source-grace 20s >"$work/gateway.log" 2>&1 &
children+=("$!")

for _ in {1..30}; do
  [[ -S "$work/session.sock" ]] && break
  sleep 0.2
done
[[ -S "$work/session.sock" ]]

# Verify private socket permissions (dir 0700, sock 0600) and absence of TCP 8790 listener!
test "$(stat -c '%a' "$work")" = "700"
test "$(stat -c '%a' "$work/session.sock")" = "600"
if [[ -n $(ss -Hltn 'sport = :8790') ]]; then
  echo "TCP 8790 仍有监听" >&2
  exit 1
fi

curl --noproxy '*' --fail --silent --retry 15 --retry-delay 1 --retry-all-errors http://127.0.0.1:8910/.well-known/openid-configuration >/dev/null

CF_IDP_REVOKE_TOKEN="idp-revoke-secret-01" "$PWD/cf-idp-proxy" \
  -bind 127.0.0.1:8943 \
  -proxy-socket "$work/session.sock" \
  -issuer http://127.0.0.1:8910 \
  -client-id cf-web \
  -redirect-url http://127.0.0.1:8943/auth/callback >"$work/proxy.log" 2>&1 &
children+=("$!")

for _ in {1..30}; do
  code=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8943/session || true)
  [[ "$code" == "401" ]] && break
  sleep 0.2
done
[[ "$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8943/session)" == "401" ]]

printf '%s\n' ready
# The host closes stdin after the browser run, including on failure.
read -r _ || true
