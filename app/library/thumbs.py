"""Ảnh thu nhỏ cho tập phim: cắt 1 khung hình đẹp từ chính file video (ffmpeg), lưu vào cache ảnh.

- Chỉ ĐỌC file trên NAS; ảnh lưu trong cache (data/cache/images), không ghi gì lên NAS.
- episodes.still: "frame:<file_id>" = ảnh tự cắt, "tmdb:<path>" = ảnh TMDB (ưu tiên, ghi đè ảnh tự cắt),
  "x:<n>" = đã thử n lần không cắt được (giao diện coi như không có ảnh).
- Chạy nền, độ ưu tiên thấp (nice), tối đa 2 file cùng lúc để NAS không quá tải.
"""
import io
import logging
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageStat

from .. import config, db
from . import images

log = logging.getLogger("hgvm.thumbs")
WORKERS = 2
MAX_TRIES = 2

status = {"running": False, "pending": 0, "done": 0, "failed": 0, "last_error": None, "last_run": None}
_event = threading.Event()
_thread = None
_stop = threading.Event()


def has_still(v):
    return bool(v) and not str(v).startswith("x:")


def _duration(path):
    try:
        r = subprocess.run([config.settings.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, timeout=60)
        return float(r.stdout.decode().strip() or 0) or None
    except Exception:  # noqa
        return None


def grab(path, at, width=780):
    """Cắt 1 khung hình (JPEG bytes) quanh giây `at`; bộ lọc thumbnail chọn khung tiêu biểu trong ~30 khung."""
    cmd = ["nice", "-n", "15", config.settings.ffmpeg, "-nostdin", "-v", "error", "-ss", f"{at:.1f}", "-i", path,
           "-map", "0:v:0", "-an", "-sn", "-vf", f"thumbnail=30,scale={width}:-2:flags=bicubic", "-frames:v", "1",
           "-pix_fmt", "yuvj420p", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2", "pipe:1"]
    r = subprocess.run(cmd, capture_output=True, timeout=120)
    if r.returncode != 0 or len(r.stdout) < 1000:
        raise RuntimeError((r.stderr.decode(errors="ignore").strip().splitlines() or ["không có khung hình"])[-1][:200])
    return r.stdout


def _brightness(jpg):
    im = Image.open(io.BytesIO(jpg)).convert("L")
    return ImageStat.Stat(im).mean[0]


def best_frame(path, duration, width=780, fractions=(0.2, 0.35, 0.5)):
    """Khung hình sáng/rõ nhất trong vài vị trí (tránh mở đầu/đen). Trả JPEG bytes."""
    dur = duration or _duration(path) or 0
    spots = [dur * f for f in fractions] if dur > 60 else [min(10.0, dur / 2 if dur else 10.0)]
    best, best_lum, err = None, -1, None
    for at in spots:
        try:
            jpg = grab(path, at, width)
        except Exception as e:  # noqa
            err = e
            continue
        lum = _brightness(jpg)
        if lum > best_lum:
            best, best_lum = jpg, lum
        if lum >= 35:
            break
    if best is None:
        raise RuntimeError(str(err) if err else "không cắt được khung hình")
    return best


_FONT_PATHS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf")


def _font(size):
    from PIL import ImageFont
    for p in _FONT_PATHS:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def strip_subtitle_zone(jpg, keep=0.82):
    """Bỏ phần dưới khung hình (phụ đề cứng hay nằm ở đó), cắt bớt hai bên để giữ tỷ lệ, phóng lại cỡ cũ."""
    im = Image.open(io.BytesIO(jpg)).convert("RGB")
    w, h = im.size
    nh = int(h * keep)
    nw = int(w * keep)
    left = (w - nw) // 2
    im = im.crop((left, 0, left + nw, nh)).resize((w, h), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92)
    return out.getvalue()


def poster_from_frame(jpg, title, year=None):
    """Poster 2:3 từ khung hình: cắt giữa, phủ tối phần dưới, in tên phim (font có dấu tiếng Việt)."""
    from PIL import ImageDraw, ImageFilter
    im = Image.open(io.BytesIO(jpg)).convert("RGB")
    W, H = 780, 1170
    scale = H / im.height
    im = im.resize((max(W, round(im.width * scale)), H), Image.LANCZOS)
    left = (im.width - W) // 2
    im = im.crop((left, 0, left + W, H))
    # nền dưới: làm mờ + tối dần để chữ dễ đọc
    shade = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(shade)
    top = int(H * 0.42)
    for y in range(top, H):
        k = min(1.0, (y - top) / (H * 0.38))  # đậm dần, tới ~80% chiều cao là gần như đen
        d.line([(0, y), (W, y)], fill=int(242 * (k ** 0.8)))
    dark = Image.new("RGB", (W, H), (8, 8, 12))
    im = Image.composite(dark, im, shade)
    draw = ImageDraw.Draw(im)
    words, lines, size = (title or "").split(), [], 76
    while size >= 40:
        f = _font(size)
        lines, cur = [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if draw.textlength(t, font=f) <= W - 80:
                cur = t
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) <= 4:
            break
        size -= 6
    lines = [x for x in lines if x][:5]
    lh = int(size * 1.18)
    y = H - 70 - lh * len(lines) - (50 if year else 0)
    for ln in lines:
        draw.text((40, y), ln, font=f, fill=(245, 245, 250), stroke_width=2, stroke_fill=(0, 0, 0))
        y += lh
    if year:
        draw.text((42, y + 10), str(year), font=_font(36), fill=(225, 29, 72))
    draw.rectangle([0, 0, W, 10], fill=(225, 29, 72))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)
    return out.getvalue()


def _art_pending():
    """Phim thiếu poster/ảnh nền mà không còn nguồn nào khác (TMDB đã lấy xong, hoặc không có mã TMDB)."""
    from . import tmdb
    wait_tmdb = "AND (t.tmdb_id IS NULL OR t.tmdb_fetched_at IS NOT NULL)" if tmdb.enabled() else ""
    rows = db.q(f"""SELECT t.id, t.kind, t.title_vi, t.title_en, t.year, t.poster, t.backdrop FROM titles t
                   WHERE t.status IN ('active','review') {wait_tmdb}
                     AND ((t.poster IS NULL OR t.poster LIKE 'frame:%') OR (t.backdrop IS NULL OR t.backdrop LIKE 'frame:%'))""")
    out = []
    for r in rows:
        r = dict(r)
        need = [k for k in ("poster", "backdrop") if not r[k] or (r[k].startswith("frame:") and not images.has(r["id"], k))]
        if need:
            r["need"] = need
            out.append(r)
    return out


def make_art(t):
    """Tạo poster/ảnh nền cho phim t từ file video (tập 1 với phim bộ)."""
    f = db.q1("""SELECT f.id, f.root_key, f.rel_path, f.duration FROM files f LEFT JOIN episodes e ON e.id=f.episode_id
                 WHERE f.title_id=? AND f.status='active'
                 ORDER BY CASE WHEN e.season>0 THEN 0 ELSE 1 END, e.season, e.episode, f.height DESC LIMIT 1""", (t["id"],))
    if not f:
        raise RuntimeError("không có file")
    path = os.path.join(config.settings.roots[f["root_key"]], f["rel_path"])
    if not os.path.exists(path):
        raise FileNotFoundError("không thấy file (NAS tắt?)")
    jpg = strip_subtitle_zone(best_frame(path, f["duration"], width=1920, fractions=(0.25, 0.4, 0.55, 0.7)))
    marker = f"frame:{f['id']}"
    if "backdrop" in t["need"] and images.store(t["id"], "backdrop", jpg):
        db.x("UPDATE titles SET backdrop=? WHERE id=? AND (backdrop IS NULL OR backdrop LIKE 'frame:%')", (marker, t["id"]))
    if "poster" in t["need"]:
        poster = poster_from_frame(jpg, t["title_vi"] or t["title_en"], t["year"])
        if images.store(t["id"], "poster", poster):
            db.x("UPDATE titles SET poster=? WHERE id=? AND (poster IS NULL OR poster LIKE 'frame:%')", (marker, t["id"]))


def make(ep):
    """ep: dict(id, title_id, root_key, rel_path, duration, still). Trả True nếu tạo được ảnh."""
    path = os.path.join(config.settings.roots[ep["root_key"]], ep["rel_path"])
    if not os.path.exists(path):
        raise FileNotFoundError("không thấy file (NAS tắt?)")
    best = best_frame(path, ep.get("duration"))
    if not images.store(ep["title_id"], "still", best, name=ep["id"]):
        raise RuntimeError("không lưu được ảnh")
    db.x("UPDATE episodes SET still=? WHERE id=? AND (still IS NULL OR still NOT LIKE 'tmdb:%')", (f"frame:{ep['file_id']}", ep["id"]))
    return True


def _pending():
    """Tập chưa có ảnh (hoặc ảnh tự cắt đã mất khỏi cache), mới thêm trước."""
    rows = db.q("""SELECT e.id, e.title_id, e.still, f.id file_id, f.root_key, f.rel_path, f.duration
                   FROM episodes e JOIN files f ON f.id = (SELECT id FROM files WHERE episode_id=e.id AND status='active'
                                                          ORDER BY height DESC, id LIMIT 1)
                   JOIN titles t ON t.id=e.title_id
                   WHERE t.status IN ('active','review') ORDER BY e.added_at DESC""")
    out = []
    for r in rows:
        s = r["still"] or ""
        if s.startswith("x:"):
            try:
                if int(s[2:]) >= MAX_TRIES:
                    continue
            except ValueError:
                continue
            out.append(dict(r))
        elif not s or not images.has(r["title_id"], "still", r["id"]):
            out.append(dict(r))
    return out


def _roots_ok():
    for p in config.settings.roots.values():
        try:
            if os.listdir(p):
                return True
        except OSError:
            pass
    return False


def run_once():
    if not _roots_ok():
        status["last_error"] = "Thư mục NAS trống/không đọc được – tạm dừng tạo ảnh tập"
        return
    status.update(running=True, last_error=None, last_run=db.now())
    try:
        for t in _art_pending():  # poster/ảnh nền cho phim không có nguồn nào khác (ít, làm trước)
            if _stop.is_set():
                break
            try:
                make_art(t)
                status["art_done"] = status.get("art_done", 0) + 1
            except Exception as e:  # noqa
                status["art_failed"] = status.get("art_failed", 0) + 1
                log.warning("ảnh phim lỗi %s: %s", t["title_vi"], e)
        todo = _pending()
        status["pending"] = len(todo)

        def one(ep):
            if _stop.is_set():
                return
            try:
                make(ep)
                status["done"] += 1
            except FileNotFoundError as e:
                status["last_error"] = str(e)
            except Exception as e:  # noqa
                n = int(ep["still"][2:]) + 1 if (ep["still"] or "").startswith("x:") else 1
                db.x("UPDATE episodes SET still=? WHERE id=? AND (still IS NULL OR still LIKE 'x:%' OR still LIKE 'frame:%')",
                     (f"x:{n}", ep["id"]))
                status["failed"] += 1
                status["last_error"] = f"{os.path.basename(ep['rel_path'])}: {e}"[:300]
                log.warning("thumb lỗi %s: %s", ep["rel_path"], e)
            finally:
                status["pending"] = max(0, status["pending"] - 1)

        with ThreadPoolExecutor(WORKERS) as ex:
            list(ex.map(one, todo))
    except Exception as e:  # noqa
        status["last_error"] = str(e)[:300]
        log.exception("thumbs")
    finally:
        status["running"] = False


def kick():
    _event.set()


def _loop():
    _event.wait(timeout=60)
    while not _stop.is_set():
        _event.clear()
        t0 = time.time()
        run_once()
        if status["done"]:
            log.info("ảnh tập: xong %d, lỗi %d (%.0fs)", status["done"], status["failed"], time.time() - t0)
        _event.wait(timeout=3600)


def start():
    global _thread
    if os.environ.get("HGVM_THUMBS", "1") == "1" and _thread is None:
        _thread = threading.Thread(target=_loop, daemon=True, name="thumbs")
        _thread.start()
