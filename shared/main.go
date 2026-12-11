package main

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"embed"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
	"github.com/pion/ice/v4"
	"github.com/pion/webrtc/v4"
)

//go:embed ui/*
var ui embed.FS

type account struct{ Name, Role, SHA256 string }
type client struct {
	name, role string
	revoked    bool
	uploadMu   sync.Mutex
	upload     *upload
}
type lease struct {
	owner      *client
	token      string
	generation string
	until      time.Time
	media      *mediaSession
}
type server struct {
	runDir         string
	deviceName     string
	cvdID          string
	cvdWebRTCPort  int
	explicitCVD    bool
	sourceGrace    time.Duration
	nextColdOffer  time.Time
	idleSource     *mediaSource
	idleGeneration uint64
	proxyAuth      bool
	proxyLogoutURL string
	accountsPath   string
	conns          map[*client]*websocket.Conn
	node           *node
	mu             sync.Mutex
	filesMu        sync.Mutex
	claimUntil     time.Time
	queue          []*client
	current        *lease
	ttl            time.Duration
	users          []account
	pin            [32]byte
	up, down       *webrtc.API
}
type request struct {
	Name       string `json:"name"`
	Size       int64  `json:"size"`
	Data       string `json:"data"`
	RequestID  string `json:"requestId"`
	Operation  string `json:"operation"`
	ID         int    `json:"id"`
	Action     string `json:"action"`
	Generation string `json:"generation"`
	Token      string `json:"token"`
	Lease      string `json:"lease"`
	SDP        string `json:"sdp"`
	X, Y       int
	Down       bool   `json:"down"`
	Key        string `json:"key"`
}

func (s *server) releaseLocked(reason string) {
	l := s.current
	if l == nil {
		return
	}
	if l.media != nil {
		s.retireMedia(l.media, reason == "released" || reason == "admin" || reason == "expired" || reason == "socket closed")
	}
	s.current = nil
	s.claimUntil = time.Now().Add(s.ttl)
	log.Printf("lease ended user=%q reason=%s", l.owner.name, reason)
}
func (s *server) deviceAvailableLocked() bool {
	if s.node == nil {
		return true
	}
	s.node.Lock()
	available := s.node.health == "在线" && !s.node.active
	s.node.Unlock()
	return available
}
func (s *server) expireLocked() {
	if s.current == nil && len(s.queue) > 0 {
		if !s.deviceAvailableLocked() {
			s.claimUntil = time.Now().Add(s.ttl)
		} else if !time.Now().Before(s.claimUntil) {
			s.removeWaiter(s.queue[0])
		}
	}
	if s.current != nil && !time.Now().Before(s.current.until) {
		s.releaseLocked("expired")
	}
}
func (s *server) stateLocked(c *client) map[string]any {
	value := map[string]any{"user": c.name, "role": c.role, "owner": "", "mine": false, "ttlMs": s.ttl.Milliseconds()}
	if s.deviceName != "" {
		value["device"] = s.deviceName
	}
	value["sourceGraceMs"] = s.sourceGrace.Milliseconds()
	value["position"] = slices.Index(s.queue, c) + 1
	value["waiting"] = len(s.queue)
	if s.node != nil {
		s.node.Lock()
		value["health"] = s.node.health
		value["taskRunning"] = s.node.active
		if c.role == "admin" && s.node.last.ID != "" {
			value["lastJob"] = s.node.last
		}
		s.node.Unlock()
	}
	if l := s.current; l != nil {
		value["owner"] = l.owner.name
		value["mine"] = l.owner == c
		if l.owner == c && l.media != nil {
			value["sourceReused"] = l.media.reused
			value["signaling"] = l.media.signalState.Load()
			value["videoPackets"] = l.media.videoPackets.Load()
			value["upstream"] = l.media.up.ConnectionState().String()
			value["downstream"] = l.media.down.ConnectionState().String()
		}
		value["inputReady"] = l.owner == c && l.media != nil && l.media.input.ReadyState() == webrtc.DataChannelStateOpen
		value["expires"] = l.until.UnixMilli()
		value["generation"] = l.generation
	}
	return value
}

