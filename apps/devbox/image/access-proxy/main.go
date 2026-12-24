// devbox-access-proxy forwards a request to code-server only when it carries a Cloudflare Access
// JWT for the devbox application: signed by the team's key (RS256), issued by the team, for the
// application's audience, unexpired and, when ACCESS_ALLOWED_EMAILS is set, for one of those
// emails. A request that reaches the origin without passing Access (a missing application, a
// Bypass policy) has no such token and is refused, so a mistake in Access does not expose the
// shell behind code-server. Until ACCESS_TEAM_DOMAIN and ACCESS_AUD are set it refuses every
// request and keeps running, so the rest of the Pod (SSH) stays up.
package main

import (
	"crypto"
	"crypto/rsa"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math/big"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

const (
	// clockSkew is how far the token's times may be off from this host's clock.
	clockSkew = 30 * time.Second
	// keysMaxAge is how long the team's keys are used before they are read again.
	keysMaxAge = time.Hour
	// refetchAfter is the shortest time between two reads of the keys for an unknown kid.
	refetchAfter = 30 * time.Second
)

type config struct {
	listen   string
	upstream *url.URL
	team     string
	aud      string
	emails   map[string]bool
}

func loadConfig(getenv func(string) string) (config, error) {
	c := config{
		listen: valueOr(getenv("ACCESS_PROXY_LISTEN"), ":8081"),
		team:   strings.TrimRight(strings.TrimSpace(getenv("ACCESS_TEAM_DOMAIN")), "/"),
		aud:    strings.TrimSpace(getenv("ACCESS_AUD")),
		emails: map[string]bool{},
	}
	upstream, err := url.Parse(valueOr(getenv("ACCESS_PROXY_UPSTREAM"), "http://127.0.0.1:8080"))
	if err != nil || upstream.Scheme == "" || upstream.Host == "" {
		return c, fmt.Errorf("ACCESS_PROXY_UPSTREAM must be an absolute URL")
	}
	c.upstream = upstream
	if c.team != "" {
		u, err := url.Parse(c.team)
		if err != nil || u.Scheme != "https" || u.Host == "" || (u.Path != "" && u.Path != "/") {
			return c, fmt.Errorf("ACCESS_TEAM_DOMAIN must be https://<team>.cloudflareaccess.com")
		}
	}
	for _, e := range strings.Split(getenv("ACCESS_ALLOWED_EMAILS"), ",") {
		if e = strings.ToLower(strings.TrimSpace(e)); e != "" {
			c.emails[e] = true
		}
	}
	return c, nil
}

func valueOr(v, fallback string) string {
	if v = strings.TrimSpace(v); v != "" {
		return v
	}
	return fallback
}

// verifier checks Access JWTs against the team's published keys.
type verifier struct {
	team   string
	aud    string
	emails map[string]bool
	client *http.Client
	now    func() time.Time

	mu        sync.Mutex
	keys      map[string]*rsa.PublicKey
	fetched   time.Time
	attempted time.Time
}

func newVerifier(c config) *verifier {
	return &verifier{
		team:   c.team,
		aud:    c.aud,
		emails: c.emails,
		client: &http.Client{Timeout: 10 * time.Second},
		now:    time.Now,
	}
}

type jwtHeader struct {
	Alg string `json:"alg"`
	Kid string `json:"kid"`
}

type claims struct {
	Aud   audience `json:"aud"`
	Iss   string   `json:"iss"`
	Exp   *float64 `json:"exp"`
	Nbf   *float64 `json:"nbf"`
	Iat   *float64 `json:"iat"`
	Email string   `json:"email"`
}

// audience is a JWT "aud": one string or a list of them.
type audience []string

func (a *audience) UnmarshalJSON(b []byte) error {
	var one string
	if err := json.Unmarshal(b, &one); err == nil {
		*a = audience{one}
		return nil
	}
	var many []string
	if err := json.Unmarshal(b, &many); err != nil {
		return errors.New("aud is neither a string nor a list of strings")
	}
	*a = many
	return nil
}

// verify returns the token's email when the token is valid for this application.
func (v *verifier) verify(token string) (string, error) {
	if token == "" {
		return "", errors.New("no Access token")
	}
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return "", errors.New("malformed token")
	}
	var h jwtHeader
	if err := decodeSegment(parts[0], &h); err != nil {
		return "", fmt.Errorf("header: %w", err)
	}
	if h.Alg != "RS256" {
		return "", fmt.Errorf("unexpected alg %q", h.Alg)
	}
	sig, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		return "", errors.New("malformed signature")
	}
	key, err := v.key(h.Kid)
	if err != nil {
		return "", err
	}
	digest := sha256.Sum256([]byte(parts[0] + "." + parts[1]))
	if err := rsa.VerifyPKCS1v15(key, crypto.SHA256, digest[:], sig); err != nil {
		return "", errors.New("bad signature")
	}
	var c claims
	if err := decodeSegment(parts[1], &c); err != nil {
		return "", fmt.Errorf("claims: %w", err)
	}
	if c.Iss != v.team {
		return "", fmt.Errorf("unexpected issuer %q", c.Iss)
	}
	if !contains(c.Aud, v.aud) {
		return "", errors.New("token is for another application")
	}
	now := v.now()
	if c.Exp == nil || now.After(unix(*c.Exp).Add(clockSkew)) {
		return "", errors.New("token expired")
	}
	if c.Nbf != nil && now.Add(clockSkew).Before(unix(*c.Nbf)) {
		return "", errors.New("token not valid yet")
	}
	if c.Iat != nil && now.Add(clockSkew).Before(unix(*c.Iat)) {
		return "", errors.New("token issued in the future")
	}
	email := strings.ToLower(c.Email)
	if len(v.emails) > 0 && !v.emails[email] {
		return "", fmt.Errorf("email %q is not allowed", email)
	}
	return email, nil
}

