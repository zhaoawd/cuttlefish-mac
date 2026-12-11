package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

const sessionCookieName = "cf_idp_session"

type oidcDiscovery struct {
	Issuer                string `json:"issuer"`
	AuthorizationEndpoint string `json:"authorization_endpoint"`
	TokenEndpoint         string `json:"token_endpoint"`
	UserinfoEndpoint      string `json:"userinfo_endpoint"`
	EndSessionEndpoint    string `json:"end_session_endpoint"`
}

type pendingAuth struct {
	BrowserToken string
	Verifier     string
	ReturnURL    string
	ExpiresAt    time.Time
}

type activeSession struct {
	ID        string
	User      string
	ClientIP  string
	ExpiresAt time.Time
}

type ProxyConfig struct {
	Discovery       oidcDiscovery
	ClientID        string
	ClientSecret    string
	RedirectURL     string
	UserClaim       string
	RevokeToken     string
	CookieSecret    []byte
	SessionTTL      time.Duration
	SecureCookie    bool
	HTTPClient      *http.Client
	UpstreamHandler http.Handler // optional in-process handler for unit tests
	UpstreamSocket  string       // Unix domain socket path of cf-shared -proxy-socket
}

type IDPProxy struct {
	cfg      ProxyConfig
	proxy    *httputil.ReverseProxy
	ctrlHTTP *http.Client
	mu       sync.Mutex
	states   map[string]pendingAuth
	sessions map[string]*activeSession
	revoked  map[string]time.Time
	conns    map[string][]io.Closer // user -> active upgraded connections
}

func randomToken(n int) (string, error) {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(b), nil
}

func pkceChallenge(verifier string) string {
	sum := sha256.Sum256([]byte(verifier))
	return base64.RawURLEncoding.EncodeToString(sum[:])
}

func DiscoverOIDC(ctx context.Context, client *http.Client, issuer string) (oidcDiscovery, error) {
	wellKnown := strings.TrimRight(issuer, "/") + "/.well-known/openid-configuration"
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, wellKnown, nil)
	if err != nil {
		return oidcDiscovery{}, err
	}
	resp, err := client.Do(req)
	if err != nil {
		return oidcDiscovery{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return oidcDiscovery{}, fmt.Errorf("OIDC discovery HTTP %d", resp.StatusCode)
	}
	var doc oidcDiscovery
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<16)).Decode(&doc); err != nil {
		return oidcDiscovery{}, err
	}
	if doc.AuthorizationEndpoint == "" || doc.TokenEndpoint == "" || doc.UserinfoEndpoint == "" {
		return oidcDiscovery{}, errors.New("OIDC discovery 缺少必要端点")
	}
	return doc, nil
}

func NewIDPProxy(cfg ProxyConfig) (*IDPProxy, error) {
	if len(cfg.CookieSecret) < 16 {
		secret := make([]byte, 32)
		if _, err := rand.Read(secret); err != nil {
			return nil, err
		}
		cfg.CookieSecret = secret
	}
	if cfg.SessionTTL <= 0 {
		cfg.SessionTTL = 8 * time.Hour
	}
	if cfg.UserClaim == "" {
		cfg.UserClaim = "preferred_username"
	}
	if cfg.HTTPClient == nil {
		cfg.HTTPClient = &http.Client{Timeout: 10 * time.Second}
	}
	p := &IDPProxy{
		cfg:      cfg,
		states:   make(map[string]pendingAuth),
		sessions: make(map[string]*activeSession),
		revoked:  make(map[string]time.Time),
		conns:    make(map[string][]io.Closer),
	}
	if cfg.UpstreamSocket != "" {
		transport := &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", cfg.UpstreamSocket)
			},
		}
		target, _ := url.Parse("http://unix")
		rp := httputil.NewSingleHostReverseProxy(target)
		rp.Transport = transport
		p.proxy = rp
		p.ctrlHTTP = &http.Client{Transport: transport, Timeout: 5 * time.Second}
	}
	return p, nil
}

