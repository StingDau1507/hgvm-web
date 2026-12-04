// Package hgvmtun: API cho app Android (gomobile bind). Chỉ dùng kiểu đơn giản (string, int, error).
//
// Kotlin:
//
//	Hgvmtun.start(mgmtUrl, setupKey, deviceName, filesDir + "/tun")   // chạy nền, tối đa ~45 giây
//	val port = Hgvmtun.forward("10.77.0.5:8092", 18092)                    // -> gọi server qua http://127.0.0.1:port
//	Hgvmtun.status(); Hgvmtun.stop(); Hgvmtun.forget(dir)
package hgvmtun

import (
	"errors"
	"sync"
	"time"

	"hgvm/tunnel/core"
)

var (
	mu  sync.Mutex
	cur *core.Tunnel
	fws = map[string]int{}
)

// Start nối đường hầm (gọi lại khi đã nối thì không làm gì). setupKey chỉ cần lần đầu.
func Start(mgmtURL, setupKey, deviceName, stateDir string) error {
	mu.Lock()
	defer mu.Unlock()
	if cur != nil {
		return nil
	}
	t, err := core.Start(core.Config{ManagementURL: mgmtURL, SetupKey: setupKey, DeviceName: deviceName,
		StateDir: stateDir, LogLevel: "warn"}, 45*time.Second)
	if err != nil {
		return err
	}
	cur = t
	fws = map[string]int{}
	return nil
}

// Forward trả về cổng trên 127.0.0.1 nối tới target (ip:port trong đường hầm). Cùng target -> cùng cổng.
func Forward(target string, preferPort int) (int, error) {
	mu.Lock()
	defer mu.Unlock()
	if cur == nil {
		return 0, errors.New("đường hầm chưa nối")
	}
	if p, ok := fws[target]; ok {
		return p, nil
	}
	p, err := cur.ForwardLocal(target, preferPort)
	if err == nil {
		fws[target] = p
	}
	return p, err
}

func Running() bool {
	mu.Lock()
	defer mu.Unlock()
	return cur != nil
}

func Status() string {
	mu.Lock()
	defer mu.Unlock()
	if cur == nil {
		return "chưa nối"
	}
	return cur.Status()
}

func Stop() {
	mu.Lock()
	defer mu.Unlock()
	if cur != nil {
		cur.Stop()
		cur = nil
	}
	fws = map[string]int{}
}

// Forget: dừng và xoá khoá thiết bị (phải gia nhập lại bằng mã mới).
func Forget(stateDir string) {
	Stop()
	core.Forget(stateDir)
}
