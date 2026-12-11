package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"slices"
	"strings"
	"sync"
	"time"
)

type Heartbeat struct {
	SlotID         string `json:"slot_id"`
	Host           string `json:"host"`
	Device         string `json:"device"`
	PublicURL      string `json:"public_url"`
	MediaAddr      string `json:"media_addr"`
	Health         string `json:"health"`
	Occupied       bool   `json:"occupied"`
	Owner          string `json:"owner"`
	AvailableBytes uint64 `json:"available_bytes"`
	HostQuota      int    `json:"host_quota,omitempty"`
}

type SlotRecord struct {
	Heartbeat
	State         string    `json:"state"` // "ready", "unhealthy", "lost"
	AssignedUser  string    `json:"assigned_user,omitempty"`
	AssignedAt    time.Time `json:"assigned_at,omitempty"`
	LastHeartbeat time.Time `json:"last_heartbeat"`
}

type FailoverEvent struct {
	Timestamp time.Time `json:"timestamp"`
	User      string    `json:"user"`
	FromSlot  string    `json:"from_slot"`
	Reason    string    `json:"reason"`
}

type PlacementResult struct {
	User         string `json:"user"`
	SlotID       string `json:"slot_id"`
	Host         string `json:"host"`
	Device       string `json:"device"`
	PublicURL    string `json:"public_url"`
	MediaAddr    string `json:"media_addr"`
	Reused       bool   `json:"reused"`
	Failover     bool   `json:"failover"`
	PreviousSlot string `json:"previous_slot,omitempty"`
}

type ClusterConfig struct {
	NodeToken      string
	ClientToken    string
	HeartbeatTTL   time.Duration
	MaxPerHost     int
	MaxTotal       int
	MinFreeBytes   uint64
	Now            func() time.Time
}

type Cluster struct {
	cfg           ClusterConfig
	mu            sync.Mutex
	slots         map[string]*SlotRecord
	userSlot      map[string]string
	pendingNotice map[string]string // user -> previous lost slot_id
	events        []FailoverEvent
}

func NewCluster(cfg ClusterConfig) *Cluster {
	if cfg.HeartbeatTTL <= 0 {
		cfg.HeartbeatTTL = 15 * time.Second
	}
	if cfg.MaxPerHost <= 0 {
		cfg.MaxPerHost = 4
	}
	if cfg.Now == nil {
		cfg.Now = time.Now
	}
	return &Cluster{
		cfg:           cfg,
		slots:         make(map[string]*SlotRecord),
		userSlot:      make(map[string]string),
		pendingNotice: make(map[string]string),
	}
}

func (c *Cluster) sweepLocked(now time.Time) {
	for id, rec := range c.slots {
		expired := now.Sub(rec.LastHeartbeat) > c.cfg.HeartbeatTTL
		unhealthy := rec.Health != "在线"
		if expired && rec.State != "lost" {
			rec.State = "lost"
			if rec.AssignedUser != "" {
				u := rec.AssignedUser
				rec.AssignedUser = ""
				rec.AssignedAt = time.Time{}
				delete(c.userSlot, u)
				c.pendingNotice[u] = id
				c.events = append(c.events, FailoverEvent{
					Timestamp: now.UTC(),
					User:      u,
					FromSlot:  id,
					Reason:    "heartbeat_timeout",
				})
			}
		} else if !expired && unhealthy && rec.State == "ready" {
			rec.State = "unhealthy"
			if rec.AssignedUser != "" {
				u := rec.AssignedUser
				rec.AssignedUser = ""
				rec.AssignedAt = time.Time{}
				delete(c.userSlot, u)
				c.pendingNotice[u] = id
				c.events = append(c.events, FailoverEvent{
					Timestamp: now.UTC(),
					User:      u,
					FromSlot:  id,
					Reason:    "node_unhealthy",
				})
			}
		} else if !expired && !unhealthy {
			rec.State = "ready"
		}
	}
}

func (c *Cluster) RegisterHeartbeat(hb Heartbeat) (SlotRecord, error) {
	hb.SlotID = strings.TrimSpace(hb.SlotID)
	hb.Host = strings.TrimSpace(hb.Host)
	hb.Device = strings.TrimSpace(hb.Device)
	if hb.Host == "" || hb.Device == "" {
		return SlotRecord{}, errors.New("需要 host 和 device")
	}
	if hb.SlotID == "" {
		hb.SlotID = hb.Host + "/" + hb.Device
	}
	now := c.cfg.Now()
	c.mu.Lock()
	defer c.mu.Unlock()
	rec, exists := c.slots[hb.SlotID]
	if !exists {
		rec = &SlotRecord{}
		c.slots[hb.SlotID] = rec
	}
	assignedUser := rec.AssignedUser
	assignedAt := rec.AssignedAt
	prevState := rec.State
	rec.Heartbeat = hb
	rec.AssignedUser = assignedUser
	rec.AssignedAt = assignedAt
	rec.LastHeartbeat = now
	if prevState != "" {
		rec.State = prevState
	} else if hb.Health == "在线" {
		rec.State = "ready"
	} else {
		rec.State = "unhealthy"
	}
	c.sweepLocked(now)
	return *rec, nil
}

