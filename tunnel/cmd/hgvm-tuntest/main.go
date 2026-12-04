// hgvm-tuntest: thử đường hầm như một thiết bị thành viên. Gia nhập bằng mã, mở cổng nội bộ tới server,
// gọi /healthz và đo tốc độ tải một URL.
//
//	hgvm-tuntest -key <setupkey> -target 10.77.x.y:8092 [-url /tv/apk]
package main

import (
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"time"

	"hgvm/tunnel/core"
)

func main() {
	mgmt := flag.String("mgmt", "https://netbird.hgvm.io.vn", "")
	key := flag.String("key", "", "setup key")
	dir := flag.String("state", "/tmp/hgvm-tuntest", "")
	target := flag.String("target", "", "ip:port trong đường hầm")
	path := flag.String("url", "/tv/apk", "đường dẫn để đo tốc độ")
	hold := flag.Duration("hold", 0, "giữ cổng nội bộ mở thêm (cho lệnh khác gọi qua http://127.0.0.1:18092)")
	flag.Parse()
	t0 := time.Now()
	t, err := core.Start(core.Config{ManagementURL: *mgmt, SetupKey: *key, DeviceName: "tuntest", StateDir: *dir,
		LogLevel: "warn", LogOutput: os.Stderr}, 60*time.Second)
	if err != nil {
		log.Fatal(err)
	}
	defer t.Stop()
	fmt.Printf("nối xong sau %v\n%s\n", time.Since(t0).Round(time.Millisecond), t.Status())
	port, err := t.ForwardLocal(*target, 18092)
	if err != nil {
		log.Fatal(err)
	}
	base := fmt.Sprintf("http://127.0.0.1:%d", port)
	for i := 0; i < 3; i++ {
		t1 := time.Now()
		r, err := http.Get(base + "/healthz")
		if err != nil {
			fmt.Println("healthz lỗi:", err)
			time.Sleep(2 * time.Second)
			continue
		}
		b, _ := io.ReadAll(r.Body)
		r.Body.Close()
		fmt.Printf("healthz %d %q sau %v\n", r.StatusCode, string(b), time.Since(t1).Round(time.Millisecond))
		break
	}
	t2 := time.Now()
	r, err := http.Get(base + *path)
	if err != nil {
		log.Fatal(err)
	}
	n, _ := io.Copy(io.Discard, r.Body)
	r.Body.Close()
	sec := time.Since(t2).Seconds()
	fmt.Printf("tải %s: HTTP %d, %.1f MB trong %.2fs = %.1f Mbit/s\n", *path, r.StatusCode, float64(n)/1e6, sec, float64(n)*8/1e6/sec)
	fmt.Println(t.Status())
	if *hold > 0 {
		fmt.Printf("giữ cổng %d trong %v\n", port, *hold)
		time.Sleep(*hold)
	}
}
