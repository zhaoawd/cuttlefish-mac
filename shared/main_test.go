package main

import (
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
