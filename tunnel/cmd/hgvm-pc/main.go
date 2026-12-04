// hgvm-pc: app xem phim HGVM cho Windows.
//
// Một file .exe nhỏ: chạy proxy http://localhost:18093 (localhost là "ngữ cảnh an toàn" -> WebCrypto của trình
// phát web chạy được) rồi mở cửa sổ Edge chế độ app trỏ vào đó. Proxy chọn đường tới web phim:
//   - ở mạng nhà: https://phim.hgvm.io.vn (nối thẳng 192.168.88.243:443 qua Caddy, không cần DNS nội bộ);
//   - ra ngoài: đường hầm riêng NetBird nhúng sẵn (userspace, không cài driver/VPN) -> web phim qua hgvm-gate.
// Đăng nhập lần đầu: tài khoản HGVM -> máy chủ cấp phiên web + mã gia nhập đường hầm (ở nhà cấp ngay, từ Internet
// chờ quản trị duyệt). Đóng cửa sổ là thoát app và tắt đường hầm. Quản trị vẫn dùng website.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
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
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"hgvm/tunnel/core"
)

var Version = "0.1.0" // -ldflags "-X main.Version=..."

const (
	homeSvc   = "http://192.168.88.243:8092" // dịch vụ app (enroll, bản cập nhật) trong mạng nhà
	homeWebIP = "192.168.88.243:443"         // Caddy
	webHost   = "phim.hgvm.io.vn"
	enrollNet = "https://netbird.hgvm.io.vn/hgvm/enroll"
	localPort = 18093
	cookie    = "hgvm_s"
)

// ---------- cấu hình lưu trên máy ----------

type Conf struct {
	Mgmt       string `json:"mgmt"`
	Target     string `json:"target"` // ip:80 của web trong đường hầm
	Token      string `json:"token"`  // phiên web (mã hoá DPAPI trên Windows)
	SetupKey   string `json:"setup_key,omitempty"`
	Registered bool   `json:"registered"`
	User       string `json:"user"`
	Force      bool   `json:"force_tunnel,omitempty"`
}

var (
	dataDir string
	confMu  sync.Mutex
	conf    Conf
)

func confPath() string { return filepath.Join(dataDir, "config.json") }

func loadConf() {
	confMu.Lock()
	defer confMu.Unlock()
	b, err := os.ReadFile(confPath())
	if err != nil {
		return
	}
	var c Conf
	if json.Unmarshal(b, &c) == nil {
		if t, err := unprotect(c.Token); err == nil {
			c.Token = t
		} else {
			c.Token = ""
		}
		if k, err := unprotect(c.SetupKey); err == nil {
			c.SetupKey = k
		}
		conf = c
	}
}

func saveConf() {
	confMu.Lock()
	c := conf
	confMu.Unlock()
	c.Token, _ = protect(c.Token)
	c.SetupKey, _ = protect(c.SetupKey)
	b, _ := json.MarshalIndent(c, "", "  ")
	_ = os.WriteFile(confPath()+".tmp", b, 0o600)
	_ = os.Rename(confPath()+".tmp", confPath())
}

func getConf() Conf { confMu.Lock(); defer confMu.Unlock(); return conf }

func configured() bool { c := getConf(); return c.Token != "" && c.Target != "" }

// ---------- đường đi ----------

type route struct {
	name  string // "home" | "tunnel"
	proxy *httputil.ReverseProxy
}

var (
	cur      atomic.Pointer[route]
	routeMu  sync.Mutex
	tun      *core.Tunnel
	lastErr  atomic.Value // string
	probeCli = &http.Client{Timeout: 2500 * time.Millisecond}
)

func setErr(s string) { lastErr.Store(s) }
func getErr() string   { s, _ := lastErr.Load().(string); return s }

func atHome() bool {
	if getConf().Force && configured() {
		return false
	}
	r, err := probeCli.Get(homeSvc + "/healthz")
	if err != nil {
		return false
	}
	r.Body.Close()
	return r.StatusCode == 200
}