func (p *IDPProxy) signSessionID(id string) string {
	mac := hmac.New(sha256.New, p.cfg.CookieSecret)
	mac.Write([]byte(id))
	return id + "." + hex.EncodeToString(mac.Sum(nil))
}

func (p *IDPProxy) verifyCookieValue(raw string) (string, bool) {
	id, sigHex, ok := strings.Cut(raw, ".")
	if !ok || id == "" || sigHex == "" {
		return "", false
	}
	mac := hmac.New(sha256.New, p.cfg.CookieSecret)
	mac.Write([]byte(id))
	expected := hex.EncodeToString(mac.Sum(nil))
	if subtle.ConstantTimeCompare([]byte(sigHex), []byte(expected)) != 1 {
		return "", false
	}
	return id, true
}

func clientHostIP(remoteAddr string) string {
	host, _, err := net.SplitHostPort(remoteAddr)
	if err != nil {
		return remoteAddr
	}
	return host
}

func (p *IDPProxy) IsAuthenticatedClientIP(ip string) bool {
	now := time.Now()
	p.mu.Lock()
	defer p.mu.Unlock()
	for id, sess := range p.sessions {
		if !now.Before(sess.ExpiresAt) {
			delete(p.sessions, id)
			continue
		}
		if sess.ClientIP == ip {
			return true
		}
	}
	return false
}

func (p *IDPProxy) authenticatedUser(r *http.Request) (*activeSession, bool) {
	cookie, err := r.Cookie(sessionCookieName)
	if err != nil {
		return nil, false
	}
	id, ok := p.verifyCookieValue(cookie.Value)
	if !ok {
		return nil, false
	}
	now := time.Now()
	p.mu.Lock()
	defer p.mu.Unlock()
	sess, exists := p.sessions[id]
	if !exists || !now.Before(sess.ExpiresAt) {
		delete(p.sessions, id)
		return nil, false
	}
	return sess, true
}

func (p *IDPProxy) notifyUpstreamRevoke(ctx context.Context, user, reason string) error {
	payload, _ := json.Marshal(map[string]string{"user": user, "reason": reason})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://unix/auth/revoke", bytes.NewReader(payload))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-CF-Proxy-Control", "1")
	if p.cfg.UpstreamHandler != nil {
		rec := &discardResponseWriter{header: make(http.Header)}
		p.cfg.UpstreamHandler.ServeHTTP(rec, req)
		if rec.status >= 400 {
			return fmt.Errorf("upstream revoke status %d", rec.status)
		}
		return nil
	}
	if p.ctrlHTTP == nil {
		return nil
	}
	resp, err := p.ctrlHTTP.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return fmt.Errorf("upstream revoke status %d", resp.StatusCode)
	}
	return nil
}

type discardResponseWriter struct {
	header http.Header
	status int
}

func (d *discardResponseWriter) Header() http.Header         { return d.header }
func (d *discardResponseWriter) Write(b []byte) (int, error) { return len(b), nil }
func (d *discardResponseWriter) WriteHeader(code int)        { d.status = code }

// RevokeUser invalidates all proxy sessions for user, closes active hijacked sockets,
// and notifies cf-shared over the private Unix control path.
func (p *IDPProxy) RevokeUser(ctx context.Context, user, reason string) (int, error) {
	user = strings.TrimSpace(user)
	if user == "" {
		return 0, errors.New("需要有效用户名")
	}
	removed := 0
	var closers []io.Closer
	p.mu.Lock()
	p.revoked[user] = time.Now()
	for id, sess := range p.sessions {
		if sess.User == user {
			delete(p.sessions, id)
			removed++
		}
	}
	closers = p.conns[user]
	delete(p.conns, user)
	p.mu.Unlock()
	for _, c := range closers {
		_ = c.Close()
	}
	err := p.notifyUpstreamRevoke(ctx, user, reason)
	return removed, err
}