var keyCode = regexp.MustCompile(`^(Key[A-Z]|Digit[0-9]|Arrow(Up|Down|Left|Right)|Enter|Space|Backspace|Escape|Tab|Shift(Left|Right)|Control(Left|Right)|Alt(Left|Right)|Delete|Home|End|Page(Up|Down))$`)

func (s *server) handle(c *client, r request) (any, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.expireLocked()
	if c.revoked {
		return nil, errors.New("身份会话已撤销")
	}
	if r.Action == "login" && c.name != "" {
		return s.stateLocked(c), nil
	}
	if c.name == "" {
		if r.Action != "login" || len(r.Token) < 32 {
			return nil, errors.New("需要有效的登录凭据")
		}
		sum := sha256.Sum256([]byte(r.Token))
		for _, a := range s.users {
			if subtle.ConstantTimeCompare([]byte(hex.EncodeToString(sum[:])), []byte(a.SHA256)) == 1 {
				c.name, c.role = a.Name, a.Role
				return s.stateLocked(c), nil
			}
		}
		return nil, errors.New("登录凭据无效")
	}
	switch r.Action {
	case "status":
		return s.stateLocked(c), nil
	case "upload", "chunk", "finish", "files", "deleteFile":
		name, role := c.name, c.role
		// Reserve the upload state before releasing the authorization lock.
		c.uploadMu.Lock()
		s.mu.Unlock()
		res, err := s.fileCommand(c, name, role, r)
		c.uploadMu.Unlock()
		s.mu.Lock()
		return res, err
	case "job":
		if c.role != "admin" {
			return nil, errors.New("需要管理员身份")
		}
		j, apk, install, existing, err := s.node.beginSubmit(c.name, r.RequestID, r.Operation, s.current != nil)
		if err != nil || existing {
			return j, err
		}
		s.mu.Unlock()
		err = s.node.commitSubmit(j, apk, install)
		s.mu.Lock()
		return j, err
	case "diagnostic":
		if c.role != "admin" || !requestID.MatchString(r.RequestID) {
			return nil, errors.New("需要管理员身份及有效任务标识")
		}
		diagPath := filepath.Join(s.node.dir, r.RequestID+".diagnostic")
		s.mu.Unlock()
		b, err := os.ReadFile(diagPath)
		s.mu.Lock()
		if err != nil {
			return nil, errors.New("诊断尚不可用")
		}
		return json.RawMessage(b), nil
	case "enqueue":
		if s.current == nil && len(s.queue) == 0 {
			return nil, errors.New("设备空闲，可直接取得控制权")
		}
		if s.current != nil && s.current.owner.name == c.name {
			return nil, errors.New("已有控制权")
		}
		for _, pending := range s.queue {
			if pending == c {
				return s.stateLocked(c), nil
			}
			if pending.name == c.name {
				return nil, errors.New("账号已在排队")
			}
		}
		s.queue = append(s.queue, c)
		return s.stateLocked(c), nil
	case "dequeue":
		s.removeWaiter(c)
		return s.stateLocked(c), nil
	case "acquire":
		if len(s.queue) > 0 && s.queue[0] != c {
			return nil, errors.New("设备已为队首保留")
		}
		if s.node != nil {
			s.node.Lock()
			available := s.node.health == "在线" && !s.node.active
			s.node.Unlock()
			if !available {
				return nil, errors.New("设备尚未就绪或正在执行任务")
			}
		}
		if s.current != nil {
			return nil, errors.New("设备已占用")
		}
		var b [32]byte
		if _, err := rand.Read(b[:]); err != nil {
			return nil, err
		}
		s.removeWaiter(c)
		generation := sha256.Sum256(b[:])
		s.current = &lease{owner: c, generation: hex.EncodeToString(generation[:16]), token: hex.EncodeToString(b[:]), until: time.Now().Add(s.ttl)}
		log.Printf("lease acquired user=%q", c.name)
		return map[string]string{"lease": s.current.token}, nil
	case "revoke":
		if c.role != "admin" {
			return nil, errors.New("需要管理员身份")
		}
		if s.current == nil || r.Generation != s.current.generation {
			return nil, errors.New("控制者已变更，请刷新状态")
		}
		s.releaseLocked("admin")
		return s.stateLocked(c), nil
	}
	l := s.current
	if l == nil || l.owner != c || l.token != r.Lease {
		return nil, errors.New("控制权已失效")
	}
	switch r.Action {
	case "renew":
		l.until = time.Now().Add(s.ttl)
		return s.stateLocked(c), nil
	case "release":
		s.releaseLocked("released")
		return s.stateLocked(c), nil
	case "resetMedia":
		if l.media != nil {
			old := l.media
			l.media = nil
			s.retireMedia(old, true)
		}
		return true, nil
	case "offer":
		if l.media != nil {
			return nil, errors.New("媒体已连接")
		}
		m, ctx, err := s.newMedia()
		if err != nil {
			return nil, err
		}
		l.media = m
		for _, peer := range []*webrtc.PeerConnection{m.down, m.up} {
			peer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
				if peer == m.down && state == webrtc.PeerConnectionStateConnected {
					m.viewerOnce.Do(func() { close(m.viewerReady) })
					m.refreshDisplay()
				}
				if state != webrtc.PeerConnectionStateFailed && state != webrtc.PeerConnectionStateDisconnected {
					return
				}
				time.AfterFunc(3*time.Second, func() {
					s.mu.Lock()
					defer s.mu.Unlock()
					current := peer.ConnectionState()
					if s.current == l && l.media == m && (current == webrtc.PeerConnectionStateDisconnected || current == webrtc.PeerConnectionStateFailed) {
						s.releaseLocked("media disconnected")
					}
				})
			})
		}
		s.mu.Unlock()
		answer, err := m.answer(ctx, r.SDP)
		s.mu.Lock()
		if s.current == l && l.media == m && !time.Now().Before(l.until) {
			s.releaseLocked("expired")
		}
		if s.current != l || l.media != m {
			return nil, errors.New("控制权已失效")
		}
		if err != nil {
			s.releaseLocked("invalid offer")
			return nil, errors.New("无法建立浏览器媒体连接")
		}
		source := m.mediaSource
		source.started.Do(func() {
			go func() {
				err := s.connectCVD(source.ctx, source)
				s.mu.Lock()
				defer s.mu.Unlock()
				if source.ctx.Err() != nil {
					return
				}
				log.Printf("CVD signal closed: %v", err)
				if current := s.current; current != nil && current.media != nil && current.media.mediaSource == source {
					s.releaseLocked("upstream closed")
				} else if s.idleSource == source {
					s.idleSource = nil
					source.close()
				}
			}()
		})
		return map[string]string{"sdp": answer}, nil
	case "refreshFrame":
		if l.media == nil || l.media.up.ConnectionState() != webrtc.PeerConnectionStateConnected {
			return false, nil
		}
		if time.Since(l.media.lastRefresh) < 2*time.Second {
			return false, nil
		}
		l.media.lastRefresh = time.Now()
		l.media.refreshDisplay()
		return true, nil
	case "touch", "key":
		if l.media == nil || l.media.input.ReadyState() != webrtc.DataChannelStateOpen {
			return nil, errors.New("输入通道尚未就绪")
		}
		var evt any
		down := 0
		if r.Down {
			down = 1
		}
		if r.Action == "touch" {
			if r.X < 0 || r.Y < 0 || r.X > 16383 || r.Y > 16383 {
				return nil, errors.New("坐标超出范围")
			}
			evt = map[string]any{"type": "multi-touch", "id": []int{0}, "x": []int{r.X}, "y": []int{r.Y}, "down": down, "device_label": "display_0"}
		} else {
			if !keyCode.MatchString(r.Key) {
				return nil, errors.New("按键不受支持")
			}
			typ := "keyup"
			if r.Down {
				typ = "keydown"
			}
			evt = map[string]string{"type": "keyboard", "keycode": r.Key, "event_type": typ}
		}
		data, _ := json.Marshal(evt)
		if err := l.media.input.SendText(string(data)); err != nil {
			return nil, err
		}
		if r.Action == "touch" {
			l.media.touching = r.Down
			l.media.lastX, l.media.lastY = r.X, r.Y
		} else if r.Down {
			l.media.keys[r.Key] = true
		} else {
			delete(l.media.keys, r.Key)
		}
		return true, nil
	default:
		return nil, errors.New("未知操作")
	}
}

