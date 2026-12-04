//go:build windows

package main

import (
	"crypto/sha256"
	_ "embed"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"io"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

//go:embed icon.ico
var iconICO []byte

func defaultDataDir() string {
	d := os.Getenv("LOCALAPPDATA")
	if d == "" {
		d, _ = os.UserConfigDir()
	}
	return filepath.Join(d, "HGVM")
}

// ---------- DPAPI: phiên đăng nhập chỉ giải mã được bởi đúng tài khoản Windows này ----------

func blob(b []byte) *windows.DataBlob {
	if len(b) == 0 {
		return &windows.DataBlob{}
	}
	return &windows.DataBlob{Size: uint32(len(b)), Data: &b[0]}
}

func protect(s string) (string, error) {
	if s == "" {
		return "", nil
	}
	var out windows.DataBlob
	if err := windows.CryptProtectData(blob([]byte(s)), nil, nil, 0, nil, windows.CRYPTPROTECT_UI_FORBIDDEN, &out); err != nil {
		return "", err
	}
	defer windows.LocalFree(windows.Handle(unsafe.Pointer(out.Data)))
	return "dpapi:" + base64.StdEncoding.EncodeToString(unsafe.Slice(out.Data, out.Size)), nil
}

func unprotect(s string) (string, error) {
	if !strings.HasPrefix(s, "dpapi:") {
		return s, nil
	}
	raw, err := base64.StdEncoding.DecodeString(s[6:])
	if err != nil {
		return "", err
	}
	var out windows.DataBlob
	if err := windows.CryptUnprotectData(blob(raw), nil, nil, 0, nil, windows.CRYPTPROTECT_UI_FORBIDDEN, &out); err != nil {
		return "", err
	}
	defer windows.LocalFree(windows.Handle(unsafe.Pointer(out.Data)))
	return string(unsafe.Slice(out.Data, out.Size)), nil
}

func deviceName() string {
	h, _ := os.Hostname()
	if h == "" {
		h = "Windows"
	}
	return h
}

func deviceID() string {
	k, err := registry.OpenKey(registry.LOCAL_MACHINE, `SOFTWARE\Microsoft\Cryptography`, registry.QUERY_VALUE|registry.WOW64_64KEY)
	if err != nil {
		return ""
	}
	defer k.Close()
	g, _, err := k.GetStringValue("MachineGuid")
	if err != nil {
		return ""
	}
	h := sha256.Sum256([]byte("hgvm-pc:" + g))
	return "win-" + hex.EncodeToString(h[:12])
}

// ---------- cài đặt: chép vào %LOCALAPPDATA%\HGVM\app, tạo lối tắt Start + Desktop ----------

func installDir() string { return filepath.Join(dataDir, "app") }

func hidden(c *exec.Cmd) *exec.Cmd {
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000} // CREATE_NO_WINDOW
	return c
}

func psQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }

func makeShortcuts(exe string) {
	ico := filepath.Join(installDir(), "hgvm.ico")
	_ = os.WriteFile(ico, iconICO, 0o644)
	start := filepath.Join(os.Getenv("APPDATA"), `Microsoft\Windows\Start Menu\Programs`)
	desk, _ := windows.KnownFolderPath(windows.FOLDERID_Desktop, 0)
	var ps strings.Builder
	ps.WriteString("$w=New-Object -ComObject WScript.Shell;")
	add := func(lnk, args, desc string) {
		fmt.Fprintf(&ps, "$s=$w.CreateShortcut(%s);$s.TargetPath=%s;$s.Arguments=%s;$s.IconLocation=%s;$s.Description=%s;$s.WorkingDirectory=%s;$s.Save();",
			psQuote(lnk), psQuote(exe), psQuote(args), psQuote(ico+",0"), psQuote(desc), psQuote(installDir()))
	}
	add(filepath.Join(start, "HGVM Phim.lnk"), "", "Xem phim HGVM")
	add(filepath.Join(start, "HGVM Phim - Cài đặt.lnk"), "--settings", "Cài đặt kết nối HGVM Phim")
	if desk != "" {
		add(filepath.Join(desk, "HGVM Phim.lnk"), "", "Xem phim HGVM")
	}
	if err := hidden(exec.Command("powershell", "-NoProfile", "-NonInteractive", "-Command", ps.String())).Run(); err != nil {
		log.Printf("tạo lối tắt lỗi: %v", err)
	}
}