func decodeSegment(s string, into any) error {
	b, err := base64.RawURLEncoding.DecodeString(s)
	if err != nil {
		return errors.New("not base64url")
	}
	return json.Unmarshal(b, into)
}

func unix(seconds float64) time.Time {
	return time.Unix(0, int64(seconds*float64(time.Second)))
}

func contains(list []string, want string) bool {
	for _, s := range list {
		if s == want {
			return true
		}
	}
	return false
}

// key returns the team's key `kid`. The keys are read again when they are older than keysMaxAge
// or the kid is unknown (Access rotates its keys), at most once every refetchAfter, so tokens with
// made-up kids cannot make this proxy read them on every request.
func (v *verifier) key(kid string) (*rsa.PublicKey, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	now := v.now()
	k, ok := v.keys[kid]
	stale := v.keys == nil || now.Sub(v.fetched) > keysMaxAge
	if (stale || !ok) && (v.attempted.IsZero() || now.Sub(v.attempted) >= refetchAfter) {
		v.attempted = now
		keys, err := v.fetchKeys()
		if err == nil {
			v.keys, v.fetched = keys, now
			k, ok = v.keys[kid]
		} else if !ok {
			return nil, fmt.Errorf("reading the team's keys: %w", err)
		}
	}
	if !ok {
		return nil, fmt.Errorf("unknown kid %q", kid)
	}
	return k, nil
}

type jwks struct {
	Keys []struct {
		Kid string `json:"kid"`
		Kty string `json:"kty"`
		N   string `json:"n"`
		E   string `json:"e"`
	} `json:"keys"`
}

func (v *verifier) fetchKeys() (map[string]*rsa.PublicKey, error) {
	resp, err := v.client.Get(v.team + "/cdn-cgi/access/certs")
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("status %d", resp.StatusCode)
	}
	var set jwks
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&set); err != nil {
		return nil, err
	}
	keys := map[string]*rsa.PublicKey{}
	for _, k := range set.Keys {
		if k.Kty != "RSA" || k.Kid == "" {
			continue
		}
		n, err1 := base64.RawURLEncoding.DecodeString(k.N)
		e, err2 := base64.RawURLEncoding.DecodeString(k.E)
		if err1 != nil || err2 != nil || len(e) == 0 || len(e) > 4 {
			continue
		}
		keys[k.Kid] = &rsa.PublicKey{N: new(big.Int).SetBytes(n), E: int(new(big.Int).SetBytes(e).Int64())}
	}
	if len(keys) == 0 {
		return nil, errors.New("no RSA keys")
	}
	return keys, nil
}

type proxy struct {
	verifier *verifier
	upstream http.Handler
}

func newProxy(c config) *proxy {
	rp := httputil.NewSingleHostReverseProxy(c.upstream)
	rp.FlushInterval = -1
	p := &proxy{upstream: rp}
	if c.team != "" && c.aud != "" {
		p.verifier = newVerifier(c)
	}
	return p
}

func (p *proxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if p.verifier == nil {
		http.Error(w, "devbox: Cloudflare Access is not configured", http.StatusServiceUnavailable)
		return
	}
	token := r.Header.Get("Cf-Access-Jwt-Assertion")
	if token == "" {
		if c, err := r.Cookie("CF_Authorization"); err == nil {
			token = c.Value
		}
	}
	if _, err := p.verifier.verify(token); err != nil {
		log.Printf("refused %s %s from %s: %v", r.Method, r.URL.Path, r.Header.Get("Cf-Connecting-Ip"), err)
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	p.upstream.ServeHTTP(w, r)
}

func main() {
	c, err := loadConfig(os.Getenv)
	if err != nil {
		log.Fatal(err)
	}
	p := newProxy(c)
	if p.verifier == nil {
		log.Printf("ACCESS_TEAM_DOMAIN or ACCESS_AUD is empty: refusing every request")
	} else {
		log.Printf("forwarding to %s for audience %s of %s (%d allowed emails)", c.upstream, c.aud, c.team, len(c.emails))
	}
	srv := &http.Server{Addr: c.listen, Handler: p, ReadHeaderTimeout: 10 * time.Second}
	log.Fatal(srv.ListenAndServe())
}
