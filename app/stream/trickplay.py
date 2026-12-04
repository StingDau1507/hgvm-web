"""Ảnh xem trước khi tua (trickplay): một ảnh ghép (sprite) gồm tối đa MAX_FRAMES khung nhỏ cách đều nhau.

Tạo lần đầu có người xem phim (sau vài giây phát), chạy nền từng phim một, ffmpeg ưu tiên thấp và chỉ đọc vài
keyframe (nhảy -ss trước -i) nên không đọc cả file trên NAS. Lưu trong cache/trick/, dùng lại cho mọi lần xem sau.
"""
import json
import logging
import os
import shutil
import subprocess
import threading

from .. import config

log = logging.getLogger("hgvm.trick")

MAX_FRAMES = 100
MIN_INTERVAL = 10
TW = 192  # rộng mỗi khung (px)
COLS = 10
_lock = threading.Lock()
_running = set()
_sem = threading.Semaphore(1)


def _dir(f):
    return os.path.join(config.settings.cache_dir, "trick", f"{f['id']}_{f.get('mtime') or 0}")


def _plan(f):
    dur = float(f.get("duration") or 0)
    if dur < 60:
        return None
    interval = max(MIN_INTERVAL, int(dur / MAX_FRAMES + 0.999))
    n = min(MAX_FRAMES, int(dur // interval))
    w, h = f.get("width") or 16, f.get("height") or 9
    th = max(2, int(TW * h / w / 2) * 2)
    return interval, n, TW, th


def status(f):
    """('ready', meta) | ('pending', None) | ('error', msg)"""
    d = _dir(f)
    meta = os.path.join(d, "meta.json")
    if os.path.exists(meta):
        with open(meta) as fh:
            m = json.load(fh)
        return ("error", m["error"]) if m.get("error") else ("ready", m)
    if _plan(f) is None:
        return "error", "Phim quá ngắn"
    with _lock:
        if f["id"] not in _running:
            _running.add(f["id"])
            threading.Thread(target=_build, args=(dict(f),), daemon=True, name=f"trick-{f['id']}").start()
    return "pending", None


def sprite_path(f):
    return os.path.join(_dir(f), "sprite.jpg")


def _frame(path, t, w, h):
    cmd = ["nice", "-n", "15", config.settings.ffmpeg, "-nostdin", "-v", "error", "-skip_frame", "nokey", "-ss", str(t),
           "-i", path, "-map", "0:v:0", "-frames:v", "1", "-an", "-sn", "-dn",
           "-vf", f"scale={w}:{h}:flags=fast_bilinear,format=rgb24", "-f", "rawvideo", "-"]
    r = subprocess.run(cmd, capture_output=True, timeout=30)
    return r.stdout if len(r.stdout) == w * h * 3 else None


def _build(f):
    from PIL import Image
    d = _dir(f)
    try:
        with _sem:
            interval, n, w, h = _plan(f)
            src = os.path.join(config.settings.roots[f["root_key"]], f["rel_path"])
            rows = (n + COLS - 1) // COLS
            img = Image.new("RGB", (COLS * w, rows * h))
            got = 0
            for i in range(n):
                t = i * interval + min(interval / 2, 5)
                try:
                    raw = _frame(src, t, w, h)
                except (subprocess.TimeoutExpired, OSError):
                    raw = None
                if raw:
                    img.paste(Image.frombytes("RGB", (w, h), raw), ((i % COLS) * w, (i // COLS) * h))
                    got += 1
                elif got == 0 and i >= 2:
                    break  # 3 khung đầu đều lỗi -> bỏ, không cố đọc tiếp
            tmp = d + ".tmp"
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            if got < max(1, n // 2):
                meta = {"error": f"Chỉ lấy được {got}/{n} khung"}
            else:
                img.save(os.path.join(tmp, "sprite.jpg"), quality=72, optimize=True)
                meta = {"interval": interval, "count": n, "cols": COLS, "w": w, "h": h, "offset": min(interval / 2, 5)}
            with open(os.path.join(tmp, "meta.json"), "w") as fh:
                json.dump(meta, fh)
            shutil.rmtree(d, ignore_errors=True)
            os.replace(tmp, d)
            log.info("trickplay file %s: %d/%d khung", f["id"], got, n)
    except Exception:
        log.exception("trickplay file %s", f.get("id"))
    finally:
        with _lock:
            _running.discard(f["id"])