func (p *IDPProxy) clearCookie(w http.ResponseWriter) {
	http.SetCookie(w, &http.Cookie{
		Name:     sessionCookieName,
		Value:    "",
		Path:     "/",
		MaxAge:   -1,
		HttpOnly: true,
		Secure:   p.cfg.SecureCookie,
		SameSite: http.SameSiteLaxMode,
	})
}

func (p *IDPProxy) startLogin(w http.ResponseWriter, r *http.Request) {
	state, err := randomToken(24)
	if err != nil {
		http.Error(w, "生成登录状态失败", http.StatusInternalServerError)
		return
	}
	verifier, err := randomToken(32)
	if err != nil {
		http.Error(w, "生成 PKCE 失败", http.StatusInternalServerError)
		return
	}
	browserToken, err := randomToken(32)
	if err != nil {
		http.Error(w, "生成登录 Cookie 失败", http.StatusInternalServerError)
		return
	}
	now := time.Now()
	p.mu.Lock()
	for k, v := range p.states {
		if !now.Before(v.ExpiresAt) {
			delete(p.states, k)
		}
	}
	returnURL := r.URL.RequestURI()
	if !strings.HasPrefix(returnURL, "/") || strings.HasPrefix(returnURL, "//") || strings.HasPrefix(returnURL, "/auth/") {
		returnURL = "/"
	}
	p.states[state] = pendingAuth{
		BrowserToken: browserToken,
		Verifier:     verifier,
		ReturnURL:    returnURL,
		ExpiresAt:    now.Add(10 * time.Minute),
	}
	p.mu.Unlock()

	authURL, err := url.Parse(p.cfg.Discovery.AuthorizationEndpoint)
	if err != nil {
		http.Error(w, "IdP 授权地址无效", http.StatusInternalServerError)
		return
	}
	q := authURL.Query()
	q.Set("response_type", "code")
	q.Set("client_id", p.cfg.ClientID)
	q.Set("redirect_uri", p.cfg.RedirectURL)
	q.Set("scope", "openid profile email")
	q.Set("state", state)
	q.Set("code_challenge", pkceChallenge(verifier))
	q.Set("code_challenge_method", "S256")
	authURL.RawQuery = q.Encode()
	http.SetCookie(w, p.loginCookie(state, browserToken, 600))
	http.Redirect(w, r, authURL.String(), http.StatusFound)
}

func (p *IDPProxy) loginCookie(state, value string, maxAge int) *http.Cookie {
	return &http.Cookie{Name: "cf_login_" + state, Value: value, Path: "/auth/callback",
		MaxAge: maxAge, HttpOnly: true, Secure: p.cfg.SecureCookie, SameSite: http.SameSiteLaxMode}
}

