package main

import (
	"bufio"
	"crypto"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const aud = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

type team struct {
	t       *testing.T
	server  *httptest.Server
	keys    map[string]*rsa.PrivateKey
	fetches atomic.Int32
}

func newTeam(t *testing.T, kids ...string) *team {
	tm := &team{t: t, keys: map[string]*rsa.PrivateKey{}}
	for _, kid := range kids {
		tm.addKey(kid)
	}
	tm.server = httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/cdn-cgi/access/certs" {
			http.NotFound(w, r)
			return
		}
		tm.fetches.Add(1)
		var set jwks
		for kid, k := range tm.keys {
			set.Keys = append(set.Keys, struct {
				Kid string `json:"kid"`
				Kty string `json:"kty"`
				N   string `json:"n"`
				E   string `json:"e"`
			}{kid, "RSA", b64(k.N.Bytes()), b64(big.NewInt(int64(k.E)).Bytes())})
		}
		_ = json.NewEncoder(w).Encode(set)
	}))
	t.Cleanup(tm.server.Close)
	return tm
}

func (tm *team) addKey(kid string) {
	k, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		tm.t.Fatal(err)
	}
	tm.keys[kid] = k
}

func b64(b []byte) string { return base64.RawURLEncoding.EncodeToString(b) }

func (tm *team) token(kid string, header map[string]any, c map[string]any) string {
	h := map[string]any{"alg": "RS256", "kid": kid, "typ": "JWT"}
	for k, v := range header {
		h[k] = v
	}
	hb, _ := json.Marshal(h)
	cb, _ := json.Marshal(c)
	signing := b64(hb) + "." + b64(cb)
	digest := sha256.Sum256([]byte(signing))
	sig, err := rsa.SignPKCS1v15(rand.Reader, tm.keys[kid], crypto.SHA256, digest[:])
	if err != nil {
		tm.t.Fatal(err)
	}
	return signing + "." + b64(sig)
}

func (tm *team) claims(overrides map[string]any) map[string]any {
	now := time.Now().Unix()
	c := map[string]any{
		"aud":   []string{aud},
		"iss":   tm.server.URL,
		"exp":   now + 3600,
		"nbf":   now - 10,
		"iat":   now - 10,
		"email": "Me@Example.com",
		"sub":   "user",
	}
	for k, v := range overrides {
		if v == nil {
			delete(c, k)
		} else {
			c[k] = v
		}
	}
	return c
}

// setup returns a proxy for the team in front of an upstream that answers "upstream".
func setup(t *testing.T, tm *team, env map[string]string) *httptest.Server {
	t.Helper()
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "upstream "+r.Host)
	}))
	t.Cleanup(upstream.Close)
	base := map[string]string{
		"ACCESS_TEAM_DOMAIN":    tm.server.URL,
		"ACCESS_AUD":            aud,
		"ACCESS_PROXY_UPSTREAM": upstream.URL,
	}
	for k, v := range env {
		base[k] = v
	}
	c, err := loadConfig(func(k string) string { return base[k] })
	if err != nil {
		t.Fatal(err)
	}
	p := newProxy(c)
	if p.verifier != nil {
		p.verifier.client = tm.server.Client()
	}
	front := httptest.NewServer(p)
	t.Cleanup(front.Close)
	return front
}

func get(t *testing.T, url string, header, cookie string) (int, string) {
	t.Helper()
	req, _ := http.NewRequest(http.MethodGet, url, nil)
	req.Host = "code.example.com"
	if header != "" {
		req.Header.Set("Cf-Access-Jwt-Assertion", header)
	}
	if cookie != "" {
		req.AddCookie(&http.Cookie{Name: "CF_Authorization", Value: cookie})
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b)
}

func TestValidTokenIsForwardedWithTheOriginalHost(t *testing.T) {
	tm := newTeam(t, "k1")
	front := setup(t, tm, nil)
	status, body := get(t, front.URL+"/", tm.token("k1", nil, tm.claims(nil)), "")
	if status != http.StatusOK || body != "upstream code.example.com" {
		t.Fatalf("got %d %q", status, body)
	}
}

