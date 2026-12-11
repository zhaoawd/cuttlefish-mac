package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

// inMemoryOIDC implements a minimal standards-compliant OIDC Discovery + Auth + Token (PKCE S256) + UserInfo server
// without requiring TCP socket binds so tests run 100% sandboxed.
type inMemoryOIDC struct {
	issuer   string
	mu       sync.Mutex
	codes    map[string]struct{ user, challenge string }
	tokens   map[string]string
	nextUser string
}

func newInMemoryOIDC(issuer string) *inMemoryOIDC {
	return &inMemoryOIDC{
		issuer:   issuer,
		codes:    make(map[string]struct{ user, challenge string }),
		tokens:   make(map[string]string),
		nextUser: "alice",
	}
}

func (m *inMemoryOIDC) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	switch r.URL.Path {
	case "/.well-known/openid-configuration":
		_ = json.NewEncoder(w).Encode(oidcDiscovery{
			Issuer:                m.issuer,
			AuthorizationEndpoint: m.issuer + "/authorize",
			TokenEndpoint:         m.issuer + "/token",
			UserinfoEndpoint:      m.issuer + "/userinfo",
			EndSessionEndpoint:    m.issuer + "/logout",
		})
	case "/authorize":
		q := r.URL.Query()
		code := "code-" + q.Get("state")
		m.mu.Lock()
		m.codes[code] = struct{ user, challenge string }{user: m.nextUser, challenge: q.Get("code_challenge")}
		m.mu.Unlock()
		cb, _ := url.Parse(q.Get("redirect_uri"))
		cq := cb.Query()
		cq.Set("code", code)
		cq.Set("state", q.Get("state"))
		cb.RawQuery = cq.Encode()
		http.Redirect(w, r, cb.String(), http.StatusFound)
	case "/token":
		_ = r.ParseForm()
		code := r.Form.Get("code")
		verifier := r.Form.Get("code_verifier")
		m.mu.Lock()
		entry, ok := m.codes[code]
		delete(m.codes, code)
		if !ok || pkceChallenge(verifier) != entry.challenge {
			m.mu.Unlock()
			http.Error(w, "invalid_grant", http.StatusBadRequest)
			return
		}
		tok := "tok-" + code
		m.tokens[tok] = entry.user
		m.mu.Unlock()
		_ = json.NewEncoder(w).Encode(map[string]string{"access_token": tok, "token_type": "Bearer"})
	case "/userinfo":
		tok := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
		m.mu.Lock()
		user, ok := m.tokens[tok]
		m.mu.Unlock()
		if !ok {
			http.Error(w, "invalid_token", http.StatusUnauthorized)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"sub":                "uid-" + user,
			"preferred_username": user,
			"email":              user + "@team.internal",
		})
	default:
		http.NotFound(w, r)
	}
}

