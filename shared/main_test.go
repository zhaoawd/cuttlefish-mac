package main

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"github.com/gorilla/websocket"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestExpiredTokenCannotControlSubsequentLease(t *testing.T) {
	s := &server{ttl: time.Minute}
	a, b := &client{name: "a", role: "user"}, &client{name: "b", role: "user"}
	if _, err := s.handle(a, request{Action: "acquire"}); err != nil {
		t.Fatal(err)
	}
	old := s.current.token
	s.current.until = time.Now().Add(-time.Second)
	if _, err := s.handle(b, request{Action: "acquire"}); err != nil {
		t.Fatal(err)
	}
	for _, action := range []string{"release", "renew", "key", "touch", "revoke", "refreshFrame", "resetMedia"} {
		if _, err := s.handle(a, request{Action: action, Lease: old}); err == nil {
			t.Fatal(action)
		}
		if s.current.owner != b {
			t.Fatal("lease changed")
		}
	}
}

func TestDeviceHealthControlsAcquisition(t *testing.T) {
	for _, tc := range []struct{ reply, health string }{
		{`{"ok":true,"result":{"host_running":true,"boot_completed":true}}`, "在线"},
		{`{"ok":true,"result":{"host_running":true,"boot_completed":false}}`, "启动中"},
		{`{"ok":true,"result":{"host_running":false,"boot_completed":false}}`, "已关机"},
		{`{"ok":true,"result":{"host_running":true,"conflict":true}}`, "故障"},
		{`{"ok":false,"error":"unavailable"}`, "故障"},
	} {
		t.Run(tc.health, func(t *testing.T) {
			cli := filepath.Join(t.TempDir(), "status.py")
			if err := os.WriteFile(cli, []byte("print('"+tc.reply+"')"), 0600); err != nil {
				t.Fatal(err)
			}
			n := &node{cli: cli}
			n.check()
			s := &server{node: n, ttl: time.Minute}
			c := &client{name: "tester", role: "user"}
			if got := s.stateLocked(c)["health"]; got != tc.health {
				t.Fatalf("health = %v, want %s", got, tc.health)
			}
			_, err := s.handle(c, request{Action: "acquire"})
			if (err == nil) != (tc.health == "在线") {
				t.Fatalf("health = %s, acquire = %v", tc.health, err)
			}
		})
	}
}

func TestExpiredJobReceiptCannotRunAgain(t *testing.T) {
	run := t.TempDir()
	dir := filepath.Join(run, ".cf-shared")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	const id = "00000000-0000-0000-0000-000000000001"
	if err := os.WriteFile(filepath.Join(dir, id+".json"), []byte(`{"id":"`+id+`","state":"expired"}`), 0600); err != nil {
		t.Fatal(err)
	}
	n, lock, err := openNode(run, "cfctl.py")
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if _, err := n.submit("admin", id, "start", false); err == nil || n.active {
		t.Fatal("expired request was accepted")
	}
}

func TestRestartMarksPendingJobAndRejectsSecondGateway(t *testing.T) {
	run := t.TempDir()
	n, lock, err := openNode(run, "cfctl.py")
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := openNode(run, "cfctl.py"); err == nil {
		t.Fatal("second gateway acquired the same device")
	}
	id := "00000000-0000-0000-0000-000000000001"
	if err = n.store(job{ID: id, User: "admin", Operation: "start", State: "running", Started: time.Now()}); err != nil {
		t.Fatal(err)
	}
	lock.Close()
	n, lock, err = openNode(run, "cfctl.py")
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	j, err := n.submit("admin", id, "start", false)
	if err != nil || j.State != "interrupted" || n.active {
		t.Fatalf("request replay after restart: %v %v", j, err)
	}
	if _, err = n.submit("admin", id, "stop", false); err == nil {
		t.Fatal("reused request ID")
	}
	info, err := os.Stat(filepath.Join(n.dir, id+".json"))
	if err != nil || info.Mode().Perm() != 0600 {
		t.Fatal("job file mode", err)
	}
}