// installIfNeeded: chạy từ chỗ khác (vd. Downloads) -> chép vào thư mục app, tạo lối tắt, chạy bản đó. true = thoát.
func installIfNeeded() bool {
	exe, err := os.Executable()
	if err != nil {
		return false
	}
	dst := filepath.Join(installDir(), "HGVM-Phim.exe")
	if strings.EqualFold(filepath.Clean(exe), filepath.Clean(dst)) {
		if _, err := os.Stat(filepath.Join(installDir(), "hgvm.ico")); err != nil {
			makeShortcuts(dst)
		}
		return false
	}
	if pingRunning("") { // bản đã cài đang chạy: đóng nó trước khi cài đè
		if !ask("HGVM Phim đang mở. Đóng nó để cài bản này?") {
			pingRunning("/")
			return true
		}
		pingRunning("quit")
		time.Sleep(1500 * time.Millisecond)
	}
	_ = os.MkdirAll(installDir(), 0o755)
	if err := copyFile(exe, dst); err != nil {
		fatal("Không cài được vào %s: %v", installDir(), err)
	}
	makeShortcuts(dst)
	if err := exec.Command(dst, os.Args[1:]...).Start(); err != nil {
		fatal("Không chạy được %s: %v", dst, err)
	}
	return true
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	tmp := dst + ".tmp"
	out, err := os.Create(tmp)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	out.Close()
	_ = os.Remove(dst)
	return os.Rename(tmp, dst)
}

// ---------- cửa sổ: Edge (có sẵn trên Windows 10/11) chế độ app, hồ sơ riêng ----------

var (
	edgeCmd  atomic.Pointer[exec.Cmd]
	browser  string
	appStart = "/"
)

func init() {
	killWindow = func() {
		if c := edgeCmd.Load(); c != nil && c.Process != nil {
			_ = c.Process.Kill()
		}
	}
}

func findBrowser() string {
	var c []string
	for _, base := range []string{os.Getenv("ProgramFiles(x86)"), os.Getenv("ProgramFiles"), os.Getenv("LOCALAPPDATA")} {
		if base != "" {
			c = append(c, filepath.Join(base, `Microsoft\Edge\Application\msedge.exe`))
		}
	}
	for _, base := range []string{os.Getenv("ProgramFiles"), os.Getenv("ProgramFiles(x86)"), os.Getenv("LOCALAPPDATA")} {
		if base != "" {
			c = append(c, filepath.Join(base, `Google\Chrome\Application\chrome.exe`))
		}
	}
	for _, p := range c {
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return ""
}

func browserCmd(path string) *exec.Cmd {
	u := fmt.Sprintf("http://localhost:%d%s", localPort, path)
	return exec.Command(browser, "--app="+u, "--user-data-dir="+filepath.Join(dataDir, "browser"),
		"--no-first-run", "--no-default-browser-check", "--disable-background-mode", "--disable-session-crashed-bubble",
		"--disable-features=Translate,msEdgeSidebarV2,msUndersideButton,msEdgeShopping", "--autoplay-policy=no-user-gesture-required",
		"--window-size=1366,800", "--start-maximized")
}

func openWindow(path string) {
	if browser == "" {
		_ = exec.Command("rundll32", "url.dll,FileProtocolHandler", fmt.Sprintf("http://localhost:%d%s", localPort, path)).Start()
		return
	}
	_ = browserCmd(path).Start() // trình duyệt đang chạy cùng hồ sơ -> mở thêm cửa sổ rồi thoát ngay
}

func runWindow() {
	browser = findBrowser()
	for _, a := range os.Args[1:] {
		if a == "--settings" {
			appStart = "/__hgvm/settings"
		}
	}
	if browser == "" {
		openWindow(appStart)
		waitIdle()
		return
	}
	for {
		c := browserCmd(appStart)
		t0 := time.Now()
		if err := c.Start(); err != nil {
			fatal("Không mở được cửa sổ (%s): %v", browser, err)
		}
		edgeCmd.Store(c)
		_ = c.Wait()
		edgeCmd.Store(nil)
		if time.Since(t0) > 5*time.Second {
			return // người dùng đóng cửa sổ
		}
		// thoát ngay: cửa sổ được giao cho một tiến trình trình duyệt khác cùng hồ sơ -> theo dõi bằng hoạt động
		log.Printf("trình duyệt trả về ngay – chuyển sang theo dõi hoạt động")
		waitIdle()
		return
	}
}

// waitIdle: không theo dõi được tiến trình cửa sổ -> thoát khi trang không gọi gì trong 3 phút (trang phim luôn gọi định kỳ).
func waitIdle() {
	for {
		time.Sleep(20 * time.Second)
		if time.Since(time.Unix(lastReq.Load(), 0)) > 3*time.Minute {
			return
		}
	}
}

func restartSelf(exe string) {
	killWindow()
	stopTunnel()
	_ = exec.Command(exe, "--updated").Start()
	os.Exit(0)
}

// ---------- hộp thoại ----------

var (
	user32      = windows.NewLazySystemDLL("user32.dll")
	pMessageBox = user32.NewProc("MessageBoxW")
)

func msgBox(text string, flags uintptr) int {
	t, _ := windows.UTF16PtrFromString(text)
	c, _ := windows.UTF16PtrFromString("HGVM Phim")
	r, _, _ := pMessageBox.Call(0, uintptr(unsafe.Pointer(t)), uintptr(unsafe.Pointer(c)), flags)
	return int(r)
}

func ask(text string) bool { return msgBox(text, 0x04|0x20) == 6 } // MB_YESNO|MB_ICONQUESTION -> IDYES

func fatal(f string, a ...any) {
	m := fmt.Sprintf(f, a...)
	log.Print(m)
	msgBox(m, 0x10)
	os.Exit(1)
}