func newProxy(scheme, host string, tr http.RoundTripper) *httputil.ReverseProxy {
	p := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			r.Out.URL.Scheme, r.Out.URL.Host, r.Out.Host = scheme, host, host
			r.Out.Header.Del("Origin") // máy chủ không cần; tránh lộ localhost
			if ref := r.In.Header.Get("Referer"); ref != "" {
				if u, err := url.Parse(ref); err == nil {
					u.Scheme, u.Host = scheme, host
					r.Out.Header.Set("Referer", u.String())
				}
			}
			// phiên của app: gắn cookie nếu trình duyệt chưa có (vd. lần đầu, xoá dữ liệu Edge)
			if _, err := r.In.Cookie(cookie); err != nil {
				if t := getConf().Token; t != "" {
					r.Out.AddCookie(&http.Cookie{Name: cookie, Value: t})
				}
			}
		},
		Transport:     tr,
		FlushInterval: -1,
		ModifyResponse: func(resp *http.Response) error {
			// cookie: bỏ Secure/Domain để trình duyệt giữ trên http://localhost
			if sc := resp.Header.Values("Set-Cookie"); len(sc) > 0 {
				resp.Header.Del("Set-Cookie")
				for _, c := range sc {
					var parts []string
					for _, p := range strings.Split(c, ";") {
						k := strings.ToLower(strings.TrimSpace(strings.SplitN(p, "=", 2)[0]))
						if k == "secure" || k == "domain" {
							continue
						}
						parts = append(parts, p)
					}
					resp.Header.Add("Set-Cookie", strings.Join(parts, ";"))
				}
			}
			if loc := resp.Header.Get("Location"); loc != "" {
				if u, err := url.Parse(loc); err == nil && u.Host == host {
					u.Scheme, u.Host = "", ""
					resp.Header.Set("Location", u.String())
				}
			}
			resp.Header.Del("Strict-Transport-Security")
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			log.Printf("proxy %s: %v", r.URL.Path, err)
			go reroute()
			if r.Header.Get("Sec-Fetch-Mode") == "navigate" {
				servePage(w, "connecting", "")
				return
			}
			http.Error(w, "Mất kết nối tới máy chủ", http.StatusBadGateway)
		},
	}
	return p
}

func homeRoute() *route {
	d := &net.Dialer{Timeout: 5 * time.Second, KeepAlive: 30 * time.Second}
	tr := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			return d.DialContext(ctx, "tcp", homeWebIP)
		},
		TLSClientConfig:     &tls.Config{ServerName: webHost},
		ForceAttemptHTTP2:   true,
		MaxIdleConnsPerHost: 16,
		IdleConnTimeout:     90 * time.Second,
	}
	return &route{"home", newProxy("https", webHost, tr)}
}

func startTunnel() error {
	if tun != nil {
		return nil
	}
	c := getConf()
	key := ""
	if !c.Registered {
		key = c.SetupKey
	}
	t, err := core.Start(core.Config{ManagementURL: c.Mgmt, SetupKey: key, DeviceName: deviceName(),
		StateDir: filepath.Join(dataDir, "tun"), LogLevel: "warn", LogOutput: logOut}, 60*time.Second)
	if err != nil {
		return err
	}
	tun = t
	confMu.Lock()
	conf.Registered, conf.SetupKey = true, ""
	confMu.Unlock()
	saveConf()
	return nil
}

func stopTunnel() {
	if tun != nil {
		tun.Stop()
		tun = nil
	}
}

func tunnelRoute() (*route, error) {
	if err := startTunnel(); err != nil {
		return nil, err
	}
	t := tun
	target := getConf().Target
	tr := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			return t.Client().Dial(ctx, "tcp", target)
		},
		MaxIdleConnsPerHost: 16,
		IdleConnTimeout:     90 * time.Second,
	}
	// chờ thông (lần đầu vài giây)
	cli := &http.Client{Transport: tr, Timeout: 5 * time.Second}
	until := time.Now().Add(45 * time.Second)
	for {
		r, err := cli.Get("http://" + target + "/healthz")
		if err == nil {
			r.Body.Close()
			if r.StatusCode == 200 {
				break
			}
		}
		if time.Now().After(until) {
			return nil, fmt.Errorf("đường hầm chưa thông: %s", t.Status())
		}
		time.Sleep(800 * time.Millisecond)
	}
	return &route{"tunnel", newProxy("http", target, tr)}, nil
}

var rerouting atomic.Bool