func (c *Cluster) hostQuotaLocked(host string) int {
	quota := c.cfg.MaxPerHost
	for _, rec := range c.slots {
		if rec.Host == host && rec.HostQuota > 0 && rec.HostQuota < quota {
			quota = rec.HostQuota
		}
	}
	return quota
}

func (c *Cluster) hostActiveCountLocked(host string) int {
	count := 0
	for _, rec := range c.slots {
		if rec.Host == host && rec.State == "ready" && (rec.AssignedUser != "" || rec.Occupied) {
			count++
		}
	}
	return count
}

func (c *Cluster) totalAssignedLocked() int {
	return len(c.userSlot)
}

func (c *Cluster) Acquire(user string) (PlacementResult, error) {
	user = strings.TrimSpace(user)
	if user == "" {
		return PlacementResult{}, errors.New("需要有效用户标识")
	}
	now := c.cfg.Now()
	c.mu.Lock()
	defer c.mu.Unlock()
	c.sweepLocked(now)

	if existingID, ok := c.userSlot[user]; ok {
		if rec, exists := c.slots[existingID]; exists && rec.State == "ready" {
			return PlacementResult{
				User:      user,
				SlotID:    rec.SlotID,
				Host:      rec.Host,
				Device:    rec.Device,
				PublicURL: rec.PublicURL,
				MediaAddr: rec.MediaAddr,
				Reused:    true,
			}, nil
		}
		delete(c.userSlot, user)
		c.pendingNotice[user] = existingID
	}

	if c.cfg.MaxTotal > 0 && c.totalAssignedLocked() >= c.cfg.MaxTotal {
		return PlacementResult{}, errors.New("已达集群总配额上限")
	}

	var candidates []*SlotRecord
	for _, rec := range c.slots {
		if rec.State != "ready" {
			continue
		}
		if rec.AssignedUser != "" {
			continue
		}
		if rec.Occupied && rec.Owner != "" && rec.Owner != user {
			continue
		}
		if c.cfg.MinFreeBytes > 0 && rec.AvailableBytes < c.cfg.MinFreeBytes {
			continue
		}
		if c.hostActiveCountLocked(rec.Host) >= c.hostQuotaLocked(rec.Host) {
			continue
		}
		candidates = append(candidates, rec)
	}
	if len(candidates) == 0 {
		return PlacementResult{}, errors.New("无满足健康与容量配额的可用实例")
	}

	slices.SortFunc(candidates, func(a, b *SlotRecord) int {
		loadA := float64(c.hostActiveCountLocked(a.Host)) / float64(c.hostQuotaLocked(a.Host))
		loadB := float64(c.hostActiveCountLocked(b.Host)) / float64(c.hostQuotaLocked(b.Host))
		if loadA < loadB {
			return -1
		}
		if loadA > loadB {
			return 1
		}
		if a.AvailableBytes > b.AvailableBytes {
			return -1
		}
		if a.AvailableBytes < b.AvailableBytes {
			return 1
		}
		return strings.Compare(a.SlotID, b.SlotID)
	})

	chosen := candidates[0]
	chosen.AssignedUser = user
	chosen.AssignedAt = now
	c.userSlot[user] = chosen.SlotID
	prevLost := c.pendingNotice[user]
	delete(c.pendingNotice, user)

	return PlacementResult{
		User:         user,
		SlotID:       chosen.SlotID,
		Host:         chosen.Host,
		Device:       chosen.Device,
		PublicURL:    chosen.PublicURL,
		MediaAddr:    chosen.MediaAddr,
		Reused:       false,
		Failover:     prevLost != "" && prevLost != chosen.SlotID,
		PreviousSlot: prevLost,
	}, nil
}

func (c *Cluster) Release(user string) bool {
	user = strings.TrimSpace(user)
	now := c.cfg.Now()
	c.mu.Lock()
	defer c.mu.Unlock()
	c.sweepLocked(now)
	slotID, ok := c.userSlot[user]
	if !ok {
		return false
	}
	delete(c.userSlot, user)
	if rec, exists := c.slots[slotID]; exists && rec.AssignedUser == user {
		rec.AssignedUser = ""
		rec.AssignedAt = time.Time{}
	}
	return true
}

