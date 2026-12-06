"""Nhập phim mới (auto_import.py) từ trang Quản Trị.

Website KHÔNG ghi NAS: nó chỉ ghi yêu cầu vào <data>/import/, dịch vụ hgvm-import-runner trên host
(tools/import_runner.py) chạy auto_import.py --auto-full (giống cron). Khi một lượt chạy xong (bấm từ web hoặc cron),
website tự quét nhanh để phim mới lên ngay.
"""
import logging
import os
import re
import secrets
import threading
import time

from . import config

log = logging.getLogger("hgvm.import")
VIDEO = (".mkv", ".mp4", ".ts", ".avi", ".mov", ".m4v", ".flv")
_cache = {"at": 0, "data": None}
_lock = threading.Lock()


def dir_():
    d = os.path.join(config.settings.data_dir, "import")
    os.makedirs(d, exist_ok=True)
    return d


def _read_json(path):
    import json
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def download_root():
    if config.settings.download_dir:
        return config.settings.download_dir
    r = config.settings.roots.get("xpen240")
    return os.path.join(r, "Download-new") if r else None


def status():
    d = dir_()
    st = _read_json(os.path.join(d, "status.json")) or {}
    hb = st.get("heartbeat") or 0
    st["online"] = bool(st.get("runner")) and st.get("state") != "offline" and time.time() - hb < 15
    st["pending_request"] = os.path.exists(os.path.join(d, "request.json"))
    return st


def log_tail(name=None, n=300):
    st = status()
    if not name:
        name = "cron.log" if st.get("external") else (st.get("log") or (st.get("last") or {}).get("log"))
    if not name or not re.fullmatch(r"(run-[\d-]+|cron)\.log", name):
        return name, ""
    try:
        with open(os.path.join(dir_(), name), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 150_000))
            lines = f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError:
        return name, ""
    return name, "\n".join(lines)


def logs():
    try:
        return sorted((f for f in os.listdir(dir_()) if re.fullmatch(r"run-[\d-]+\.log", f)), reverse=True)
    except OSError:
        return []


def request_run(by):
    st = status()
    if not st["online"]:
        raise RuntimeError("Dịch vụ nhập phim trên máy chủ chưa chạy (hgvm-import-runner)")
    if st.get("state") in ("running", "stopping") or st.get("external") or st["pending_request"]:
        raise RuntimeError("Đang có lượt nhập phim chạy")
    import json
    p = os.path.join(dir_(), "request.json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"id": secrets.token_hex(6), "by": by, "at": int(time.time())}, f, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def request_stop():
    with open(os.path.join(dir_(), "stop"), "w") as f:
        f.write(str(int(time.time())))


def _count_videos(path, depth=3):
    n = 0
    try:
        for e in os.scandir(path):
            if e.is_file(follow_symlinks=False) and e.name.lower().endswith(VIDEO):
                n += 1
            elif depth > 0 and e.is_dir(follow_symlinks=False):
                n += _count_videos(e.path, depth - 1)
    except OSError:
        pass
    return n


def pending(force=False):
    """Phim đang chờ trong Download-new: {kind: [{source, name, videos, locked}]}. Cache 60 giây (NAS chậm)."""
    with _lock:
        if not force and _cache["data"] is not None and time.time() - _cache["at"] < 60:
            return _cache["data"]
        root = download_root()
        out = {"root": root, "ok": True, "items": []}
        if not root or not os.path.isdir(root):
            out["ok"] = False
        else:
            for kind, sub in (("movie", "Movies"), ("tv", "TV Shows")):
                base = os.path.join(root, sub)
                try:
                    sources = sorted(e for e in os.listdir(base) if os.path.isdir(os.path.join(base, e)))
                except OSError:
                    continue
                for src in sources:
                    sp = os.path.join(base, src)
                    for locked, folder in ((False, sp), (True, os.path.join(sp, "LOCKED"))):
                        try:
                            names = sorted(os.listdir(folder))
                        except OSError:
                            continue
                        for name in names:
                            p = os.path.join(folder, name)
                            if name == "LOCKED" or name.startswith(".") or not os.path.isdir(p):
                                continue
                            out["items"].append({"kind": kind, "source": src, "name": name, "locked": locked,
                                                 "videos": _count_videos(p)})
        _cache.update(at=time.time(), data=out)
        return out


# ---------- quét nhanh sau khi một lượt nhập phim xong ----------
# Gói ổn định 3 (06/12/2026): runner tự tải từ cloud ~2 phút/lượt (trigger "cloud"), mỗi lượt xong trước đây kéo theo một lượt
# quét nhanh CẢ thư viện (15–25 s CPU trên tiến trình web) dù không nhập được gì -> web đứng. Nay: lượt nhập TỰ ĐỘNG (cloud/cron)
# được gom lại, tối đa 1 lượt quét mỗi SCAN_GAP giây (mặc định 10 phút); lượt nhập do người bấm (admin, Telegram…) quét ngay.
SCAN_GAP = int(os.environ.get("HGVM_IMPORT_SCAN_GAP", "600"))
AUTO_TRIGGERS = ("cloud", "cron")


def note_finished(pending, last):
    """Một lượt nhập vừa xong (status.json "last") -> trạng thái chờ quét mới: "now" (quét ngay) hoặc "auto" (gom)."""
    if pending == "now" or (last or {}).get("trigger") not in AUTO_TRIGGERS:
        return "now"
    return "auto"


def scan_due(pending, last_scan, now, gap=None):
    """Có nên bắt đầu quét chưa: có lượt nhập chưa quét, và (quét ngay, hoặc đã cách lượt quét trước >= gap)."""
    gap = SCAN_GAP if gap is None else gap
    return bool(pending) and (pending == "now" or now - last_scan >= gap)


def _watch():
    from .library.scanner import ScanBusy, scanner
    seen = (status().get("last") or {}).get("finished_at")
    pending, last_scan = None, float("-inf")
    while True:
        time.sleep(5)
        try:
            last = status().get("last") or {}
            fin = last.get("finished_at")
            if fin and fin != seen:
                seen = fin
                _cache["data"] = None
                pending = note_finished(pending, last)
            if scan_due(pending, last_scan, time.monotonic()):
                try:
                    scanner.start("quick")
                    log.info("lượt nhập phim xong -> quét nhanh (%s)", "ngay" if pending == "now" else "gom, tối đa 1 lần/%d s" % SCAN_GAP)
                    pending, last_scan = None, time.monotonic()
                except ScanBusy:
                    pass   # đang quét (vd một thư mục video mới): thử lại ở vòng sau, vẫn giữ "chờ quét"
        except Exception as e:  # noqa
            log.warning("theo dõi nhập phim lỗi: %s", e)


def start():
    threading.Thread(target=_watch, daemon=True, name="import-watch").start()