func (p *IDPProxy) handleCallback(w http.ResponseWriter, r *http.Request) {
	state := r.URL.Query().Get("state")
	code := r.URL.Query().Get("code")
	if state == "" || code == "" {
		http.Error(w, "缺少 OIDC state 或 code", http.StatusBadRequest)
		return
	}
	cookie := p.loginCookie(state, "", -1)
	binding, err := r.Cookie(cookie.Name)
	if err != nil {
		http.Error(w, "缺少登录事务 Cookie", http.StatusBadRequest)
		return
	}
	p.mu.Lock()
	pending, ok := p.states[state]
	valid := ok && time.Now().Before(pending.ExpiresAt) &&
		subtle.ConstantTimeCompare([]byte(binding.Value), []byte(pending.BrowserToken)) == 1
	if valid {
		delete(p.states, state)
	}
	p.mu.Unlock()
	if !valid {
		http.Error(w, "登录状态已过期或无效", http.StatusBadRequest)
		return
	}

	http.SetCookie(w, cookie)

	form := url.Values{}
	form.Set("grant_type", "authorization_code")
	form.Set("code", code)
	form.Set("redirect_uri", p.cfg.RedirectURL)
	form.Set("client_id", p.cfg.ClientID)
	if p.cfg.ClientSecret != "" {
		form.Set("client_secret", p.cfg.ClientSecret)
	}
	form.Set("code_verifier", pending.Verifier)

	tokenReq, err := http.NewRequestWithContext(r.Context(), http.MethodPost, p.cfg.Discovery.TokenEndpoint, strings.NewReader(form.Encode()))
	if err != nil {
		http.Error(w, "创建令牌请求失败", http.StatusBadGateway)
		return
	}
	tokenReq.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	tokenResp, err := p.cfg.HTTPClient.Do(tokenReq)
	if err != nil {
		http.Error(w, "连接团队身份源失败", http.StatusBadGateway)
		return
	}
	defer tokenResp.Body.Close()
	if tokenResp.StatusCode != http.StatusOK {
		http.Error(w, "身份源拒绝兑换授权码", http.StatusUnauthorized)
		return
	}
	var tok struct {
		AccessToken string `json:"access_token"`
	}
	if err := json.NewDecoder(io.LimitReader(tokenResp.Body, 1<<16)).Decode(&tok); err != nil || tok.AccessToken == "" {
		http.Error(w, "身份源未返回有效 access_token", http.StatusBadGateway)
		return
	}

	infoReq, err := http.NewRequestWithContext(r.Context(), http.MethodGet, p.cfg.Discovery.UserinfoEndpoint, nil)
	if err != nil {
		http.Error(w, "创建用户信息请求失败", http.StatusBadGateway)
		return
	}
	infoReq.Header.Set("Authorization", "Bearer "+tok.AccessToken)
	infoResp, err := p.cfg.HTTPClient.Do(infoReq)
	if err != nil {
		http.Error(w, "查询用户信息失败", http.StatusBadGateway)
		return
	}
	defer infoResp.Body.Close()
	if infoResp.StatusCode != http.StatusOK {
		http.Error(w, "用户信息令牌无效", http.StatusUnauthorized)
		return
	}
	var claims map[string]any
	if err := json.NewDecoder(io.LimitReader(infoResp.Body, 1<<16)).Decode(&claims); err != nil {
		http.Error(w, "解析用户信息失败", http.StatusBadGateway)
		return
	}
	username, _ := claims[p.cfg.UserClaim].(string)
	username = strings.TrimSpace(username)
	if username == "" {
		http.Error(w, "身份源缺少用户标识声明", http.StatusForbidden)
		return
	}

	sessID, err := randomToken(32)
	if err != nil {
		http.Error(w, "创建会话失败", http.StatusInternalServerError)
		return
	}
	p.mu.Lock()
	delete(p.revoked, username)
	p.sessions[sessID] = &activeSession{
		ID:        sessID,
		User:      username,
		ClientIP:  clientHostIP(r.RemoteAddr),
		ExpiresAt: time.Now().Add(p.cfg.SessionTTL),
	}
	p.mu.Unlock()

	http.SetCookie(w, &http.Cookie{
		Name:     sessionCookieName,
		Value:    p.signSessionID(sessID),
		Path:     "/",
		MaxAge:   int(p.cfg.SessionTTL.Seconds()),
		HttpOnly: true,
		Secure:   p.cfg.SecureCookie,
		SameSite: http.SameSiteLaxMode,
	})
	http.Redirect(w, r, pending.ReturnURL, http.StatusFound)
}