func (s *server) removeWaiter(c *client) {
	if i := slices.Index(s.queue, c); i >= 0 {
		s.queue = slices.Delete(s.queue, i, i+1)
		if i == 0 {
			s.claimUntil = time.Now().Add(s.ttl)
		}
	}
}

func parseAccounts(data []byte, proxyAuth bool) ([]account, error) {
	var users []account
	if err := json.Unmarshal(data, &users); err != nil {
		return nil, err
	}
	if len(users) == 0 {
		return nil, errors.New("账号列表为空")
	}
	names := map[string]bool{}
	hashes := map[string]bool{}
	for _, a := range users {
		d, err := hex.DecodeString(a.SHA256)
		invalidKey := err != nil || len(d) != 32 || hex.EncodeToString(d) != a.SHA256 || hashes[a.SHA256]
		if a.Name == "" || names[a.Name] || (!proxyAuth && invalidKey) || (a.Role != "user" && a.Role != "admin") {
			return nil, errors.New("账号配置无效或重复")
		}
		names[a.Name] = true
		hashes[a.SHA256] = true
	}
	return users, nil
}

// revokeUser immediately evicts all active WebSocket connections, queue positions,
// uploads, and active WebRTC leases belonging to username.
func (s *server) revokeUser(username, reason string) int {
	username = strings.TrimSpace(username)
	if username == "" {
		return 0
	}
	if reason == "" {
		reason = "revoked"
	}
	var targets []*client
	var sockets []*websocket.Conn
	s.mu.Lock()
	for i := len(s.queue) - 1; i >= 0; i-- {
		if s.queue[i].name == username {
			s.removeWaiter(s.queue[i])
		}
	}
	if s.current != nil && s.current.owner != nil && s.current.owner.name == username {
		s.releaseLocked(reason)
	}
	for c, ws := range s.conns {
		if c.name == username {
			c.revoked = true
			targets = append(targets, c)
			if ws != nil {
				sockets = append(sockets, ws)
			}
			delete(s.conns, c)
		}
	}
	s.mu.Unlock()
	for _, c := range targets {
		c.abortUpload()
	}
	for _, ws := range sockets {
		_ = ws.WriteControl(
			websocket.CloseMessage,
			websocket.FormatCloseMessage(websocket.ClosePolicyViolation, "身份会话已撤销"),
			time.Now().Add(time.Second),
		)
		_ = ws.Close()
	}
	return len(targets)
}

