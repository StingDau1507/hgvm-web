"""Kiểm tra phim có tiếng Việt không (thuyết minh/lồng tiếng hoặc phụ đề Việt).

Quy định: phim tự tải tối thiểu phải có thuyết minh hoặc phụ đề Việt; thiếu cả hai -> ghi chú, quản trị xác nhận thủ công.
- File trên cloud: ffprobe đọc phần đầu file qua ổ gắn rclone (vài MB) + đọc nội dung phụ đề rời.
- File trong thư viện: âm thanh/phụ đề nhúng từ lần quét, phụ đề rời đọc nội dung thật (phụ đề không ghi
  ngôn ngữ trước đây bị coi là tiếng Việt, nhưng script nhập có thể đã trích phụ đề tiếng Anh ra .vtt).
"""
import json
import logging
import os
import re
import subprocess
import threading
import time

from .. import config, db

log = logging.getLogger("hgvm.viet")

VI_LANGS = {"vi", "vie", "vtm", "vietnamese"}
RE_VI_TITLE = re.compile(r"vi[eệ]t|thuy[eế]t\s*minh|l[oồ]ng\s*ti[eế]ng|\btm\b|\blt\b|vietsub", re.I)
RE_VI_NAME = re.compile(r"(^|[ ._\-\[(])(vi|vie|viet|vietnamese|vietsub|tm|thuyet[ ._-]?minh|long[ ._-]?tieng)([ ._\-\])]|$)", re.I)
# chữ chỉ tiếng Việt mới có (không có trong tiếng Pháp/Đức…)
RE_VI_CHARS = re.compile(r"[ăđơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)
SUBS = (".srt", ".vtt", ".ass", ".ssa")


def text_is_vi(text):
    letters = sum(1 for ch in text if ch.isalpha())
    if letters < 200:
        return None  # quá ít chữ để kết luận
    return len(RE_VI_CHARS.findall(text)) / letters > 0.01


def decode_sub(raw):
    """bytes phụ đề (có thể bị cắt ngang) -> chữ. 30/11/2026: đọc 96 KB đầu hay cắt giữa một chữ có dấu UTF-8 -> trước đây
    rơi sang UTF-16 (luôn "giải mã" được) ra chữ rác -> phụ đề Việt bị coi là không phải tiếng Việt (~112 file)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "ignore")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        if e.start >= len(raw) - 3:   # chỉ hỏng ở cuối do cắt ngang
            return raw[:e.start].decode("utf-8-sig", "ignore")
        # nhiều chỗ không hợp lệ: bảng mã cũ của phụ đề Việt
        return raw.decode("cp1258", "replace")


def sub_file_is_vi(path, max_bytes=96 * 1024):
    """Đọc nội dung phụ đề: True/False, None nếu không đọc được."""
    try:
        with open(path, "rb") as f:
            raw = f.read(max_bytes)
    except OSError:
        return None
    text = decode_sub(raw)
    text = re.sub(r"\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}|-->|<[^>]+>|\{[^}]*\}|WEBVTT", " ", text)
    return text_is_vi(text)


def stream_is_vi(s):
    return (s.get("lang") or "").lower() in VI_LANGS or bool(RE_VI_TITLE.search(s.get("title") or ""))


def ffprobe_streams(path, timeout=90):
    """[(loại, lang, title)] các luồng âm thanh/phụ đề; None nếu lỗi."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "stream=codec_type:stream_tags=language,title:format=duration",
                              "-of", "json", path], capture_output=True, text=True, timeout=timeout, errors="ignore")
        if out.returncode != 0:
            return None
        d = json.loads(out.stdout or "{}")
        res = [{"type": s.get("codec_type"), "lang": (s.get("tags") or {}).get("language", ""),
                "title": (s.get("tags") or {}).get("title", "")} for s in d.get("streams", [])]
        try:
            dur = float((d.get("format") or {}).get("duration") or 0)
        except ValueError:
            dur = 0
        if dur:
            res.append({"type": "format", "duration": dur})
        return res
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def check_files(base, files):
    """Kiểm tra bộ file sắp tải (đường dẫn tương đối trong base). Trả {ok, audio, sub, how, checked}."""
    vids = [f["rel"] for f in files if not f["rel"].lower().endswith(SUBS) and f["rel"].lower().endswith(
        (".mkv", ".mp4", ".ts", ".avi", ".m4v", ".mov", ".wmv", ".flv", ".m2ts"))]
    subs = [f["rel"] for f in files if f["rel"].lower().endswith(SUBS)]
    res = {"ok": False, "audio": False, "sub": False, "how": [], "checked": time.time()}
    # phụ đề rời: tên ghi tiếng Việt, hoặc nội dung là tiếng Việt
    for s in subs[:6]:
        stem = os.path.splitext(os.path.basename(s))[0]
        tail = stem.rsplit(".", 1)[-1] if "." in stem else ""
        v = sub_file_is_vi(os.path.join(base, s))
        if v or (v is None and RE_VI_NAME.search("." + tail + ".")):
            res["sub"] = True
            res["how"].append("phụ đề rời tiếng Việt")
            break
    if vids:
        v0 = sorted(vids)[0]
        st = ffprobe_streams(os.path.join(base, v0))
        if st is None:
            # không đọc được file (Google khoá tải/lỗi mạng): chỉ ghi nhận theo tên, KHÔNG dùng để tự tải
            res["unreadable"] = True
            if RE_VI_NAME.search(os.path.basename(v0)):
                res["audio"] = True
                res["how"].append("tên file ghi tiếng Việt (không đọc được file)")
            else:
                res["how"].append("không đọc được file video")
        else:
            res["duration"] = next((x["duration"] for x in st if x["type"] == "format"), None)
            if any(x["type"] == "audio" and stream_is_vi(x) for x in st):
                res["audio"] = True
                res["how"].append("thuyết minh/lồng tiếng")
            if any(x["type"] == "subtitle" and stream_is_vi(x) for x in st):
                res["sub"] = True
                res["how"].append("phụ đề Việt nhúng")
    res["ok"] = (res["audio"] or res["sub"]) and not res.get("unreadable")
    res["how"] = ", ".join(res["how"]) or "không có thuyết minh lẫn phụ đề Việt"
    return res


