package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestClusterQuotaLeastLoadedPlacementAndFailover(t *testing.T) {
	now := time.Date(2026, 12, 11, 10, 0, 0, 0, time.UTC)
	c := NewCluster(ClusterConfig{
		NodeToken:    "node-secret",
		ClientToken:  "client-secret",
		HeartbeatTTL: 10 * time.Second,
		MaxPerHost:   1,
		MaxTotal:     2,
		MinFreeBytes: 2 << 30,
		Now:          func() time.Time { return now },
	})

	// Register 2 slots on host-a (host quota = 1) and 1 slot on host-b (low disk first, then healthy disk).
	for _, hb := range []Heartbeat{
		{Host: "host-a", Device: "linux-1", PublicURL: "https://host-a:9443", MediaAddr: "10.0.0.1:8791", Health: "在线", AvailableBytes: 10 << 30},
		{Host: "host-a", Device: "linux-2", PublicURL: "https://host-a:9444", MediaAddr: "10.0.0.1:8891", Health: "在线", AvailableBytes: 10 << 30},
		{Host: "host-b", Device: "linux-1", PublicURL: "https://host-b:9443", MediaAddr: "10.0.0.2:8791", Health: "在线", AvailableBytes: 1 << 30},
	} {
		if _, err := c.RegisterHeartbeat(hb); err != nil {
			t.Fatal(err)
		}
	}

	// Alice lands on host-a/linux-1.
	pAlice, err := c.Acquire("alice")
	if err != nil || pAlice.SlotID != "host-a/linux-1" || pAlice.Reused || pAlice.Failover {
		t.Fatalf("alice acquire: %+v, err=%v", pAlice, err)
	}
	// Sticky re-acquire returns exact same isolated VM.
	pAlice2, err := c.Acquire("alice")
	if err != nil || pAlice2.SlotID != "host-a/linux-1" || !pAlice2.Reused {
		t.Fatalf("alice sticky re-acquire: %+v, err=%v", pAlice2, err)
	}

	// Bob cannot use host-a/linux-2 because host-a MaxPerHost=1, and cannot use host-b because free disk < 2 GiB!
	if _, err := c.Acquire("bob"); err == nil {
		t.Fatal("expected placement rejection when host-a hit quota and host-b is below disk threshold")
	}

	// Free up disk on host-b -> Bob now lands on host-b/linux-1 (user-isolated from Alice!).
	if _, err := c.RegisterHeartbeat(Heartbeat{
		Host: "host-b", Device: "linux-1", PublicURL: "https://host-b:9443",
		MediaAddr: "10.0.0.2:8791", Health: "在线", AvailableBytes: 12 << 30,
	}); err != nil {
		t.Fatal(err)
	}
	pBob, err := c.Acquire("bob")
	if err != nil || pBob.SlotID != "host-b/linux-1" {
		t.Fatalf("bob acquire: %+v, err=%v", pBob, err)
	}

	// Charlie hits cluster MaxTotal=2 quota even if host-b adds another slot.
	if _, err := c.RegisterHeartbeat(Heartbeat{
		Host: "host-b", Device: "linux-2", PublicURL: "https://host-b:9444",
		MediaAddr: "10.0.0.2:8891", Health: "在线", AvailableBytes: 12 << 30, HostQuota: 2,
	}); err != nil {
		t.Fatal(err)
	}
	// Note c.cfg.MaxPerHost is 1 so host-b also capped at min(MaxPerHost, HostQuota); test cluster MaxTotal by raising MaxPerHost:
	c.cfg.MaxPerHost = 2
	if _, err := c.Acquire("charlie"); err == nil {
		t.Fatal("expected MaxTotal cluster quota rejection for charlie")
	}

	// Simulate host-a network/power loss: advance clock by 12s while only host-b refreshes heartbeats!
	now = now.Add(12 * time.Second)
	for _, dev := range []string{"linux-1", "linux-2"} {
		if _, err := c.RegisterHeartbeat(Heartbeat{
			Host: "host-b", Device: dev, PublicURL: "https://host-b/" + dev,
			MediaAddr: "10.0.0.2:8791", Health: "在线", AvailableBytes: 12 << 30,
		}); err != nil {
			t.Fatal(err)
		}
	}

	// Alice requests placement after host-a went dark -> automatically failed over to host-b/linux-2!
	pAliceFailover, err := c.Acquire("alice")
	if err != nil {
		t.Fatalf("alice failover failed: %v", err)
	}
	if !pAliceFailover.Failover || pAliceFailover.PreviousSlot != "host-a/linux-1" || pAliceFailover.SlotID != "host-b/linux-2" {
		t.Fatalf("unexpected failover result: %+v", pAliceFailover)
	}
	// Bob's placement on surviving host-b/linux-1 is completely unaffected!
	pBobAfter, err := c.Acquire("bob")
	if err != nil || !pBobAfter.Reused || pBobAfter.SlotID != "host-b/linux-1" {
		t.Fatalf("bob disrupted during host-a failover: %+v, err=%v", pBobAfter, err)
	}

	// When host-a later recovers, it rejoins ready pool without hijacking Alice away from host-b/linux-2.
	now = now.Add(2 * time.Second)
	if _, err := c.RegisterHeartbeat(Heartbeat{
		Host: "host-a", Device: "linux-1", PublicURL: "https://host-a:9443",
		MediaAddr: "10.0.0.1:8791", Health: "在线", AvailableBytes: 10 << 30,
	}); err != nil {
		t.Fatal(err)
	}
	pAliceStill, err := c.Acquire("alice")
	if err != nil || !pAliceStill.Reused || pAliceStill.SlotID != "host-b/linux-2" {
		t.Fatalf("recovered host-a hijacked active failover placement: %+v, err=%v", pAliceStill, err)
	}

	snap := c.Snapshot()
	if snap["ready_slots"] != 3 || snap["lost_slots"] != 1 {
		t.Fatalf("unexpected cluster snapshot counts: %+v", snap)
	}
}

