// hgvm-gate: cổng đường hầm phía server. Gia nhập mạng NetBird (userspace, không đụng mạng của máy chủ),
// nghe trên IP đường hầm và chuyển tiếp HTTP vào dịch vụ trên máy (127.0.0.1).
// X-Forwarded-For luôn là IP đường hầm của thiết bị (không tin header do thiết bị gửi) -> web/tvsvc coi là
// truy cập từ xa (không phải mạng nhà, không có quyền admin).
//
// Biến môi trường:
//
//	NB_MANAGEMENT_URL  https://netbird.hgvm.io.vn
//	NB_SETUP_KEY       mã gia nhập (chỉ cần lần đầu)
//	NB_STATE_DIR       /state
//	HGVM_FORWARDS      "8092=http://127.0.0.1:8092,80=http://127.0.0.1:8090"
//	NB_WG_PORT         cổng UDP WireGuard (mặc định 51830)
package main

import (
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"hgvm/tunnel/core"
)

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

func main() {
	wg, _ := strconv.Atoi(env("NB_WG_PORT", "51830"))
	var t *core.Tunnel
	var err error
	for {
		t, err = core.Start(core.Config{
			ManagementURL: env("NB_MANAGEMENT_URL", "https://netbird.hgvm.io.vn"),
			SetupKey:      os.Getenv("NB_SETUP_KEY"),
			DeviceName:    env("NB_DEVICE_NAME", "hgvm-server"),
			StateDir:      env("NB_STATE_DIR", "/state"),
			LogLevel:      env("NB_LOG_LEVEL", "warn"),
			WireguardPort: wg,
		}, 60*time.Second)
		if err == nil {
			break
		}
		log.Printf("chưa nối được đường hầm: %v – thử lại sau 30s", err)
		time.Sleep(30 * time.Second)
	}
	log.Printf("đường hầm sẵn sàng: %s", strings.ReplaceAll(t.Status(), "\n", " | "))

	for _, fw := range strings.Split(env("HGVM_FORWARDS", "8092=http://127.0.0.1:8092"), ",") {
		kv := strings.SplitN(strings.TrimSpace(fw), "=", 2)
		if len(kv) != 2 {
			continue
		}
		port, err := strconv.Atoi(kv[0])
		target, err2 := url.Parse(kv[1])
		if err != nil || err2 != nil {
			log.Fatalf("HGVM_FORWARDS sai: %q", fw)
		}
		ln, err := t.Listen(port)
		if err != nil {
			log.Fatalf("nghe cổng %d: %v", port, err)
		}
		rp := &httputil.ReverseProxy{
			Rewrite: func(r *httputil.ProxyRequest) {
				r.SetURL(target)
				r.Out.Host = r.In.Host
				r.SetXForwarded() // XFF = IP đường hầm của thiết bị (header cũ từ thiết bị đã bị bỏ)
				r.Out.Header.Set("X-HGVM-Tunnel", "1")
			},
			FlushInterval: -1, // phát video: gửi ngay, không gom bộ đệm
		}
		srv := &http.Server{Handler: rp, ReadHeaderTimeout: 20 * time.Second, IdleTimeout: 120 * time.Second}
		go func(p int) {
			log.Printf("cổng %d -> %s", p, target)
			log.Printf("cổng %d dừng: %v", p, srv.Serve(ln))
		}(port)
	}

	go func() {
		for range time.Tick(10 * time.Minute) {
			log.Printf("trạng thái: %s", strings.ReplaceAll(t.Status(), "\n", " | "))
		}
	}()
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	<-sig
	t.Stop()
}