def label(v):
    if not v:
        return "?"
    if v.get("film_vi"):
        return "Phim Việt"
    if v.get("unreadable"):
        return "Không đọc được file"
    return "Thuyết minh" + (" + phụ đề Việt" if v.get("sub") else "") if v.get("audio") else (
        "Phụ đề Việt" if v.get("sub") else "KHÔNG có tiếng Việt")


# ---------- thư viện ----------
def _root(key):
    return config.settings.roots.get(key)


def file_status(f):
    """(vi_audio, vi_sub) của một file trong thư viện."""
    audio = json.loads(f["audio"] or "[]")
    subs = json.loads(f["subs"] or "[]")
    va = any(stream_is_vi(a) for a in audio)
    vs = False
    for s in subs:
        if s.get("machine"):   # bản dịch máy (.vi.mt.srt) không tính là có phụ đề Việt
            continue
        if s.get("kind") == "file":
            root = _root(f["root_key"])
            v = sub_file_is_vi(os.path.join(root, s["rel"])) if root else None
            if v is None:  # quá ngắn/không đọc được: chỉ tin khi tên ghi rõ .vi/.vie
                v = bool(re.search(r"\.(vi|vie|viet)$", os.path.splitext(os.path.basename(s["rel"]))[0], re.I))
            if v:
                vs = True
                break
        elif stream_is_vi(s):
            vs = True
            break
    if not vs and not any(s.get("kind") == "file" for s in subs):
        # không có phụ đề rời: phụ đề chữ nhúng trong file phim có thể là tiếng Việt dù nhãn ghi khác/để trống
        # -> đọc nội dung bản đã tách sẵn (bộ đệm phụ đề; vi_embed_scan() tách cho file chưa có)
        vs = any(embedded_vi(f, subs))
    burn = f["vi_burn"] if "vi_burn" in f.keys() else None
    return int(va or burn == "tm"), int(vs or burn == "sub")