func TestOIDCLoginHeaderSanitizationLogoutAndRealTimeRevocation(t *testing.T) {
	idp := newInMemoryOIDC("https://idp.internal")
	idpClient := &http.Client{
		Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
			rec := httptest.NewRecorder()
			idp.ServeHTTP(rec, req)
			return rec.Result(), nil
		}),
	}

	var mu sync.Mutex
	var upstreamUsers []string
	var revokedUsers []string
	upstream := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/auth/revoke" {
			if r.Header.Get("X-CF-Proxy-Control") != "1" {
				http.Error(w, "forbidden", http.StatusForbidden)
				return
			}
			var body struct{ User string }
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			revokedUsers = append(revokedUsers, body.User)
			mu.Unlock()
			w.WriteHeader(http.StatusOK)
			return
		}
		mu.Lock()
		upstreamUsers = append(upstreamUsers, strings.Join(r.Header.Values("X-CF-Verified-User"), ","))
		mu.Unlock()
		w.WriteHeader(http.StatusOK)
		_, _ = io.WriteString(w, "ok:"+r.Header.Get("X-CF-Verified-User"))
	})

	disc, err := DiscoverOIDC(t.Context(), idpClient, "https://idp.internal")
	if err != nil {
		t.Fatal(err)
	}
	proxy, err := NewIDPProxy(ProxyConfig{
		Discovery:       disc,
		ClientID:        "cf-web",
		RedirectURL:     "https://phone.internal/auth/callback",
		RevokeToken:     "revoke-secret",
		HTTPClient:      idpClient,
		UpstreamHandler: upstream,
	})
	if err != nil {
		t.Fatal(err)
	}

	// 1. Unauthenticated /session is rejected with 401; internal /auth/revoke is blocked with 403;
	// spoofed X-CF-Verified-User cannot bypass login!
	req := httptest.NewRequest(http.MethodGet, "https://phone.internal/session", nil)
	req.Header.Set("X-CF-Verified-User", "admin")
	rec := httptest.NewRecorder()
	proxy.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 on unauthenticated /session, got %d", rec.Code)
	}

	ctrlAttempt := httptest.NewRequest(http.MethodPost, "https://phone.internal/auth/revoke", strings.NewReader(`{"user":"alice"}`))
	ctrlAttempt.Header.Set("X-CF-Proxy-Control", "1")
	ctrlRec := httptest.NewRecorder()
	proxy.ServeHTTP(ctrlRec, ctrlAttempt)
	if ctrlRec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 on external /auth/revoke, got %d", ctrlRec.Code)
	}

	// 2. Browser visits / -> redirected to OIDC /authorize -> /auth/callback -> sets signed session cookie.
	loginReq := httptest.NewRequest(http.MethodGet, "https://phone.internal/", nil)
	loginReq.RemoteAddr = "192.168.10.25:54321"
	loginRec := httptest.NewRecorder()
	proxy.ServeHTTP(loginRec, loginReq)
	if loginRec.Code != http.StatusFound {
		t.Fatalf("expected 302 to IdP authorize, got %d", loginRec.Code)
	}
	authLoc := loginRec.Header().Get("Location")
	idpReq := httptest.NewRequest(http.MethodGet, authLoc, nil)
	idpRec := httptest.NewRecorder()
	idp.ServeHTTP(idpRec, idpReq)
	if idpRec.Code != http.StatusFound {
		t.Fatalf("expected 302 from IdP authorize, got %d", idpRec.Code)
	}

	cbReq := httptest.NewRequest(http.MethodGet, idpRec.Header().Get("Location"), nil)
	txn := loginRec.Result().Cookies()[0]
	otherBrowser := httptest.NewRecorder()
	proxy.ServeHTTP(otherBrowser, loginReq)
	for _, binding := range []*http.Cookie{nil, otherBrowser.Result().Cookies()[0]} {
		unbound := cbReq.Clone(t.Context())
		if binding != nil {
			unbound.AddCookie(&http.Cookie{Name: txn.Name, Value: binding.Value})
		}
		res := httptest.NewRecorder()
		proxy.ServeHTTP(res, unbound)
		if res.Code != http.StatusBadRequest || len(res.Result().Cookies()) != 0 {
			t.Fatal("callback accepted an unbound login transaction")
		}
	}
	cbReq.AddCookie(txn)
	cbReq.RemoteAddr = "192.168.10.25:54321"
	cbRec := httptest.NewRecorder()
	proxy.ServeHTTP(cbRec, cbReq)
	if cbRec.Code != http.StatusFound {
		t.Fatalf("callback failed: %d %s", cbRec.Code, cbRec.Body.String())
	}
	var cookies []*http.Cookie
	var cleared bool
	for _, cookie := range cbRec.Result().Cookies() {
		if cookie.Name == sessionCookieName {
			cookies = append(cookies, cookie)
		} else if cookie.Name == txn.Name && cookie.MaxAge < 0 && cookie.Path == txn.Path {
			cleared = true
		}
	}
	replayed := httptest.NewRecorder()
	proxy.ServeHTTP(replayed, cbReq)
	if !cleared || replayed.Code != http.StatusBadRequest {
		t.Fatal("login transaction must be single use")
	}
	if len(cookies) != 1 || cookies[0].Name != sessionCookieName {
		t.Fatalf("expected session cookie, got %+v", cookies)
	}
	if !proxy.IsAuthenticatedClientIP("192.168.10.25") || proxy.IsAuthenticatedClientIP("192.168.10.99") {
		t.Fatal("media client IP authentication tracking mismatch")
	}

	// 3. Authenticated request with spoofed X-CF-Verified-User: admin is sanitized to verified user "alice"!
	authedReq := httptest.NewRequest(http.MethodGet, "https://phone.internal/", nil)
	authedReq.RemoteAddr = "192.168.10.25:54321"
	authedReq.AddCookie(cookies[0])
	authedReq.Header.Set("X-CF-Verified-User", "admin")
	authedRec := httptest.NewRecorder()
	proxy.ServeHTTP(authedRec, authedReq)
	if authedRec.Code != http.StatusOK || authedRec.Body.String() != "ok:alice" {
		t.Fatalf("unexpected proxied response: %d %q", authedRec.Code, authedRec.Body.String())
	}

	// 4. Backchannel revocation from team IdP revokes Alice's cookie, removes IP from media gate, and triggers upstream /auth/revoke!
	revBody := bytes.NewBufferString(`{"user":"alice","reason":"team_offboarding"}`)
	revReq := httptest.NewRequest(http.MethodPost, "https://phone.internal/auth/backchannel-revoke", revBody)
	revReq.Header.Set("Authorization", "Bearer revoke-secret")
	revRec := httptest.NewRecorder()
	proxy.ServeHTTP(revRec, revReq)
	if revRec.Code != http.StatusOK {
		t.Fatalf("backchannel revoke failed: %d %s", revRec.Code, revRec.Body.String())
	}
	if proxy.IsAuthenticatedClientIP("192.168.10.25") {
		t.Fatal("revoked user IP still authorized for media gate")
	}
	mu.Lock()
	gotRevoked := append([]string(nil), revokedUsers...)
	mu.Unlock()
	if len(gotRevoked) != 1 || gotRevoked[0] != "alice" {
		t.Fatalf("expected upstream revoke for alice, got %v", gotRevoked)
	}

	// Reuse of Alice's old session cookie on /session is immediately rejected with 401!
	staleWS := httptest.NewRequest(http.MethodGet, "https://phone.internal/session", nil)
	staleWS.AddCookie(cookies[0])
	staleRec := httptest.NewRecorder()
	proxy.ServeHTTP(staleRec, staleWS)
	if staleRec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 after revocation, got %d", staleRec.Code)
	}
}

