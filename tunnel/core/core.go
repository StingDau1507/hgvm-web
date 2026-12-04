// Package core: phần dùng chung của đường hầm HGVM (NetBird nhúng, chế độ userspace – không tạo card mạng,
// không cần root/VPN). Server dùng để nhận kết nối, app dùng để gọi về server.
package core

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	netbird "github.com/netbirdio/netbird/client/embed"
)

type Config struct {
	ManagementURL string // https://netbird.hgvm.io.vn
	SetupKey      string // chỉ cần lần đầu; sau đó dùng khoá riêng đã lưu
	DeviceName    string
	StateDir      string // nơi lưu cấu hình/khoá (giữ nguyên thiết bị qua các lần mở app)
	LogLevel      string
	LogOutput     io.Writer
	WireguardPort int // 0 = ngẫu nhiên
}

type Tunnel struct {
	c   *netbird.Client
	mu  sync.Mutex
	lns []net.Listener
}

type saved struct {
	PrivateKey string `json:"private_key"`
}

func keyPath(dir string) string { return filepath.Join(dir, "hgvm-key.json") }

// Start nối đường hầm và chờ tới khi sẵn sàng (tối đa timeout).
func Start(cfg Config, timeout time.Duration) (*Tunnel, error) {
	if cfg.StateDir == "" {
		return nil, errors.New("thiếu StateDir")
	}
	if err := os.MkdirAll(cfg.StateDir, 0o700); err != nil {
		return nil, err
	}
	opts := netbird.Options{
		DeviceName:    cfg.DeviceName,
		ManagementURL: cfg.ManagementURL,
		ConfigPath:    filepath.Join(cfg.StateDir, "netbird.json"),
		StatePath:     filepath.Join(cfg.StateDir, "netbird-state.json"),
		LogLevel:      cfg.LogLevel,
		LogOutput:     cfg.LogOutput,
		DisableIPv6:   true,
		BlockLANAccess: true,
	}
	if cfg.WireguardPort > 0 {
		p := cfg.WireguardPort
		opts.WireguardPort = &p
	}
	eager := false
	opts.LazyConnectionEnabled = &eager
	// đã từng đăng ký -> đăng nhập bằng khoá riêng; chưa -> dùng mã gia nhập (setup key)
	if b, err := os.ReadFile(keyPath(cfg.StateDir)); err == nil {
		var s saved
		if json.Unmarshal(b, &s) == nil && s.PrivateKey != "" {
			opts.PrivateKey = s.PrivateKey
		}
	}
	if opts.PrivateKey == "" {
		if cfg.SetupKey == "" {
			return nil, errors.New("thiết bị chưa gia nhập: cần mã gia nhập")
		}
		opts.SetupKey = cfg.SetupKey
	}
	c, err := netbird.New(opts)
	if err != nil {
		return nil, fmt.Errorf("tạo client: %w", err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if err := c.Start(ctx); err != nil {
		return nil, fmt.Errorf("nối đường hầm: %w", err)
	}
	if opts.PrivateKey == "" {
		if conf, err := c.GetConfig(); err == nil && conf.PrivateKey != "" {
			b, _ := json.Marshal(saved{PrivateKey: conf.PrivateKey})
			_ = os.WriteFile(keyPath(cfg.StateDir), b, 0o600)
		}
	}
	return &Tunnel{c: c}, nil
}

// Forget xoá khoá đã lưu (thiết bị bị gỡ khỏi mạng -> phải gia nhập lại).
func Forget(stateDir string) {
	for _, f := range []string{"hgvm-key.json", "netbird.json", "netbird-state.json"} {
		_ = os.Remove(filepath.Join(stateDir, f))
	}
}

func (t *Tunnel) Client() *netbird.Client { return t.c }

// Listen nghe trên IP đường hầm của máy này.
func (t *Tunnel) Listen(port int) (net.Listener, error) {
	ln, err := t.c.ListenTCP(fmt.Sprintf(":%d", port))
	if err == nil {
		t.mu.Lock()
		t.lns = append(t.lns, ln)
		t.mu.Unlock()
	}
	return ln, err
}

// ForwardLocal mở cổng 127.0.0.1:<ngẫu nhiên> trên máy này; mỗi kết nối vào cổng đó được nối tới target
// (ip:port trong mạng đường hầm). Trả về số cổng.
// prefer > 0: thử cổng đó trước (cổng cố định -> URL ổn định, cache ảnh của app không bị mất).
func (t *Tunnel) ForwardLocal(target string, prefer int) (int, error) {
	ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", prefer))
	if err != nil && prefer > 0 {
		ln, err = net.Listen("tcp", "127.0.0.1:0")
	}
	if err != nil {
		return 0, err
	}
	t.mu.Lock()
	t.lns = append(t.lns, ln)
	t.mu.Unlock()
	go func() {
		for {
			in, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				out, err := t.c.Dial(ctx, "tcp", target)
				cancel()
				if err != nil {
					in.Close()
					return
				}
				pipe(in, out)
			}()
		}
	}()
	return ln.Addr().(*net.TCPAddr).Port, nil
}

func pipe(a, b net.Conn) {
	done := make(chan struct{}, 2)
	cp := func(dst, src net.Conn) {
		_, _ = io.Copy(dst, src)
		if tc, ok := dst.(interface{ CloseWrite() error }); ok {
			_ = tc.CloseWrite()
		}
		done <- struct{}{}
	}
	go cp(a, b)
	go cp(b, a)
	<-done
	<-done
	a.Close()
	b.Close()
}

// Status: tóm tắt trạng thái để hiện trong app/admin.
func (t *Tunnel) Status() string {
	st, err := t.c.Status()
	if err != nil {
		return "lỗi: " + err.Error()
	}
	var b strings.Builder
	fmt.Fprintf(&b, "ip=%s mgmt=%v signal=%v", st.LocalPeerState.IP, st.ManagementState.Connected, st.SignalState.Connected)
	for _, p := range st.Peers {
		fmt.Fprintf(&b, "\npeer %s %s %s relay=%v", p.FQDN, p.IP, p.ConnStatus, p.Relayed)
	}
	return b.String()
}

func (t *Tunnel) Stop() {
	t.mu.Lock()
	for _, ln := range t.lns {
		ln.Close()
	}
	t.lns = nil
	t.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = t.c.Stop(ctx)
}