func (c *Cluster) Snapshot() map[string]any {
	now := c.cfg.Now()
	c.mu.Lock()
	defer c.mu.Unlock()
	c.sweepLocked(now)
	keys := make([]string, 0, len(c.slots))
	for k := range c.slots {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	slots := make([]SlotRecord, 0, len(keys))
	readyCount, lostCount := 0, 0
	for _, k := range keys {
		rec := *c.slots[k]
		if rec.State == "ready" {
			readyCount++
		} else if rec.State == "lost" {
			lostCount++
		}
		slots = append(slots, rec)
	}
	events := slices.Clone(c.events)
	return map[string]any{
		"timestamp":       now.UTC(),
		"ready_slots":     readyCount,
		"lost_slots":      lostCount,
		"assigned_users":  len(c.userSlot),
		"max_per_host":    c.cfg.MaxPerHost,
		"max_total":       c.cfg.MaxTotal,
		"min_free_bytes":  c.cfg.MinFreeBytes,
		"slots":           slots,
		"failover_events": events,
	}
}

func bearerMatches(r *http.Request, expected string) bool {
	if expected == "" {
		return true
	}
	const prefix = "Bearer "
	auth := r.Header.Get("Authorization")
	return strings.HasPrefix(auth, prefix) && strings.TrimPrefix(auth, prefix) == expected
}

func (c *Cluster) Handler() http.Handler {
	mux := http.NewServeMux()
	writeJSON := func(w http.ResponseWriter, status int, body any) {
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(body)
	}
	mux.HandleFunc("/api/nodes/heartbeat", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "需要 POST"})
			return
		}
		if !bearerMatches(r, c.cfg.NodeToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "节点令牌无效"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 1<<16)
		var hb Heartbeat
		if err := json.NewDecoder(r.Body).Decode(&hb); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "心跳格式无效"})
			return
		}
		rec, err := c.RegisterHeartbeat(hb)
		if err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "slot": rec})
	})
	mux.HandleFunc("/api/placements/acquire", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "需要 POST"})
			return
		}
		if !bearerMatches(r, c.cfg.ClientToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "客户端令牌无效"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 1<<14)
		var body struct {
			User string `json:"user"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "请求格式无效"})
			return
		}
		user := body.User
		if verified := strings.TrimSpace(r.Header.Get("X-CF-Verified-User")); verified != "" {
			user = verified
		}
		res, err := c.Acquire(user)
		if err != nil {
			writeJSON(w, http.StatusConflict, map[string]any{"ok": false, "error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "placement": res})
	})
	mux.HandleFunc("/api/placements/release", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "需要 POST"})
			return
		}
		if !bearerMatches(r, c.cfg.ClientToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "客户端令牌无效"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 1<<14)
		var body struct {
			User string `json:"user"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "请求格式无效"})
			return
		}
		user := body.User
		if verified := strings.TrimSpace(r.Header.Get("X-CF-Verified-User")); verified != "" {
			user = verified
		}
		released := c.Release(user)
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "released": released})
	})
	mux.HandleFunc("/api/cluster/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "需要 GET"})
			return
		}
		if !bearerMatches(r, c.cfg.ClientToken) && !bearerMatches(r, c.cfg.NodeToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "访问令牌无效"})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "cluster": c.Snapshot()})
	})
	return mux
}

func main() {
	bind := flag.String("bind", "127.0.0.1:8780", "cluster coordinator listen address")
	heartbeatTTL := flag.Duration("heartbeat-ttl", 15*time.Second, "duration before an idle node is marked lost")
	maxPerHost := flag.Int("max-per-host", 4, "default maximum active VM placements per host")
	maxTotal := flag.Int("max-total", 0, "optional cluster-wide placement quota (0 = unlimited)")
	minFreeGiB := flag.Uint64("min-free-gib", 2, "minimum free data-volume GiB required for new placement")
	nodeTokenEnv := flag.String("node-token-env", "CF_CLUSTER_NODE_TOKEN", "env var containing node registration bearer token")
	clientTokenEnv := flag.String("client-token-env", "CF_CLUSTER_CLIENT_TOKEN", "env var containing placement/status bearer token")
	flag.Parse()

	nodeToken := os.Getenv(*nodeTokenEnv)
	clientToken := os.Getenv(*clientTokenEnv)
	if nodeToken == "" {
		log.Fatal("缺少节点注册令牌环境变量 " + *nodeTokenEnv)
	}
	if clientToken == "" {
		clientToken = nodeToken
	}
	cluster := NewCluster(ClusterConfig{
		NodeToken:    nodeToken,
		ClientToken:  clientToken,
		HeartbeatTTL: *heartbeatTTL,
		MaxPerHost:   *maxPerHost,
		MaxTotal:     *maxTotal,
		MinFreeBytes: *minFreeGiB << 30,
	})
	srv := &http.Server{
		Addr:              *bind,
		Handler:           cluster.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout:       30 * time.Second,
	}
	log.Printf("cf-cluster listening on %s (heartbeat-ttl=%s, max-per-host=%d, min-free-gib=%d)",
		*bind, *heartbeatTTL, *maxPerHost, *minFreeGiB)
	if err := srv.ListenAndServe(); err != nil {
		log.Fatal(fmt.Errorf("cf-cluster: %w", err))
	}
}