func TestClusterHTTPHandlerAuthAndLifecycle(t *testing.T) {
	c := NewCluster(ClusterConfig{
		NodeToken:    "node-tok",
		ClientToken:  "client-tok",
		HeartbeatTTL: time.Minute,
		MaxPerHost:   2,
	})
	h := c.Handler()

	call := func(method, path, token string, payload any) *httptest.ResponseRecorder {
		var body bytes.Buffer
		if payload != nil {
			if err := json.NewEncoder(&body).Encode(payload); err != nil {
				t.Fatal(err)
			}
		}
		req := httptest.NewRequest(method, path, &body)
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec
	}

	if rec := call(http.MethodPost, "/api/nodes/heartbeat", "wrong", Heartbeat{Host: "h1", Device: "linux-1"}); rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 on bad node token, got %d", rec.Code)
	}
	if rec := call(http.MethodPost, "/api/nodes/heartbeat", "node-tok", Heartbeat{
		Host: "h1", Device: "linux-1", PublicURL: "http://127.0.0.1:8790", Health: "在线", AvailableBytes: 8 << 30,
	}); rec.Code != http.StatusOK {
		t.Fatalf("heartbeat failed: %d %s", rec.Code, rec.Body.String())
	}
	rec := call(http.MethodPost, "/api/placements/acquire", "client-tok", map[string]string{"user": "alice"})
	if rec.Code != http.StatusOK {
		t.Fatalf("acquire failed: %d %s", rec.Code, rec.Body.String())
	}
	if rec := call(http.MethodPost, "/api/placements/release", "client-tok", map[string]string{"user": "alice"}); rec.Code != http.StatusOK {
		t.Fatalf("release failed: %d %s", rec.Code, rec.Body.String())
	}
	if rec := call(http.MethodGet, "/api/cluster/status", "client-tok", nil); rec.Code != http.StatusOK {
		t.Fatalf("status failed: %d %s", rec.Code, rec.Body.String())
	}
}