// reroute: chọn lại đường (gọi lúc mở app, khi lỗi kết nối, và định kỳ để bắt việc đổi mạng).
func reroute() {
	if !rerouting.CompareAndSwap(false, true) {
		return
	}
	defer rerouting.Store(false)
	routeMu.Lock()
	defer routeMu.Unlock()
	if !configured() {
		return
	}
	if atHome() {
		if r := cur.Load(); r == nil || r.name != "home" {
			cur.Store(homeRoute())
			log.Printf("đường: mạng nhà")
		}
		setErr("")
		// đã gia nhập đường hầm thì tắt cho nhẹ; chưa (mới đăng nhập ở nhà) thì gia nhập một lần để lúc ra ngoài dùng được
		if !getConf().Registered {
			go func() {
				routeMu.Lock()
				defer routeMu.Unlock()
				if err := startTunnel(); err != nil {
					log.Printf("gia nhập đường hầm (nền): %v", err)
				}
				time.Sleep(5 * time.Second)
				if r := cur.Load(); r != nil && r.name == "home" {
					stopTunnel()
				}
			}()
		} else {
			stopTunnel()
		}
		return
	}
	if r := cur.Load(); r != nil && r.name == "tunnel" && tun != nil {
		return
	}
	cur.Store(nil)
	log.Printf("đường: đường hầm…")
	r, err := tunnelRoute()
	if err != nil {
		log.Printf("đường hầm lỗi: %v", err)
		setErr(err.Error())
		stopTunnel()
		return
	}
	setErr("")
	cur.Store(r)
	log.Printf("đường: đường hầm OK")
}

// ---------- đăng nhập (enroll) ----------

type enrollState struct {
	mu      sync.Mutex
	Busy    bool   `json:"busy"`
	Pending string `json:"pending,omitempty"` // mã chờ duyệt
	Err     string `json:"error,omitempty"`
	NeedOTP bool   `json:"need_totp,omitempty"`
	Done    bool   `json:"done"`
}

var es enrollState

func postJSON(u string, body any) (int, map[string]any, error) {
	b, _ := json.Marshal(body)
	req, _ := http.NewRequest("POST", u, bytes.NewReader(b))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "HGVM-PC/"+Version)
	r, err := (&http.Client{Timeout: 30 * time.Second}).Do(req)
	if err != nil {
		return 0, nil, fmt.Errorf("không kết nối được máy chủ – kiểm tra mạng (%v)", err)
	}
	defer r.Body.Close()
	var j map[string]any
	_ = json.NewDecoder(io.LimitReader(r.Body, 1<<20)).Decode(&j)
	if j == nil {
		j = map[string]any{}
	}
	return r.StatusCode, j, nil
}

func str(m map[string]any, k string) string { s, _ := m[k].(string); return s }

func enroll(user, pass, totp string) {
	fail := func(msg string, otp bool) {
		es.mu.Lock()
		es.Busy, es.Err, es.NeedOTP, es.Pending = false, msg, otp, ""
		es.mu.Unlock()
	}
	home := atHome()
	u := enrollNet
	if home {
		u = homeSvc + "/tv/tunnel/enroll"
	}
	body := map[string]any{"client": "pc", "username": strings.TrimSpace(user), "password": pass, "totp": strings.TrimSpace(totp),
		"name": deviceName(), "model": "Windows", "app_version": Version, "device_id": deviceID()}
	code, j, err := postJSON(u, body)
	if err != nil {
		fail(err.Error(), false)
		return
	}
	if code == 202 {
		wait := map[string]any{"request_id": str(j, "request_id"), "secret": str(j, "secret")}
		es.mu.Lock()
		es.Pending = str(j, "code")
		es.mu.Unlock()
		for {
			time.Sleep(4 * time.Second)
			c2, j2, err := postJSON(u, wait)
			if err != nil {
				continue
			}
			if c2 == 202 {
				continue
			}
			code, j = c2, j2
			break
		}
	}
	if code != 200 {
		m := str(j, "error")
		if m == "" {
			m = fmt.Sprintf("Lỗi máy chủ (HTTP %d)", code)
		}
		otp, _ := j["need_totp"].(bool)
		fail(m, otp)
		return
	}
	uname := ""
	if um, ok := j["user"].(map[string]any); ok {
		uname = str(um, "display_name")
		if uname == "" {
			uname = str(um, "username")
		}
	}
	core.Forget(filepath.Join(dataDir, "tun"))
	confMu.Lock()
	conf = Conf{Mgmt: str(j, "mgmt"), Target: str(j, "target"), Token: str(j, "token"), SetupKey: str(j, "setup_key"), User: uname}
	confMu.Unlock()
	saveConf()
	stopTunnel()
	cur.Store(nil)
	for i := 0; i < 3 && cur.Load() == nil; i++ {
		for rerouting.Load() {
			time.Sleep(300 * time.Millisecond)
		}
		reroute()
	}
	if cur.Load() == nil {
		e := getErr()
		confMu.Lock()
		conf = Conf{}
		confMu.Unlock()
		saveConf()
		fail("Đăng nhập được nhưng không nối được máy chủ: "+e, false)
		return
	}
	es.mu.Lock()
	es.Busy, es.Done, es.Err, es.Pending = false, true, "", ""
	es.mu.Unlock()
}