func TestProxyIdentityBoundary(t *testing.T) {
	for _, tc := range []struct {
		name              string
		proxy             bool
		headers           []string
		allowed, loggedIn bool
	}{
		{"mapped proxy identity", true, []string{"tester"}, true, true},
		{"unknown identity", true, []string{"unknown"}, false, false},
		{"missing identity", true, nil, false, false},
		{"duplicate identity", true, []string{"tester", "tester"}, false, false},
		{"local mode requires token", false, []string{"tester"}, true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := &server{proxyAuth: tc.proxy, users: []account{{Name: "tester", Role: "user"}}}
			srv := httptest.NewServer(http.HandlerFunc(s.socket))
			defer srv.Close()
			h := http.Header{"Origin": []string{srv.URL}}
			for _, id := range tc.headers {
				h.Add("X-CF-Verified-User", id)
			}
			conn, res, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(srv.URL, "http"), h)
			if !tc.allowed {
				if err == nil || res == nil || res.StatusCode != http.StatusForbidden {
					t.Fatalf("upgrade: %v, %v", res, err)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			defer conn.Close()
			if err := conn.WriteJSON(request{Action: "login"}); err != nil {
				t.Fatal(err)
			}
			var reply struct {
				Error  string
				Result struct{ User, Role string }
			}
			if err := conn.ReadJSON(&reply); err != nil {
				t.Fatal(err)
			}
			if tc.loggedIn {
				if reply.Error != "" || reply.Result.User != "tester" || reply.Result.Role != "user" {
					t.Fatal(reply)
				}
			} else if reply.Error == "" {
				t.Fatal("local mode accepted proxy header")
			}
		})
	}
}

func TestHandoffPreservesOrderAndExpiresReservation(t *testing.T) {
	s := &server{ttl: time.Minute}
	a, b, c := &client{name: "a"}, &client{name: "b"}, &client{name: "c"}
	apply := func(user *client, action string, ok bool) {
		t.Helper()
		req := request{Action: action}
		if action == "release" {
			req.Lease = s.current.token
		}
		_, err := s.handle(user, req)
		if (err == nil) != ok {
			t.Fatalf("%s %s: %v", user.name, action, err)
		}
	}
	apply(a, "acquire", true)
	apply(b, "enqueue", true)
	apply(b, "enqueue", true)
	apply(c, "enqueue", true)
	old := s.current.token
	apply(a, "release", true)
	apply(c, "acquire", false)
	apply(b, "acquire", true)
	if _, err := s.handle(a, request{Action: "renew", Lease: old}); err == nil {
		t.Fatal("stale owner")
	}
	apply(b, "release", true)
	s.claimUntil = time.Now().Add(-time.Second)
	apply(a, "acquire", true)
	if len(s.queue) != 0 {
		t.Fatal("expired reservation")
	}
}

func TestQueueNotEvictedDuringAdminJobOrDowntime(t *testing.T) {
	n := &node{health: "在线", active: true}
	s := &server{node: n, ttl: time.Minute}
	waiter := &client{name: "waiter", role: "user"}
	s.queue = []*client{waiter}
	s.claimUntil = time.Now().Add(-time.Second)

	s.mu.Lock()
	s.expireLocked()
	s.mu.Unlock()
	if len(s.queue) != 1 || s.queue[0] != waiter {
		t.Fatal("waiter evicted while admin job was active")
	}

	n.active = false
	n.health = "启动中"
	s.claimUntil = time.Now().Add(-time.Second)
	s.mu.Lock()
	s.expireLocked()
	s.mu.Unlock()
	if len(s.queue) != 1 || s.queue[0] != waiter {
		t.Fatal("waiter evicted while device was booting")
	}

	n.health = "在线"
	s.claimUntil = time.Now().Add(-time.Second)
	s.mu.Lock()
	s.expireLocked()
	s.mu.Unlock()
	if len(s.queue) != 0 {
		t.Fatal("waiter was not evicted after device became available and claim expired")
	}
}