func TestCookieIsAccepted(t *testing.T) {
	tm := newTeam(t, "k1")
	front := setup(t, tm, nil)
	status, _ := get(t, front.URL+"/", "", tm.token("k1", nil, tm.claims(map[string]any{"aud": aud})))
	if status != http.StatusOK {
		t.Fatalf("got %d", status)
	}
}

func TestRefused(t *testing.T) {
	tm := newTeam(t, "k1")
	other := newTeam(t, "k1")
	front := setup(t, tm, map[string]string{"ACCESS_ALLOWED_EMAILS": " me@example.com , second@example.com"})
	now := time.Now().Unix()
	valid := tm.token("k1", nil, tm.claims(nil))
	parts := strings.Split(valid, ".")
	cases := map[string]string{
		"no token":         "",
		"malformed":        "abc.def",
		"other app":        tm.token("k1", nil, tm.claims(map[string]any{"aud": []string{"other"}})),
		"no aud":           tm.token("k1", nil, tm.claims(map[string]any{"aud": nil})),
		"other issuer":     tm.token("k1", nil, tm.claims(map[string]any{"iss": "https://evil.cloudflareaccess.com"})),
		"expired":          tm.token("k1", nil, tm.claims(map[string]any{"exp": now - 120})),
		"no exp":           tm.token("k1", nil, tm.claims(map[string]any{"exp": nil})),
		"not yet valid":    tm.token("k1", nil, tm.claims(map[string]any{"nbf": now + 600})),
		"issued in future": tm.token("k1", nil, tm.claims(map[string]any{"iat": now + 600})),
		"other email":      tm.token("k1", nil, tm.claims(map[string]any{"email": "someone@example.com"})),
		"other team's key": other.token("k1", nil, other.claims(map[string]any{"iss": tm.server.URL})),
		"unknown kid":      tm.token("k1", map[string]any{"kid": "nope"}, tm.claims(nil)),
		"alg none":         b64([]byte(`{"alg":"none","kid":"k1"}`)) + "." + parts[1] + ".",
		"alg HS256":        b64([]byte(`{"alg":"HS256","kid":"k1"}`)) + "." + parts[1] + "." + parts[2],
		"claims swapped":   parts[0] + "." + b64([]byte(`{"aud":"`+aud+`","iss":"`+tm.server.URL+`","exp":9999999999,"email":"me@example.com"}`)) + "." + parts[2],
	}
	for name, token := range cases {
		t.Run(name, func(t *testing.T) {
			status, body := get(t, front.URL+"/", token, "")
			if status != http.StatusForbidden || strings.Contains(body, "upstream") {
				t.Fatalf("got %d %q", status, body)
			}
		})
	}
	if status, _ := get(t, front.URL+"/", valid, ""); status != http.StatusOK {
		t.Fatalf("an allowed email (in another case) is refused: %d", status)
	}
}

func TestUnconfiguredRefusesEverything(t *testing.T) {
	tm := newTeam(t, "k1")
	front := setup(t, tm, map[string]string{"ACCESS_AUD": " "})
	status, body := get(t, front.URL+"/", tm.token("k1", nil, tm.claims(nil)), "")
	if status != http.StatusServiceUnavailable || strings.Contains(body, "upstream") {
		t.Fatalf("got %d %q", status, body)
	}
}

func TestRotatedKeyIsReadOnceAndMadeUpKidsAreRateLimited(t *testing.T) {
	tm := newTeam(t, "k1")
	front := setup(t, tm, nil)
	if status, _ := get(t, front.URL+"/", tm.token("k1", nil, tm.claims(nil)), ""); status != http.StatusOK {
		t.Fatalf("first token: %d", status)
	}
	tm.addKey("k2")
	// Within refetchAfter of the first read the new kid is unknown and the keys are not read again.
	if status, _ := get(t, front.URL+"/", tm.token("k2", nil, tm.claims(nil)), ""); status != http.StatusForbidden {
		t.Fatalf("new kid before refetchAfter: %d", status)
	}
	for i := 0; i < 5; i++ {
		get(t, front.URL+"/", tm.token("k1", map[string]any{"kid": fmt.Sprintf("x%d", i)}, tm.claims(nil)), "")
	}
	if n := tm.fetches.Load(); n != 1 {
		t.Fatalf("keys read %d times, want 1", n)
	}
}