func TestConfiguredIdentityClaim(t *testing.T) {
	for _, tc := range []struct{ claim, want string }{{"employee_id", ""}, {"sub", "uid-alice"}} {
		t.Run(tc.claim, func(t *testing.T) {
			idp := newInMemoryOIDC("https://idp.internal")
			client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
				rec := httptest.NewRecorder()
				idp.ServeHTTP(rec, r)
				return rec.Result(), nil
			})}
			disc, err := DiscoverOIDC(t.Context(), client, idp.issuer)
			if err != nil {
				t.Fatal(err)
			}
			proxy, err := NewIDPProxy(ProxyConfig{Discovery: disc, HTTPClient: client, UserClaim: tc.claim,
				RedirectURL: "https://phone.internal/auth/callback"})
			if err != nil {
				t.Fatal(err)
			}
			start, auth, callback := httptest.NewRecorder(), httptest.NewRecorder(), httptest.NewRecorder()
			proxy.ServeHTTP(start, httptest.NewRequest("GET", "https://phone.internal/", nil))
			idp.ServeHTTP(auth, httptest.NewRequest("GET", start.Header().Get("Location"), nil))
			req := httptest.NewRequest("GET", auth.Header().Get("Location"), nil)
			req.AddCookie(start.Result().Cookies()[0])
			proxy.ServeHTTP(callback, req)
			if tc.want == "" {
				if callback.Code != http.StatusForbidden || len(proxy.sessions) != 0 {
					t.Fatal("missing configured claim created a session")
				}
				return
			}
			if callback.Code != http.StatusFound || len(proxy.sessions) != 1 {
				t.Fatal("expected one session")
			}
			for _, session := range proxy.sessions {
				if session.User != tc.want {
					t.Fatalf("identity = %q, want %q", session.User, tc.want)
				}
			}
		})
	}
}