func logout() {
	routeMu.Lock()
	stopTunnel()
	cur.Store(nil)
	core.Forget(filepath.Join(dataDir, "tun"))
	confMu.Lock()
	conf = Conf{}
	confMu.Unlock()
	saveConf()
	routeMu.Unlock()
}

// ---------- máy chủ cục bộ ----------

func clearCookie(w http.ResponseWriter) {
	http.SetCookie(w, &http.Cookie{Name: cookie, Value: "", Path: "/", MaxAge: -1})
}

var lastReq atomic.Int64

// killWindow: đóng cửa sổ trình duyệt của app (Windows đặt hàm này).
var killWindow = func() {}

func quitApp() {
	killWindow()
	stopTunnel()
	os.Exit(0)
}

// pingRunning hỏi bản đang chạy: "" = có đang chạy không; "quit" = thoát; "/..." = mở cửa sổ ở trang đó.
func pingRunning(action string) bool {
	u := fmt.Sprintf("http://127.0.0.1:%d/__hgvm/", localPort)
	var req *http.Request
	switch {
	case action == "":
		req, _ = http.NewRequest("GET", u+"ping", nil)
	case action == "quit":
		req, _ = http.NewRequest("POST", u+"quit", nil)
		req.Header.Set("X-HGVM", "1")
	default:
		req, _ = http.NewRequest("GET", u+"show?p="+url.QueryEscape(action), nil)
	}
	req.Host = fmt.Sprintf("localhost:%d", localPort)
	r, err := probeCli.Do(req)
	if err != nil {
		return false
	}
	defer r.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(r.Body, 64))
	return r.StatusCode == 200 && (action != "" || string(b) == "hgvm-pc")
}

func handler(w http.ResponseWriter, r *http.Request) {
	lastReq.Store(time.Now().Unix())
	// chỉ nhận từ chính máy này (tránh trang web khác gọi vào qua DNS rebinding)
	if h, _, _ := net.SplitHostPort(r.Host); h != "localhost" && h != "127.0.0.1" {
		http.Error(w, "forbidden", 403)
		return
	}
	p := r.URL.Path
	if strings.HasPrefix(p, "/__hgvm/") {
		local(w, r)
		return
	}
	if !configured() {
		if r.Header.Get("Sec-Fetch-Mode") == "navigate" || p == "/" {
			http.Redirect(w, r, "/__hgvm/login", http.StatusFound)
			return
		}
		http.Error(w, "Chưa đăng nhập", 401)
		return
	}
	rt := cur.Load()
	if rt == nil {
		go reroute()
		if r.Header.Get("Sec-Fetch-Mode") == "navigate" || p == "/" {
			servePage(w, "connecting", getErr())
			return
		}
		http.Error(w, "Đang kết nối", 503)
		return
	}
	rt.proxy.ServeHTTP(w, r)
}

