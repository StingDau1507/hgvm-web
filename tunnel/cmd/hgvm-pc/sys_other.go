//go:build !windows

// Bản chạy thử trên Linux (không DPAPI, không cài đặt, mở trình duyệt mặc định).
package main

import (
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
)

func defaultDataDir() string {
	d, _ := os.UserConfigDir()
	return filepath.Join(d, "hgvm-pc")
}

func protect(s string) (string, error)   { return s, nil }
func unprotect(s string) (string, error) { return s, nil }
func deviceName() string                 { h, _ := os.Hostname(); return h }
func deviceID() string                   { return "linux-" + deviceName() }
func installIfNeeded() bool              { return false }

func openWindow(path string) {
	_ = exec.Command("xdg-open", fmt.Sprintf("http://localhost:%d%s", localPort, path)).Start()
}

func runWindow() {
	openWindow("/")
	select {}
}

func restartSelf(exe string) {
	_ = syscall.Exec(exe, os.Args, os.Environ())
}

func fatal(f string, a ...any) { log.Fatalf(f, a...) }