func (p *IDPProxy) handleLogout(w http.ResponseWriter, r *http.Request) {
	if sess, ok := p.authenticatedUser(r); ok {
		_, _ = p.RevokeUser(r.Context(), sess.User, "idp_logout")
	}
	p.clearCookie(w)
	if p.cfg.Discovery.EndSessionEndpoint != "" {
		http.Redirect(w, r, p.cfg.Discovery.EndSessionEndpoint, http.StatusFound)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.WriteHeader(http.StatusOK)
	_, _ = io.WriteString(w, `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>已退出登录</title><p id="logged-out">已退出团队身份会话。<a href="/">重新登录</a></p></html>`)
}

func (p *IDPProxy) handleBackchannelRevoke(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "需要 POST", http.StatusMethodNotAllowed)
		return
	}
	const prefix = "Bearer "
	auth := r.Header.Get("Authorization")
	if p.cfg.RevokeToken == "" || !strings.HasPrefix(auth, prefix) ||
		subtle.ConstantTimeCompare([]byte(strings.TrimPrefix(auth, prefix)), []byte(p.cfg.RevokeToken)) != 1 {
		http.Error(w, "撤权凭据无效", http.StatusUnauthorized)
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
	reason := body.Reason
	if reason == "" {
		reason = "idp_revoked"
	}
	removed, err := p.RevokeUser(r.Context(), body.User, reason)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"ok": true, "user": body.User, "sessions_removed": removed})
}

func (p *IDPProxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	// Never allow external clients to invoke internal gateway control paths or spoof headers.
	r.Header.Del("X-CF-Verified-User")
	r.Header.Del("X-CF-Proxy-Control")

	switch r.URL.Path {
	case "/auth/callback":
		p.handleCallback(w, r)
		return
	case "/auth/logout":
		p.handleLogout(w, r)
		return
	case "/auth/backchannel-revoke":
		p.handleBackchannelRevoke(w, r)
		return
	case "/auth/revoke", "/auth/reload-accounts":
		http.Error(w, "内部控制端点禁止外部访问", http.StatusForbidden)
		return
	}

	sess, ok := p.authenticatedUser(r)
	if !ok {
		if r.URL.Path == "/session" || strings.HasPrefix(r.Header.Get("Accept"), "application/json") || r.URL.Path == "/auth-mode" {
			if r.URL.Path == "/session" {
				http.Error(w, "需要团队身份登录", http.StatusUnauthorized)
				return
			}
		}
		p.startLogin(w, r)
		return
	}

	outReq := r.Clone(r.Context())
	outReq.Header.Del("X-CF-Verified-User")
	outReq.Header.Del("X-CF-Proxy-Control")
	outReq.Header.Set("X-CF-Verified-User", sess.User)

	if p.cfg.UpstreamHandler != nil {
		p.cfg.UpstreamHandler.ServeHTTP(w, outReq)
		return
	}
	p.proxy.ServeHTTP(w, outReq)
}

func startMediaGate(listenAddr, backendAddr string, allowCIDR *net.IPNet, proxy *IDPProxy) (net.Listener, error) {
	ln, err := net.Listen("tcp4", listenAddr)
	if err != nil {
		return nil, err
	}
	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			remoteIP := clientHostIP(conn.RemoteAddr().String())
			parsedIP := net.ParseIP(remoteIP)
			allowedByCIDR := allowCIDR == nil || (parsedIP != nil && allowCIDR.Contains(parsedIP))
			if !allowedByCIDR || !proxy.IsAuthenticatedClientIP(remoteIP) {
				_ = conn.Close()
				continue
			}
			go func(c net.Conn) {
				defer c.Close()
				up, err := net.DialTimeout("tcp4", backendAddr, 5*time.Second)
				if err != nil {
					return
				}
				defer up.Close()
				done := make(chan struct{}, 2)
				go func() { _, _ = io.Copy(up, c); done <- struct{}{} }()
				go func() { _, _ = io.Copy(c, up); done <- struct{}{} }()
				<-done
			}(conn)
		}
	}()
	return ln, nil
}