func local(w http.ResponseWriter, r *http.Request) {
	switch r.URL.Path {
	case "/__hgvm/ping":
		w.Write([]byte("hgvm-pc"))
	case "/__hgvm/show": // lần mở thứ 2: mở thêm cửa sổ
		p := r.URL.Query().Get("p")
		if !strings.HasPrefix(p, "/") || strings.HasPrefix(p, "//") {
			p = "/"
		}
		go openWindow(p)
		w.Write([]byte("ok"))
	case "/__hgvm/quit":
		if r.Method != "POST" || r.Header.Get("X-HGVM") != "1" {
			http.Error(w, "bad", 400)
			return
		}
		w.Write([]byte("ok"))
		go func() { time.Sleep(200 * time.Millisecond); quitApp() }()
	case "/__hgvm/login":
		if configured() {
			http.Redirect(w, r, "/", http.StatusFound)
			return
		}
		servePage(w, "login", "")
	case "/__hgvm/settings":
		servePage(w, "settings", "")
	case "/__hgvm/api/state":
		es.mu.Lock()
		b, _ := json.Marshal(&es)
		es.mu.Unlock()
		rt := "connecting"
		if x := cur.Load(); x != nil {
			rt = x.name
		}
		c := getConf()
		st := ""
		if tun != nil {
			st = tun.Status()
		}
		var m map[string]any
		_ = json.Unmarshal(b, &m)
		m["route"], m["configured"], m["user"], m["version"], m["force_tunnel"], m["route_error"], m["tunnel"], m["device"] =
			rt, configured(), c.User, Version, c.Force, getErr(), st, deviceName()
		m["update"] = updateInfo()
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(m)
	case "/__hgvm/api/enroll":
		if r.Method != "POST" || r.Header.Get("X-HGVM") != "1" {
			http.Error(w, "bad", 400)
			return
		}
		var d struct{ Username, Password, Totp string }
		_ = json.NewDecoder(io.LimitReader(r.Body, 8192)).Decode(&d)
		es.mu.Lock()
		if es.Busy {
			es.mu.Unlock()
			w.Write([]byte(`{"ok":true}`))
			return
		}
		es.Busy, es.Err, es.Done, es.Pending = true, "", false, ""
		es.mu.Unlock()
		clearCookie(w)
		go enroll(d.Username, d.Password, d.Totp)
		w.Write([]byte(`{"ok":true}`))
	case "/__hgvm/api/logout":
		if r.Method != "POST" || r.Header.Get("X-HGVM") != "1" {
			http.Error(w, "bad", 400)
			return
		}
		logout()
		clearCookie(w)
		w.Write([]byte(`{"ok":true}`))
	case "/__hgvm/api/force":
		if r.Method != "POST" || r.Header.Get("X-HGVM") != "1" {
			http.Error(w, "bad", 400)
			return
		}
		confMu.Lock()
		conf.Force = r.URL.Query().Get("on") == "1"
		confMu.Unlock()
		saveConf()
		cur.Store(nil)
		go reroute()
		w.Write([]byte(`{"ok":true}`))
	case "/__hgvm/api/update":
		if r.Method != "POST" || r.Header.Get("X-HGVM") != "1" {
			http.Error(w, "bad", 400)
			return
		}
		if err := selfUpdate(); err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		w.Write([]byte(`{"ok":true}`))
	default:
		http.NotFound(w, r)
	}
}

// ---------- cập nhật ----------

type upd struct {
	Version string `json:"version"`
	Notes   string `json:"notes"`
	Sha256  string `json:"sha256"`
	Size    int64  `json:"size"`
}

var (
	updMu   sync.Mutex
	updLast *upd
)

// svcGet gọi dịch vụ app (cổng 8092): ở nhà đi thẳng, ngoài đi qua đường hầm (cùng IP với web).
func svcGet(path string, timeout time.Duration) (*http.Response, error) {
	cli := &http.Client{Timeout: timeout}
	base := homeSvc
	if r := cur.Load(); r != nil && r.name == "tunnel" && tun != nil {
		t := tun
		ip := strings.SplitN(getConf().Target, ":", 2)[0]
		base = "http://" + ip + ":8092"
		cli.Transport = &http.Transport{DialContext: func(ctx context.Context, n, a string) (net.Conn, error) {
			return t.Client().Dial(ctx, n, a)
		}}
	}
	return cli.Get(base + path)
}

func checkUpdate() {
	r, err := svcGet("/pc/app", 10*time.Second)
	if err != nil {
		return
	}
	defer r.Body.Close()
	var u upd
	if r.StatusCode == 200 && json.NewDecoder(r.Body).Decode(&u) == nil && newer(u.Version, Version) {
		updMu.Lock()
		updLast = &u
		updMu.Unlock()
	}
}

func updateInfo() *upd { updMu.Lock(); defer updMu.Unlock(); return updLast }