def _emb_candidates(subs):
    return [n for n, s in enumerate(subs) if s.get("kind") == "emb" and s.get("text") is not False and not s.get("forced")
            and (s.get("codec") or "") not in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle")]


def embedded_vi(f, subs):
    """Với từng phụ đề nhúng dạng chữ: True/False theo nội dung (None nếu chưa tách)."""
    from ..stream import subs as subs_mod
    fd = {"id": f["id"], "mtime": f["mtime"] if "mtime" in f.keys() else None}
    out = []
    for n in _emb_candidates(subs):
        p = subs_mod._cache_path(fd, n)
        out.append(bool(sub_file_is_vi(p)) if os.path.exists(p) else None)
    return out


def vi_embed_scan(limit=20):
    """File chưa có tiếng Việt, không có phụ đề rời nhưng có phụ đề chữ nhúng chưa đọc nội dung -> tách (một lượt đọc file/phim)
    rồi cho kiểm tra lại. Chạy nền từ lịch, mỗi lần vài file."""
    from ..stream import subs as subs_mod
    n = 0
    rows = db.q("""SELECT * FROM files WHERE status='active' AND COALESCE(vi_sub,0)=0 AND COALESCE(vi_audio,0)=0
                   AND subs LIKE '%"emb"%' AND subs NOT LIKE '%"kind": "file"%' AND probed_at IS NOT NULL""")
    for f in rows:
        subs = json.loads(f["subs"] or "[]")
        res = embedded_vi(f, subs)
        if None not in res or not res:
            continue
        root = _root(f["root_key"])
        if not root:
            continue
        fd = dict(f)
        items = [(subs[i]["i"], subs_mod._cache_path(fd, i)) for i, r in zip(_emb_candidates(subs), res) if r is None]
        try:
            subs_mod._extract_group(os.path.join(root, f["rel_path"]), items)
        except Exception as e:  # noqa
            log.debug("tách phụ đề nhúng %s: %s", f["id"], e)
        db.x("UPDATE files SET vi_checked_at=NULL WHERE id=?", (f["id"],))
        n += 1
        if n >= limit:
            break
    return n


_lock = threading.Lock()


def audit(limit=3000):
    """Kiểm tra các file chưa kiểm tra (hoặc đã đổi). Trả số file đã kiểm tra."""
    if not _lock.acquire(blocking=False):
        return 0
    try:
        rows = db.q("""SELECT id, root_key, audio, subs, vi_burn, mtime FROM files WHERE status='active'
                       AND (vi_checked_at IS NULL OR vi_checked_at < COALESCE(probed_at, 0)) LIMIT ?""", (limit,))
        for f in rows:
            try:
                va, vs = file_status(f)
            except Exception as e:  # noqa
                log.debug("kiểm tra tiếng Việt %s: %s", f["id"], e)
                continue
            db.x("UPDATE files SET vi_audio=?, vi_sub=?, vi_checked_at=? WHERE id=?", (va, vs, db.now(), f["id"]))
        if rows:
            log.info("kiểm tra tiếng Việt: %d file", len(rows))
        return len(rows)
    finally:
        _lock.release()


_detect_seen = {"mtime": None}


def ingest_detect():
    """Kết quả công cụ nghe thử/OCR (tools/videtect/vi_detect.py) ở <data>/vi-detect/results.jsonl:
    'tm' = tiếng Việt không gắn nhãn (thuyết minh), 'sub' = Vietsub dính trên hình -> files.vi_burn + vi_audio/vi_sub.
    Chỉ áp khi file chưa đổi (cùng size/mtime) và chưa có vi_burn. Trả số file cập nhật."""
    path = os.path.join(config.settings.data_dir, "vi-detect", "results.jsonl")
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return 0
    if _detect_seen["mtime"] == mt:
        return 0
    n = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            v = r.get("verdict")
            if v not in ("tm", "sub", "none"):
                continue
            db.x("UPDATE files SET vi_probe=? WHERE id=? AND size=? AND mtime=?", (v, r.get("id"), r.get("size"), r.get("mtime")))
            if v == "none":
                continue
            n += db.x("""UPDATE files SET vi_burn=?, vi_audio=CASE WHEN ?='tm' THEN 1 ELSE vi_audio END,
                         vi_sub=CASE WHEN ?='sub' THEN 1 ELSE vi_sub END
                         WHERE id=? AND size=? AND mtime=? AND vi_burn IS NULL""",
                      (v, v, v, r.get("id"), r.get("size"), r.get("mtime"))).rowcount
    _detect_seen["mtime"] = mt
    if n:
        log.info("nhận diện tiếng Việt (nghe thử/OCR): %d file", n)
    return n


_emb_lock = threading.Lock()


def _embed_bg():
    if not _emb_lock.acquire(blocking=False):
        return
    try:
        vi_embed_scan(limit=2)
    except Exception:  # noqa
        log.exception("tách phụ đề nhúng để kiểm tra tiếng Việt")
    finally:
        _emb_lock.release()


def maybe_audit():
    if not _lock.locked():
        threading.Thread(target=audit, daemon=True, name="viet-audit").start()
    if not _emb_lock.locked():
        threading.Thread(target=_embed_bg, daemon=True, name="viet-embed").start()


def title_is_vi_film(t):
    from .titles import vi_native
    try:
        countries = json.loads(t["countries"] or "[]")
    except ValueError:
        countries = []
    return vi_native(t["original_title"]) or "VN" in [c if isinstance(c, str) else c.get("iso_3166_1") for c in countries]


def missing(confirmed=False):
    """Phim trong thư viện thiếu tiếng Việt: phim lẻ không file nào có; phim bộ có tập thiếu.
    confirmed=True: danh sách quản trị đã xác nhận giữ nguyên."""
    rows = db.q("""SELECT t.id, t.kind, t.tmdb_id, t.title_vi, t.title_en, t.original_title, t.year, t.countries, t.poster,
                          t.vi_ok, t.vi_note, t.rel_dir, t.upg_note, t.upg_checked_at,
                          COUNT(f.id) AS n, SUM(CASE WHEN f.vi_audio=1 OR f.vi_sub=1 THEN 1 ELSE 0 END) AS n_vi,
                          SUM(CASE WHEN f.vi_checked_at IS NULL THEN 1 ELSE 0 END) AS n_unchecked
                   FROM titles t JOIN files f ON f.title_id=t.id AND f.status='active'
                   WHERE t.status IN ('active','review') AND t.vi_ok=?
                   GROUP BY t.id HAVING n_vi < n AND n_unchecked=0""", (1 if confirmed else 0,))
    out = []
    for t in rows:
        if t["kind"] == "movie" and t["n_vi"] > 0:
            continue  # phim lẻ: chỉ cần 1 bản có tiếng Việt
        if not confirmed and title_is_vi_film(t):
            continue
        out.append({"title_id": t["id"], "kind": t["kind"], "tmdb_id": t["tmdb_id"], "title": t["title_vi"] or t["title_en"],
                    "year": t["year"], "poster": t["poster"], "files": t["n"], "files_vi": t["n_vi"], "dir": t["rel_dir"],
                    "note": t["vi_note"], "cloud_note": t["upg_note"], "cloud_checked": t["upg_checked_at"]})
    return out