func TestRotatedKeyAfterRefetchInterval(t *testing.T) {
	tm := newTeam(t, "k1")
	c, _ := loadConfig(func(k string) string {
		return map[string]string{"ACCESS_TEAM_DOMAIN": tm.server.URL, "ACCESS_AUD": aud}[k]
	})
	v := newVerifier(c)
	v.client = tm.server.Client()
	clock := time.Now()
	v.now = func() time.Time { return clock }
	if _, err := v.verify(tm.token("k1", nil, tm.claims(nil))); err != nil {
		t.Fatal(err)
	}
	tm.addKey("k2")
	clock = clock.Add(refetchAfter + time.Second)
	if _, err := v.verify(tm.token("k2", nil, tm.claims(nil))); err != nil {
		t.Fatalf("rotated key: %v", err)
	}
}

func TestWebSocketUpgradeIsForwarded(t *testing.T) {
	tm := newTeam(t, "k1")
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Upgrade") != "websocket" {
			http.Error(w, "no upgrade", http.StatusBadRequest)
			return
		}
		conn, rw, err := w.(http.Hijacker).Hijack()
		if err != nil {
			return
		}
		defer conn.Close()
		fmt.Fprint(rw, "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
		rw.Flush()
		line, _ := rw.ReadString('\n')
		fmt.Fprint(rw, "echo "+line)
		rw.Flush()
	}))
	defer upstream.Close()
	c, _ := loadConfig(func(k string) string {
		return map[string]string{"ACCESS_TEAM_DOMAIN": tm.server.URL, "ACCESS_AUD": aud, "ACCESS_PROXY_UPSTREAM": upstream.URL}[k]
	})
	p := newProxy(c)
	p.verifier.client = tm.server.Client()
	front := httptest.NewServer(p)
	defer front.Close()

	u, _ := url.Parse(front.URL)
	conn, err := net.Dial("tcp", u.Host)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fmt.Fprintf(conn, "GET /ws HTTP/1.1\r\nHost: code.example.com\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nCf-Access-Jwt-Assertion: %s\r\n\r\n", tm.token("k1", nil, tm.claims(nil)))
	r := bufio.NewReader(conn)
	resp, err := http.ReadResponse(r, nil)
	if err != nil {
		t.Fatal(err)
	}
	if resp.StatusCode != http.StatusSwitchingProtocols {
		t.Fatalf("got %d", resp.StatusCode)
	}
	fmt.Fprint(conn, "hello\n")
	line, _ := r.ReadString('\n')
	if line != "echo hello\n" {
		t.Fatalf("got %q", line)
	}
}

func TestConfigValidation(t *testing.T) {
	bad := []map[string]string{
		{"ACCESS_TEAM_DOMAIN": "http://p.cloudflareaccess.com"},
		{"ACCESS_TEAM_DOMAIN": "https://p.cloudflareaccess.com/path"},
		{"ACCESS_PROXY_UPSTREAM": "127.0.0.1:8080"},
	}
	for _, env := range bad {
		if _, err := loadConfig(func(k string) string { return env[k] }); err == nil {
			t.Errorf("%v: no error", env)
		}
	}
	c, err := loadConfig(func(k string) string {
		return map[string]string{"ACCESS_TEAM_DOMAIN": "https://p.cloudflareaccess.com/"}[k]
	})
	if err != nil || c.team != "https://p.cloudflareaccess.com" || c.listen != ":8081" || c.upstream.String() != "http://127.0.0.1:8080" {
		t.Fatalf("defaults: %+v %v", c, err)
	}
}