func TestDirtyRetireSetsCooldownEvenWithZeroSourceGrace(t *testing.T) {
	s := &server{sourceGrace: 0}
	now := time.Now()
	m := &mediaSession{
		mediaSource: &mediaSource{created: now},
		keys:        map[string]bool{"KeyA": true},
	}
	s.retireMedia(m, true)
	if !s.nextColdOffer.Equal(now.Add(20 * time.Second)) {
		t.Fatalf("nextColdOffer = %v, want %v", s.nextColdOffer, now.Add(20*time.Second))
	}
}

func TestFilesUploadListDeleteAndQuotaRelease(t *testing.T) {
	run := t.TempDir()
	n, lock, err := openNode(run, "cfctl.py")
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	s := &server{node: n, ttl: time.Minute}
	admin := &client{name: "admin", role: "admin"}
	user := &client{name: "alice", role: "user"}

	if _, err := s.handle(user, request{Action: "files"}); err == nil {
		t.Fatal("non-admin listed files")
	}
	payload := []byte("fake-apk-payload-for-sha256-test")
	sum := sha256.Sum256(payload)
	if _, err := s.handle(admin, request{Action: "upload", Name: "demo.apk", Size: int64(len(payload))}); err != nil {
		t.Fatal(err)
	}
	if _, err := s.handle(admin, request{Action: "chunk", Data: base64.StdEncoding.EncodeToString(payload)}); err != nil {
		t.Fatal(err)
	}
	res, err := s.handle(admin, request{Action: "finish"})
	if err != nil {
		t.Fatal(err)
	}
	meta := res.(map[string]string)
	if meta["name"] != "demo.apk" || meta["sha256"] != hex.EncodeToString(sum[:]) {
		t.Fatalf("unexpected finish meta: %v", meta)
	}
	listed, err := s.handle(admin, request{Action: "files"})
	if err != nil || len(listed.([]string)) != 1 || listed.([]string)[0] != "demo.apk" {
		t.Fatalf("unexpected files list: %v %v", listed, err)
	}
	if _, err := s.handle(admin, request{Action: "deleteFile", Name: "demo.apk"}); err != nil {
		t.Fatal(err)
	}
	listed, err = s.handle(admin, request{Action: "files"})
	if err != nil || len(listed.([]string)) != 0 {
		t.Fatalf("expected empty list after delete: %v %v", listed, err)
	}
	if _, err := s.handle(admin, request{Action: "upload", Name: "demo.apk", Size: int64(len(payload))}); err != nil {
		t.Fatalf("re-upload after delete failed: %v", err)
	}
	admin.abortUpload()
}

func TestOpenNodeIgnoresNonJobJsonFiles(t *testing.T) {
	run := t.TempDir()
	dir := filepath.Join(run, ".cf-shared")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "notes.json"), []byte("{not-json"), 0600); err != nil {
		t.Fatal(err)
	}
	_, lock, err := openNode(run, "cfctl.py")
	if err != nil {
		t.Fatalf("openNode failed on non-job json: %v", err)
	}
	lock.Close()
}

