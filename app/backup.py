"""Sao lưu database hằng ngày (SQLite online backup -> .db.gz) và khôi phục từ trang quản trị.

- Bản sao lưu nằm ở data/backups/hgvm-YYYYmmdd-HHMMSS[-nhan].db.gz, giữ HGVM_BACKUP_KEEP bản tự động gần nhất.
- Chụp bằng API backup của SQLite: an toàn khi web/dịch vụ TV đang ghi, không cần dừng gì.
- Khôi phục cũng chép NGƯỢC vào file DB đang chạy bằng API backup (không thay file), nên container hgvm-tv đang mở
  cùng file vẫn thấy dữ liệu mới. Trước khi khôi phục luôn tự chụp một bản "truoc-khoi-phuc".
"""
import datetime
import gzip
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time

from . import config, db

log = logging.getLogger("hgvm.backup")
NAME_RE = re.compile(r"^hgvm-(\d{8}-\d{6})(?:-([a-z0-9-]+))?\.db\.gz$")
_lock = threading.Lock()
state = {"running": False, "last_error": None}


def backup_dir():
    return os.path.join(config.settings.data_dir, "backups")


def keep_count():
    return int(os.environ.get("HGVM_BACKUP_KEEP", "14"))


def backup_hour():
    return int(os.environ.get("HGVM_BACKUP_HOUR", "4"))


def _path(name):
    if not NAME_RE.match(name or ""):
        raise ValueError("Tên bản sao lưu không hợp lệ")
    return os.path.join(backup_dir(), name)


def list_backups():
    d = backup_dir()
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d), reverse=True):
            m = NAME_RE.match(n)
            if not m:
                continue
            st = os.stat(os.path.join(d, n))
            ts = int(datetime.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").timestamp())
            out.append({"name": n, "created_at": ts, "size": st.st_size, "label": m.group(2) or "auto"})
    return out


def create(label=None):
    """Chụp DB hiện tại -> file .db.gz. Trả về thông tin bản sao lưu."""
    if label and not re.fullmatch(r"[a-z0-9-]{1,30}", label):
        raise ValueError("Nhãn không hợp lệ")
    with _lock:
        state["running"] = True
        try:
            os.makedirs(backup_dir(), exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            name = f"hgvm-{stamp}{'-' + label if label else ''}.db.gz"
            final = os.path.join(backup_dir(), name)
            t0 = time.time()
            with tempfile.TemporaryDirectory(dir=backup_dir()) as tmp:
                raw = os.path.join(tmp, "hgvm.db")
                src = db.connect()
                dst = sqlite3.connect(raw)
                try:
                    src.backup(dst, pages=4096, sleep=0.01)  # nhường khoá ghi giữa các đợt
                    dst.execute("PRAGMA journal_mode=DELETE")
                    ok = dst.execute("PRAGMA quick_check").fetchone()[0]
                    if ok != "ok":
                        raise RuntimeError(f"Bản chụp hỏng: {ok}")
                finally:
                    dst.close()
                    src.close()
                part = final + ".part"
                with open(raw, "rb") as fi, gzip.open(part, "wb", compresslevel=6) as fo:
                    shutil.copyfileobj(fi, fo, 1024 * 1024)
                os.replace(part, final)
            st = os.stat(final)
            state["last_error"] = None
            log.info("sao lưu DB: %s (%.1f MB, %.1fs)", name, st.st_size / 2**20, time.time() - t0)
            prune()
            return {"name": name, "size": st.st_size, "created_at": int(st.st_mtime), "label": label or "auto"}
        except Exception as e:
            state["last_error"] = str(e)[:300]
            raise
        finally:
            state["running"] = False


def prune():
    """Giữ N bản tự động gần nhất; bản có nhãn (thủ công, trước khôi phục) giữ 30 ngày."""
    keep = keep_count()
    autos = [b for b in list_backups() if b["label"] == "auto"]
    for b in autos[keep:]:
        os.remove(os.path.join(backup_dir(), b["name"]))
    old = time.time() - 30 * 86400
    for b in list_backups():
        if b["label"] != "auto" and b["created_at"] < old:
            os.remove(os.path.join(backup_dir(), b["name"]))


def restore(name):
    """Chép bản sao lưu vào DB đang chạy (tại chỗ). Tự chụp bản 'truoc-khoi-phuc' trước."""
    path = _path(name)
    if not os.path.exists(path):
        raise FileNotFoundError("Không thấy bản sao lưu")
    with tempfile.TemporaryDirectory(dir=backup_dir()) as tmp:
        raw = os.path.join(tmp, "restore.db")
        with gzip.open(path, "rb") as fi, open(raw, "wb") as fo:
            shutil.copyfileobj(fi, fo, 1024 * 1024)
        src = sqlite3.connect(raw)
        try:
            if src.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Bản sao lưu bị hỏng, không khôi phục")
            if src.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                raise RuntimeError("Bản sao lưu không có tài khoản nào, không khôi phục")
            ver = src.execute("PRAGMA user_version").fetchone()[0]
        finally:
            src.close()
        create("truoc-khoi-phuc")
        with _lock:
            src = sqlite3.connect(raw)
            dst = db.connect()
            try:
                src.backup(dst)
            finally:
                src.close()
                dst.close()
    # bản cũ hơn schema hiện tại -> chạy migrate để thêm cột/bảng mới
    db.migrate()
    log.warning("đã khôi phục DB từ %s (schema v%s)", name, ver)
    return {"schema": ver}


def maybe_run():
    """Gọi mỗi phút từ scheduler: chụp một bản mỗi ngày từ HGVM_BACKUP_HOUR giờ."""
    if state["running"]:
        return
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    if now.hour < backup_hour() or db.get_setting("last_backup_day") == today:
        return
    db.set_setting("last_backup_day", today)

    def run():
        try:
            create()
        except Exception as e:  # noqa
            log.exception("sao lưu DB lỗi")
            from . import notify
            notify.send("backup", f"⚠️ Sao lưu database lỗi: {e}")

    threading.Thread(target=run, daemon=True, name="db-backup").start()