func (s *server) reloadAccountsFromDisk() (int, error) {
	if s.accountsPath == "" {
		return 0, errors.New("未配置账号清单路径")
	}
	data, err := os.ReadFile(s.accountsPath)
	if err != nil {
		return 0, err
	}
	updated, err := parseAccounts(data, s.proxyAuth)
	if err != nil {
		return 0, err
	}
	allowed := make(map[string]string, len(updated))
	for _, a := range updated {
		allowed[a.Name] = a.Role
	}
	var toRevoke []string
	s.mu.Lock()
	s.users = updated
	seen := map[string]bool{}
	for c := range s.conns {
		if c.name == "" || seen[c.name] {
			continue
		}
		role, ok := allowed[c.name]
		if !ok || role != c.role {
			seen[c.name] = true
			toRevoke = append(toRevoke, c.name)
		}
	}
	s.mu.Unlock()
	evicted := 0
	for _, u := range toRevoke {
		evicted += s.revokeUser(u, "account_revoked")
	}
	return evicted, nil
}

func (s *server) proxyRevokeHandler(w http.ResponseWriter, r *http.Request) {
	if !s.proxyAuth || r.Header.Get("X-CF-Proxy-Control") != "1" {
		http.Error(w, "禁止访问", http.StatusForbidden)
		return
	}
	if r.Method != http.MethodPost {
		http.Error(w, "需要 POST", http.StatusMethodNotAllowed)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 1<<14)
	var body struct {
		User   string `json:"user"`
		Reason string `json:"reason"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil || strings.TrimSpace(body.User) == "" {
		http.Error(w, "参数无效", http.StatusBadRequest)
		return
	}
	evicted := s.revokeUser(body.User, body.Reason)
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"ok": true, "user": body.User, "evicted": evicted})
}

func (s *server) proxyReloadAccountsHandler(w http.ResponseWriter, r *http.Request) {
	if !s.proxyAuth || r.Header.Get("X-CF-Proxy-Control") != "1" {
		http.Error(w, "禁止访问", http.StatusForbidden)
		return
	}
	if r.Method != http.MethodPost {
		http.Error(w, "需要 POST", http.StatusMethodNotAllowed)
		return
	}
	evicted, err := s.reloadAccountsFromDisk()
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"ok": true, "evicted": evicted})
}

func (s *server) socket(w http.ResponseWriter, r *http.Request) {
	upgrade := websocket.Upgrader{CheckOrigin: func(r *http.Request) bool {
		u, err := url.Parse(r.Header.Get("Origin"))
		return err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Host == r.Host
	}}
	c := &client{}
	if s.proxyAuth {
		id := r.Header.Values("X-CF-Verified-User")
		s.mu.Lock()
		if len(id) == 1 {
			for _, a := range s.users {
				if a.Name == id[0] {
					c.name, c.role = a.Name, a.Role
					break
				}
			}
		}
		s.mu.Unlock()
		if c.name == "" {
			http.Error(w, "未授权的身份", http.StatusForbidden)
			return
		}
	}
	ws, err := upgrade.Upgrade(w, r, nil)
	if err != nil {
		return
	}
	defer ws.Close()
	ws.SetReadLimit(1 << 17)
	s.mu.Lock()
	if s.conns == nil {
		s.conns = make(map[*client]*websocket.Conn)
	}
	s.conns[c] = ws
	s.mu.Unlock()
	defer func() {
		c.abortUpload()
		s.mu.Lock()
		defer s.mu.Unlock()
		delete(s.conns, c)
		s.removeWaiter(c)
		if s.current != nil && s.current.owner == c {
			s.releaseLocked("socket closed")
		}
	}()
	for {
		ws.SetReadDeadline(time.Now().Add(2 * time.Minute))
		var req request
		if err = ws.ReadJSON(&req); err != nil {
			return
		}
		result, err := s.handle(c, req)
		reply := map[string]any{"id": req.ID, "result": result}
		if err != nil {
			reply["error"] = err.Error()
		}
		ws.SetWriteDeadline(time.Now().Add(5 * time.Second))
		if ws.WriteJSON(reply) != nil || (err != nil && c.name == "") {
			return
		}
	}
}

func run() error {
	accounts := flag.String("accounts", "", "JSON account file with names, roles and SHA-256 digests of random login tokens")
	port := flag.Int("port", 8790, "loopback HTTP port")
	mediaPort := flag.Int("media-port", 8791, "loopback ICE TCP port")
	sourceGrace := flag.Duration("source-grace", 0, "retain a healthy private device connection briefly between viewers")
	ttl := flag.Duration("lease", 45*time.Second, "lease duration")
	runDir := flag.String("run", os.Getenv("CF_RUN"), "CVD run directory")
	cli := flag.String("cfctl", "cfctl.py", "path to cfctl.py on the CVD node")
	deviceFlag := flag.String("device", "", "cfctl CVD device name (default auto-detected linux-<N>)")
	cvdIDFlag := flag.String("cvd-id", "", "WebRTC device_id in Cuttlefish signaling server (default auto-detected cvd-<N>)")
	cvdWebRTCPort := flag.Int("cvd-webrtc-port", 0, "Cuttlefish WebRTC signaling port on 127.0.0.1 (default auto-detected)")
	cvdCert := flag.String("cvd-cert", "", "Cuttlefish WebRTC server certificate path (default <run>/usr/share/webrtc/certs/server.crt)")
	proxySocket := flag.String("proxy-socket", "", "serve HTTP only on this private Unix socket, trusting the authenticating proxy")
	proxyLogoutURL := flag.String("proxy-logout-url", "/auth/logout", "sign-out URL navigated by browser in proxy auth mode")
	mediaIP := flag.String("media-ip", "127.0.0.1", "local IPv4 address for ICE TCP")
	advertise := flag.String("advertise-ip", "", "optional client-reachable IPv4 address mapped to the ICE TCP port")
	clusterURL := flag.String("cluster-url", "", "optional cf-cluster coordinator URL for heartbeat registration")
	clusterTokenEnv := flag.String("cluster-token-env", "CF_CLUSTER_NODE_TOKEN", "env var containing cf-cluster node bearer token")
	nodeIDFlag := flag.String("node-id", "", "host identifier reported to cf-cluster (default hostname)")
	publicURLFlag := flag.String("public-url", "", "client-reachable gateway URL reported to cf-cluster")
	hostQuotaFlag := flag.Int("host-quota", 0, "optional per-host active VM quota reported to cf-cluster")
	heartbeatInterval := flag.Duration("heartbeat-interval", 4*time.Second, "heartbeat push interval when -cluster-url is set")
	flag.Parse()
	ip := net.ParseIP(*mediaIP)
	if ip == nil || ip.To4() == nil || ip.IsUnspecified() {
		return errors.New("媒体监听需要具体 IPv4 地址")
	}
	if !ip.IsLoopback() && *proxySocket == "" {
		return errors.New("内网媒体监听需要受信身份代理")
	}
	if *advertise != "" {
		ip := net.ParseIP(*advertise)
		if ip == nil || ip.To4() == nil || ip.IsUnspecified() {
			return errors.New("媒体发布地址无效")
		}
		if *proxySocket == "" && !(ip.IsPrivate() || ip.IsLoopback()) {
			return errors.New("本地凭据模式仅支持回环或私网媒体发布地址")
		}
	}
	if *runDir == "" || *accounts == "" || *ttl < 5*time.Second {
		return errors.New("需要 -run、-accounts 和至少 5 秒的租约")
	}
	if *sourceGrace < 0 || *sourceGrace > time.Minute {
		return errors.New("-source-grace 需要 0 到 1 分钟之间的时长")
	}
	data, err := os.ReadFile(*accounts)
	if err != nil {
		return err
	}
	abs, err := filepath.Abs(*cli)
	if err != nil {
		return err
	}
	if _, err = os.Stat(abs); err != nil {
		return err
	}
	resolvedDevice, resolvedCVDID, resolvedSigPort, err := resolveCVDTarget(*runDir, *deviceFlag, *cvdIDFlag, *cvdWebRTCPort)
	if err != nil {
		return err
	}
	if err = os.Setenv("CF_RUN", *runDir); err != nil {
		return err
	}
	n, guard, err := openNode(*runDir, abs)
	if err != nil {
		return err
	}
	n.device = resolvedDevice
	defer guard.Close()
	s := &server{
		runDir:         *runDir,
		deviceName:     resolvedDevice,
		cvdID:          resolvedCVDID,
		cvdWebRTCPort:  resolvedSigPort,
		explicitCVD:    *cvdIDFlag != "" || *cvdWebRTCPort != 0,
		sourceGrace:    *sourceGrace,
		ttl:            *ttl,
		node:           n,
		proxyAuth:      *proxySocket != "",
		proxyLogoutURL: *proxyLogoutURL,
		accountsPath:   *accounts,
		conns:          make(map[*client]*websocket.Conn),
	}
	parsedUsers, err := parseAccounts(data, s.proxyAuth)
	if err != nil {
		return err
	}
	s.users = parsedUsers
	certPath := *cvdCert
	if certPath == "" {
		certPath = filepath.Join(*runDir, "usr/share/webrtc/certs/server.crt")
	}
	cert, err := os.ReadFile(certPath)
	if err != nil {
		return err
	}
	block, _ := pem.Decode(cert)
	if block == nil || block.Type != "CERTIFICATE" {
		return errors.New("CVD 证书格式无效")
	}
	s.pin = sha256.Sum256(block.Bytes)
	var upSettings, downSettings webrtc.SettingEngine
	upSettings.SetIncludeLoopbackCandidate(true)
	upSettings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	if s.up, err = mediaAPI(upSettings); err != nil {
		return err
	}
	listener, err := net.Listen("tcp4", net.JoinHostPort(*mediaIP, fmt.Sprint(*mediaPort)))
	if err != nil {
		return err
	}
	mux := ice.NewTCPMuxDefault(ice.TCPMuxParams{Listener: listener, ReadBufferSize: 8192})
	defer mux.Close()
	downSettings.SetIncludeLoopbackCandidate(true)
	downSettings.SetIPFilter(func(candidate net.IP) bool { return candidate.Equal(ip) })
	downSettings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeTCP4})
	downSettings.SetICETCPMux(mux)
	if *advertise != "" {
		downSettings.SetNAT1To1IPs([]string{*advertise}, webrtc.ICECandidateTypeHost)
	}
	if s.down, err = mediaAPI(downSettings); err != nil {
		return err
	}
	routes := http.NewServeMux()
	files, err := fs.Sub(ui, "ui")
	if err != nil {
		return err
	}
	routes.Handle("/", http.FileServer(http.FS(files)))
	routes.HandleFunc("/session", s.socket)
	routes.HandleFunc("/auth/revoke", s.proxyRevokeHandler)
	routes.HandleFunc("/auth/reload-accounts", s.proxyReloadAccountsHandler)
	routes.HandleFunc("/auth-mode", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		resp := map[string]any{"proxy": s.proxyAuth}
		if s.proxyAuth && s.proxyLogoutURL != "" {
			resp["logoutUrl"] = s.proxyLogoutURL
		}
		json.NewEncoder(w).Encode(resp)
	})
	stop := make(chan struct{})
	defer close(stop)
	go func() {
		t := time.NewTicker(200 * time.Millisecond)
		defer t.Stop()
		for {
			select {
			case <-stop:
				return
			case <-t.C:
				s.mu.Lock()
				s.expireLocked()
				s.mu.Unlock()
			}
		}
	}()
	address := fmt.Sprintf("127.0.0.1:%d", *port)
	httpd := http.Server{Addr: address, Handler: routes, ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second}
	var reporter *clusterReporter
	if *clusterURL != "" {
		if *heartbeatInterval < 200*time.Millisecond {
			return errors.New("-heartbeat-interval 过短")
		}
		hostID := strings.TrimSpace(*nodeIDFlag)
		if hostID == "" {
			hostID, _ = os.Hostname()
			if hostID == "" {
				hostID = "node-1"
			}
		}
		pubURL := strings.TrimSpace(*publicURLFlag)
		if pubURL == "" {
			pubURL = fmt.Sprintf("http://127.0.0.1:%d", *port)
		}
		advHost := *mediaIP
		if *advertise != "" {
			advHost = *advertise
		}
		reporter = &clusterReporter{
			url:       strings.TrimRight(*clusterURL, "/"),
			token:     os.Getenv(*clusterTokenEnv),
			nodeID:    hostID,
			publicURL: pubURL,
			mediaAddr: net.JoinHostPort(advHost, fmt.Sprint(*mediaPort)),
			hostQuota: *hostQuotaFlag,
			client:    &http.Client{Timeout: 5 * time.Second},
		}
	}
	go func() {
		n.check()
		if reporter != nil {
			s.pushHeartbeat(context.Background(), reporter)
		}
		interval := 4 * time.Second
		if reporter != nil && *heartbeatInterval < interval {
			interval = *heartbeatInterval
		}
		t := time.NewTicker(interval)
		defer t.Stop()
		for {
			select {
			case <-stop:
				return
			case <-t.C:
				n.check()
				if reporter != nil {
					s.pushHeartbeat(context.Background(), reporter)
				}
			}
		}
	}()
	mediaAddress := listener.Addr()
	if s.proxyAuth {
		if !filepath.IsAbs(*proxySocket) {
			return errors.New("代理套接字需要绝对路径")
		}
		dir, err := os.Stat(filepath.Dir(*proxySocket))
		if err != nil || !dir.IsDir() || dir.Mode().Perm()&0077 != 0 {
			return errors.New("代理套接字父目录需要 0700 权限")
		}
		listener, err := net.Listen("unix", *proxySocket)
		if err != nil {
			return err
		}
		defer listener.Close()
		if err = os.Chmod(*proxySocket, 0600); err != nil {
			return err
		}
		log.Printf("gateway listening on %s, media on %s", *proxySocket, mediaAddress)
		return httpd.Serve(listener)
	}
	log.Printf("gateway listening on %s, media on %s", address, mediaAddress)
	return httpd.ListenAndServe()
}
func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}