func TestResolveCVDTargetAndMultiInstanceNodeCommand(t *testing.T) {
	run := t.TempDir()
	cfgDir := filepath.Join(run, "cuttlefish", "assembly")
	if err := os.MkdirAll(cfgDir, 0700); err != nil {
		t.Fatal(err)
	}
	cfg := `{
		"webrtc_sig_server_port": 8443,
		"instances": {
			"2": {
				"webrtc_device_id": "cvd-2",
				"webrtc_start_sig_server": true
			}
		}
	}`
	if err := os.WriteFile(filepath.Join(cfgDir, "cuttlefish_config.json"), []byte(cfg), 0600); err != nil {
		t.Fatal(err)
	}
	dev, cvdID, port, err := resolveCVDTarget(run, "", "", 0)
	if err != nil || dev != "linux-2" || cvdID != "cvd-2" || port != 8444 {
		t.Fatalf("resolveCVDTarget = (%q, %q, %d, %v), want (linux-2, cvd-2, 8444, nil)", dev, cvdID, port, err)
	}
	if _, _, _, err = resolveCVDTarget(run, "linux-1", "", 0); err == nil {
		t.Fatal("expected mismatch error when -device linux-1 points at assembled instance 2")
	}

	cli := filepath.Join(t.TempDir(), "fake_cfctl.py")
	script := `import json, os, sys
dev = sys.argv[sys.argv.index("--device") + 1]
ok = (dev == "linux-2" and os.environ.get("CF_RUN") == ` + "`" + `"` + run + `"` + "`" + `[1:-1])
print(json.dumps({"ok": ok, "result": {"host_running": True, "boot_completed": ok}}))
`
	// Write clean python script verifying both --device linux-2 and CF_RUN env var.
	script = "import json, os, sys\n" +
		"dev = sys.argv[sys.argv.index('--device') + 1]\n" +
		"ok = (dev == 'linux-2' and os.environ.get('CF_RUN') == '" + run + "')\n" +
		"print(json.dumps({'ok': ok, 'result': {'host_running': True, 'boot_completed': ok}}))\n"
	if err := os.WriteFile(cli, []byte(script), 0600); err != nil {
		t.Fatal(err)
	}
	n := &node{run: run, cli: cli, device: dev}
	n.check()
	if n.health != "在线" {
		t.Fatalf("node health = %q, want 在线", n.health)
	}
}

func TestRevokeUserReleasesLeaseEvictsQueueAndReloadsAccounts(t *testing.T) {
	dir := t.TempDir()
	accPath := filepath.Join(dir, "accounts.json")
	initial := `[{"Name":"alice","Role":"user"},{"Name":"bob","Role":"user"},{"Name":"admin","Role":"admin"}]`
	if err := os.WriteFile(accPath, []byte(initial), 0600); err != nil {
		t.Fatal(err)
	}
	users, err := parseAccounts([]byte(initial), true)
	if err != nil {
		t.Fatal(err)
	}
	s := &server{
		ttl:          time.Minute,
		proxyAuth:    true,
		accountsPath: accPath,
		users:        users,
		conns:        make(map[*client]*websocket.Conn),
	}
	alice := &client{name: "alice", role: "user"}
	bob := &client{name: "bob", role: "user"}
	s.conns[alice] = nil
	s.conns[bob] = nil

	if _, err := s.handle(alice, request{Action: "acquire"}); err != nil {
		t.Fatal(err)
	}
	if _, err := s.handle(bob, request{Action: "enqueue"}); err != nil {
		t.Fatal(err)
	}

	// Revoke Alice via private proxy control handler -> releases lease and blocks subsequent RPCs.
	req := httptest.NewRequest(http.MethodPost, "/auth/revoke", strings.NewReader(`{"user":"alice","reason":"idp_revoked"}`))
	req.Header.Set("X-CF-Proxy-Control", "1")
	rec := httptest.NewRecorder()
	s.proxyRevokeHandler(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("proxyRevokeHandler status = %d, body = %s", rec.Code, rec.Body.String())
	}
	if s.current != nil {
		t.Fatal("expected Alice's active lease to be released upon revocation")
	}
	if _, err := s.handle(alice, request{Action: "status"}); err == nil {
		t.Fatal("revoked client was still allowed to execute RPC")
	}

	// Unprivileged caller without X-CF-Proxy-Control is rejected with 403.
	unprivReq := httptest.NewRequest(http.MethodPost, "/auth/revoke", strings.NewReader(`{"user":"bob"}`))
	unprivRec := httptest.NewRecorder()
	s.proxyRevokeHandler(unprivRec, unprivReq)
	if unprivRec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 without control header, got %d", unprivRec.Code)
	}

	// Remove Bob from accounts.json and reload -> Bob is evicted from queue and active conns!
	afterRemove := `[{"Name":"admin","Role":"admin"}]`
	if err := os.WriteFile(accPath, []byte(afterRemove), 0600); err != nil {
		t.Fatal(err)
	}
	reloadReq := httptest.NewRequest(http.MethodPost, "/auth/reload-accounts", nil)
	reloadReq.Header.Set("X-CF-Proxy-Control", "1")
	reloadRec := httptest.NewRecorder()
	s.proxyReloadAccountsHandler(reloadRec, reloadReq)
	if reloadRec.Code != http.StatusOK {
		t.Fatalf("reload failed: %d %s", reloadRec.Code, reloadRec.Body.String())
	}
	if len(s.queue) != 0 || !bob.revoked {
		t.Fatalf("expected Bob evicted from queue and marked revoked: queue=%d revoked=%v", len(s.queue), bob.revoked)
	}
}