func main() {
	bind := flag.String("bind", "127.0.0.1:9443", "HTTPS/HTTP client-facing listen address")
	certFile := flag.String("cert", "", "TLS certificate file (omit for local loopback HTTP testing)")
	keyFile := flag.String("key", "", "TLS private key file")
	proxySocket := flag.String("proxy-socket", "", "cf-shared private Unix socket path")
	issuer := flag.String("issuer", "", "OIDC IdP issuer base URL")
	clientID := flag.String("client-id", "", "OIDC client_id")
	clientSecretEnv := flag.String("client-secret-env", "CF_IDP_CLIENT_SECRET", "env var holding optional OIDC client_secret")
	redirectURL := flag.String("redirect-url", "", "OIDC redirect_uri (e.g. https://<host>:9443/auth/callback)")
	userClaim := flag.String("user-claim", "preferred_username", "OIDC userinfo claim mapped to X-CF-Verified-User")
	revokeTokenEnv := flag.String("revoke-token-env", "CF_IDP_REVOKE_TOKEN", "env var holding bearer token for /auth/backchannel-revoke")
	insecureIdPTLS := flag.Bool("insecure-idp-tls", false, "skip TLS verification when connecting to a local self-signed test IdP")
	mediaListen := flag.String("media-listen", "", "optional client-facing ICE TCP listen address (e.g. 192.168.1.10:8791)")
	mediaBackend := flag.String("media-backend", "127.0.0.1:8791", "local cf-shared ICE TCP backend address")
	allowCIDRFlag := flag.String("allow-cidr", "", "optional allowed client IPv4 CIDR (e.g. 192.168.1.0/24)")
	flag.Parse()

	if *proxySocket == "" || *issuer == "" || *clientID == "" || *redirectURL == "" {
		log.Fatal("需要 -proxy-socket、-issuer、-client-id 和 -redirect-url")
	}
	var allowNet *net.IPNet
	if *allowCIDRFlag != "" {
		_, parsedNet, err := net.ParseCIDR(*allowCIDRFlag)
		if err != nil {
			log.Fatalf("无效的 -allow-cidr: %v", err)
		}
		allowNet = parsedNet
	}
	httpClient := &http.Client{
		Timeout: 10 * time.Second,
		Transport: &http.Transport{
			TLSClientConfig: &tls.Config{MinVersion: tls.VersionTLS12, InsecureSkipVerify: *insecureIdPTLS},
		},
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	disc, err := DiscoverOIDC(ctx, httpClient, *issuer)
	cancel()
	if err != nil {
		log.Fatalf("OIDC discovery 失败: %v", err)
	}
	idpProxy, err := NewIDPProxy(ProxyConfig{
		Discovery:      disc,
		ClientID:       *clientID,
		ClientSecret:   os.Getenv(*clientSecretEnv),
		RedirectURL:    *redirectURL,
		UserClaim:      *userClaim,
		RevokeToken:    os.Getenv(*revokeTokenEnv),
		SecureCookie:   *certFile != "",
		HTTPClient:     httpClient,
		UpstreamSocket: *proxySocket,
	})
	if err != nil {
		log.Fatal(err)
	}
	if *mediaListen != "" {
		mediaLn, err := startMediaGate(*mediaListen, *mediaBackend, allowNet, idpProxy)
		if err != nil {
			log.Fatalf("媒体门控监听失败: %v", err)
		}
		defer mediaLn.Close()
		log.Printf("cf-idp-proxy media gate listening on %s -> %s", *mediaListen, *mediaBackend)
	}
	var handler http.Handler = idpProxy
	if allowNet != nil {
		base := handler
		handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			ip := net.ParseIP(clientHostIP(r.RemoteAddr))
			if ip == nil || !allowNet.Contains(ip) {
				http.Error(w, "源网段未获授权", http.StatusForbidden)
				return
			}
			base.ServeHTTP(w, r)
		})
	}
	srv := &http.Server{
		Addr:              *bind,
		Handler:           handler,
		ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	log.Printf("cf-idp-proxy listening on %s -> unix:%s (issuer=%s)", *bind, *proxySocket, disc.Issuer)
	if *certFile != "" || *keyFile != "" {
		log.Fatal(srv.ListenAndServeTLS(*certFile, *keyFile))
	}
	log.Fatal(srv.ListenAndServe())
}