func newer(a, b string) bool {
	pa, pb := strings.Split(a, "."), strings.Split(b, ".")
	for i := 0; i < 4; i++ {
		var x, y int
		if i < len(pa) {
			fmt.Sscan(pa[i], &x)
		}
		if i < len(pb) {
			fmt.Sscan(pb[i], &y)
		}
		if x != y {
			return x > y
		}
	}
	return false
}

func selfUpdate() error {
	u := updateInfo()
	if u == nil {
		return errors.New("không có bản mới")
	}
	r, err := svcGet("/pc.exe", 10*time.Minute)
	if err != nil {
		return err
	}
	defer r.Body.Close()
	if r.StatusCode != 200 {
		return fmt.Errorf("tải bản mới lỗi HTTP %d", r.StatusCode)
	}
	exe, _ := os.Executable()
	tmp := exe + ".new"
	f, err := os.Create(tmp)
	if err != nil {
		return err
	}
	h := sha256.New()
	_, err = io.Copy(io.MultiWriter(f, h), r.Body)
	f.Close()
	if err != nil {
		os.Remove(tmp)
		return err
	}
	if u.Sha256 != "" && hex.EncodeToString(h.Sum(nil)) != u.Sha256 {
		os.Remove(tmp)
		return errors.New("bản tải về bị lỗi (sai mã kiểm tra)")
	}
	_ = os.Remove(exe + ".old")
	if err := os.Rename(exe, exe+".old"); err != nil {
		return err
	}
	if err := os.Rename(tmp, exe); err != nil {
		_ = os.Rename(exe+".old", exe)
		return err
	}
	go func() {
		time.Sleep(500 * time.Millisecond)
		restartSelf(exe)
	}()
	return nil
}

// ---------- main ----------

var logOut io.Writer = os.Stderr

func main() {
	flag.StringVar(&dataDir, "data", "", "thư mục dữ liệu (mặc định %LOCALAPPDATA%\\HGVM)")
	noWin := flag.Bool("no-window", false, "không mở cửa sổ (thử nghiệm)")
	settings := flag.Bool("settings", false, "mở trang cài đặt kết nối")
	flag.Bool("updated", false, "vừa tự cập nhật")
	flag.Parse()
	if dataDir == "" {
		dataDir = defaultDataDir()
	}
	_ = os.MkdirAll(dataDir, 0o700)
	if lf, err := os.OpenFile(filepath.Join(dataDir, "hgvm-pc.log"), os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600); err == nil {
		logOut = io.MultiWriter(os.Stderr, lf)
	}
	log.SetOutput(logOut)
	log.Printf("HGVM Phim %s", Version)

	if !*noWin && installIfNeeded() { // chép vào %LOCALAPPDATA%\HGVM, tạo lối tắt, chạy bản đã cài
		return
	}
	if exe, err := os.Executable(); err == nil {
		_ = os.Remove(exe + ".old")
	}

	updated := flag.Lookup("updated").Value.String() == "true"
	ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", localPort))
	for i := 0; err != nil && updated && i < 20; i++ { // vừa cập nhật: chờ bản cũ thoát hẳn
		time.Sleep(300 * time.Millisecond)
		ln, err = net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", localPort))
	}
	if err != nil {
		// đang chạy rồi -> mở thêm cửa sổ của bản đang chạy
		start := "/"
		if *settings {
			start = "/__hgvm/settings"
		}
		if pingRunning(start) {
			return
		}
		fatal("Cổng %d đang bị chương trình khác dùng: %v", localPort, err)
	}
	loadConf()
	go func() {
		srv := &http.Server{Handler: http.HandlerFunc(handler), ReadHeaderTimeout: 20 * time.Second}
		log.Fatal(srv.Serve(ln))
	}()
	if configured() {
		go reroute()
	}
	go func() { // đổi mạng (mang laptop ra ngoài / về nhà) + kiểm tra bản mới
		time.Sleep(15 * time.Second)
		checkUpdate()
		n := 0
		for {
			time.Sleep(30 * time.Second)
			if configured() {
				reroute()
			}
			if n++; n%120 == 0 {
				checkUpdate()
			}
		}
	}()
	if *noWin {
		select {}
	}
	runWindow() // chặn tới khi đóng hết cửa sổ
	log.Printf("đóng cửa sổ -> thoát")
	stopTunnel()
}