func TestRevokeDuringUpload(t *testing.T) {
	admin := &client{name: "admin", role: "admin"}
	s := &server{node: &node{dir: t.TempDir()}, conns: map[*client]*websocket.Conn{admin: nil}}
	// Hold the directory lock until the upload has passed authorization.
	s.filesMu.Lock()
	uploaded := make(chan error, 1)
	go func() {
		_, err := s.handle(admin, request{Action: "upload", Name: "demo.apk", Size: 128})
		uploaded <- err
	}()
	deadline := time.Now().Add(time.Second * 5)
	for admin.uploadMu.TryLock() {
		admin.uploadMu.Unlock()
		if time.Now().After(deadline) {
			s.filesMu.Unlock()
			t.Fatal("upload did not start")
		}
		time.Sleep(time.Millisecond)
	}
	revoked := make(chan int, 1)
	go func() { revoked <- s.revokeUser(admin.name, "logout") }()
	// Let revocation remove authorization while the upload still holds its reservation.
	for {
		s.mu.Lock()
		marked := admin.revoked
		s.mu.Unlock()
		if marked {
			break
		}
		if time.Now().After(deadline) {
			s.filesMu.Unlock()
			t.Fatal("revocation did not overlap with the upload")
		}
		time.Sleep(time.Millisecond)
	}
	s.filesMu.Unlock()
	if err := <-uploaded; err != nil {
		t.Fatal(err)
	}
	if <-revoked != 1 {
		t.Fatal("expected one revoked connection")
	}
	if _, err := s.handle(admin, request{Action: "finish"}); err == nil {
		t.Fatal("revoked upload accepted")
	}
	files, err := os.ReadDir(s.node.filesFor(admin.name))
	if err != nil || len(files) != 0 || admin.upload != nil {
		t.Fatal("upload was not cleaned up", files, err)
	}
}

func TestNodeCommandBindsInstanceRunDirectory(t *testing.T) {
	for _, device := range []string{"linux-1", "linux-2", "darwin-64"} {
		t.Run(device, func(t *testing.T) {
			run := t.TempDir()
			_, num, _ := strings.Cut(device, "-")
			t.Setenv("CF_RUN_"+num, "/stale")
			t.Setenv("CF_RUN", "/other")
			cli := filepath.Join(run, "env.py")
			const script = `import json, os, sys
device = sys.argv[sys.argv.index("--device") + 1]
print(json.dumps({"ok": True, "result": [device, os.environ["CF_RUN"], os.environ["CF_RUN_" + device.split("-")[1]]]}))`
			if err := os.WriteFile(cli, []byte(script), 0600); err != nil {
				t.Fatal(err)
			}
			n := &node{run: run, cli: cli, device: device}
			out, err := n.command(t.Context(), "10", "device", "status")
			if err != nil {
				t.Fatal(err)
			}
			var got [3]string
			if err := json.Unmarshal(out, &got); err != nil || got != [3]string{device, run, run} {
				t.Fatal(string(out), err)
			}
		})
	}
}
