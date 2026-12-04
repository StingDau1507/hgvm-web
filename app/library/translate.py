"""Dịch tóm tắt phim/mùa/tập không phải tiếng Việt sang tiếng Việt bằng Ollama chạy nội bộ (không gửi ra ngoài).

- Bản dịch lưu cache trong bảng translations (khoá = hash văn bản gốc), KHÔNG ghi gì lên NAS.
- Bộ quét gọi localize() khi đọc info.json / TMDB: có sẵn bản dịch thì dùng luôn, nên quét lại không làm mất bản dịch.
- Worker nền dịch dần những đoạn còn thiếu, kiểm tra kết quả (không lẫn chữ Hán/Hàn/Nhật, phải là tiếng Việt).
- Phim đã sửa tay trong admin (meta_locked) không bị đụng tới.
"""
import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from .. import config, db
from . import titles

log = logging.getLogger("hgvm.translate")

# Ký tự chỉ (hoặc gần như chỉ) có trong tiếng Việt
_VI = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)
_VI_WORDS = re.compile(r"\b(và|của|một|những|không|người|được|trong|với|cho|khi|này|là)\b", re.I)
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
_PREFIX = re.compile(r"^\s*(bản dịch|dịch|tóm tắt|translation)\s*[:：]\s*", re.I)

PROMPT = ("Dịch đoạn tóm tắt phim sau sang tiếng Việt tự nhiên, trôi chảy như phần giới thiệu phim trên các trang xem phim "
          "Việt Nam. Giữ nguyên tên riêng (người, địa danh, tổ chức, tên chương trình). Chỉ trả về bản dịch tiếng Việt, "
          "không thêm lời giải thích, không dùng ngoặc kép bao quanh, không dùng chữ Hán.\n\n"
          "Tên phim: {title}\nTóm tắt:\n{text}")

TITLE_PROMPT = (
    "Bạn là biên tập viên của một trang xem phim Việt Nam. Hãy cho biết tên tiếng Việt của {kind} dưới đây.\n"
    "Quy tắc:\n"
    "1. Chỉ dùng tên tiếng Việt chính thức (đã chiếu rạp/truyền hình/Netflix tại Việt Nam) khi bạn CHẮC CHẮN. Không được bịa tên.\n"
    "2. Nếu không chắc, dịch sát nghĩa tên tiếng Anh sang tiếng Việt, ngắn gọn, tự nhiên.\n"
    "3. Nếu tên chỉ là tên riêng (tên người, nhân vật, địa danh, thương hiệu như Arco, Lou, Michael, Shazam, Atlanta) "
    "thì giữ nguyên.\n"
    "4. Tên riêng nằm trong tên dài thì giữ nguyên phần tên riêng, vd \"Harry Potter và Phòng Chứa Bí Mật\".\n"
    "5. Viết hoa chữ cái đầu mỗi từ.\n"
    "Chỉ trả về đúng một dòng là tên phim, không giải thích, không ngoặc kép.\n\n"
    "Tên tiếng Anh: {en}\nTên gốc: {orig}\nNăm: {year}\nTóm tắt: {ov}")
_TITLE_PREFIX = re.compile(r"^\s*(tên tiếng việt|tên phim|tên|title)\s*[:：]\s*", re.I)

status = {"enabled": False, "running": False, "model": None, "pending": 0, "done": 0, "failed": 0,
          "last_error": None, "last_run": None}
_event = threading.Event()
_thread = None


def is_vietnamese(text):
    if not text:
        return True
    t = text.strip()
    marks = len(_VI.findall(t))
    words = len(_VI_WORDS.findall(t))
    return marks >= max(2, len(t) // 60) or (marks >= 1 and words >= 2)


def _hash(text):
    return hashlib.sha1(" ".join(text.split()).encode()).hexdigest()


# Thông báo lỗi của dịch vụ dịch cũ (MyMemory) mà script tải phim từng ghi vào info.json thay cho tóm tắt
_JUNK = re.compile(r"query length limit exceeded|mymemory warning|you used all available free translations|"
                   r"yêu cầu vượt quá giới hạn độ dài|giới hạn yêu cầu tối đa", re.I)


def junk(text):
    """Đoạn "tóm tắt" thực ra là thông báo lỗi -> coi như không có tóm tắt."""
    return bool(text and _JUNK.search(text))


def needs(text):
    return bool(text and text.strip()) and not junk(text) and not is_vietnamese(text)


def cached(text):
    if not needs(text):
        return None
    r = db.q1("SELECT text FROM translations WHERE src_hash=?", (_hash(text),))
    return r["text"] if r and r["text"] else None


def localize(text):
    """Trả bản dịch tiếng Việt nếu đã có trong cache, không thì giữ nguyên."""
    try:
        return cached(text) or text
    except Exception:  # noqa – bảng chưa có / DB bận: không làm hỏng lượt quét
        return text


class Unavailable(Exception):
    pass


# Mô hình đôi khi chép lại khung câu lệnh: "Tên phim: X\nTóm tắt:\n<bản dịch>" -> bỏ phần đầu
_ECHO = re.compile(r"^(?:[^\n]{0,150}\n){0,2}?\s*tóm tắt\s*[:：]\s*", re.I)


def _clean(out):
    out = (out or "").strip()
    out = _ECHO.sub("", out, count=1).strip()
    out = _PREFIX.sub("", out).strip()
    if len(out) >= 2 and out[0] in "\"“'«" and out[-1] in "\"”'»":
        out = out[1:-1].strip()
    return out


def _valid(src, out):
    if not out:
        return "rỗng"
    if _CJK.search(out):
        return "lẫn chữ Hán/Hàn/Nhật"
    if not is_vietnamese(out):
        return "không phải tiếng Việt"
    # chữ Hán/Hàn/Nhật "đặc" hơn chữ Latin: 1 ký tự ≈ 4 ký tự tiếng Việt khi dịch ra
    n = len(src) + 3 * len(_CJK.findall(src))
    if len(out) < n * 0.35 or len(out) > n * 3 + 200:
        return "độ dài bất thường"
    return None


def _call(prompt, temperature):
    s = config.settings
    body = json.dumps({"model": s.translate_model, "prompt": prompt, "stream": False, "think": False, "keep_alive": "5m",
                       "options": {"temperature": temperature, "num_ctx": 4096}}).encode()
    req = urllib.request.Request(s.translate_url + "/api/generate", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r).get("response", "")
    except urllib.error.HTTPError as e:
        raise Unavailable(f"Ollama HTTP {e.code}: {e.read()[:200].decode(errors='ignore')}")
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Unavailable(f"Không kết nối được Ollama: {e}")


def translate(text, title=""):
    """Dịch 1 đoạn. Trả (bản dịch | None, lỗi | None). Ném Unavailable nếu Ollama không chạy."""
    err = None
    for temp in (0.2, 0.6):
        out = _clean(_call(PROMPT.format(title=title or "?", text=text.strip()), temp))
        err = _valid(text, out)
        if not err:
            return out, None
    return None, err


def cached_title(t):
    """Bản dịch tên phim đã có trong cache (None nếu chưa có)."""
    try:
        r = db.q1("SELECT text FROM translations WHERE src_hash=?", (_hash(titles.title_key(t)),))
    except Exception:  # noqa
        return None
    return r["text"] if r and r["text"] else None


def _fold(s):
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def translate_title(t):
    """Đặt tên tiếng Việt cho phim t. Trả (tên | None, lỗi | None). Giữ nguyên tên riêng là hợp lệ."""
    src = t.get("title_en") or t.get("title_vi") or ""
    prompt = TITLE_PROMPT.format(kind="phim bộ" if t.get("kind") == "tv" else "phim", en=src, orig=t.get("original_title") or "",
                                 year=t.get("year") or "", ov=(t.get("overview") or "")[:300])
    err = None
    for temp in (0.2, 0.6):
        out = _call(prompt, temp).strip().splitlines()
        out = _TITLE_PREFIX.sub("", out[0] if out else "").strip().strip("\"“”'«»*").strip()
        if not out:
            err = "rỗng"
        elif _CJK.search(out):
            err = "lẫn chữ Hán/Hàn/Nhật"
        elif len(out) > max(80, len(src) * 3 + 20):
            err = "quá dài"
        elif _fold(out) == _fold(src):  # giữ nguyên tên riêng -> giữ đúng cách viết gốc (BURN·E, Get a Horse!)
            return titles.title_case(src), None
        elif t.get("original_title") and _fold(out) == _fold(t["original_title"]):
            return titles.title_case(t["original_title"]), None
        elif titles.has_vi(out):
            out = titles.title_case(out)
            for w in (" x ", " vs. ", " vs "):  # model hay viết hoa: Hunter X Hunter -> giữ như tên gốc
                if w in f" {src} ":
                    out = out.replace(w.upper().replace("VS", "Vs"), w).replace(w.upper(), w)
            return out, None
        else:
            err = "không phải tiếng Việt"
    return None, err


def _translate_titles():
    """Phim chưa có tên tiếng Việt (sau khi đã thử tên gốc / cache)."""
    from .scanner import search_text
    titles.normalize_all()
    rows = [dict(r) for r in db.q("""SELECT id, kind, title_vi, title_en, original_title, year, overview, genres, directors, "cast"
                                     FROM titles WHERE meta_locked=0 AND status='active'""")]  # phim "Cần xác nhận" giữ tên thư mục
    todo = [r for r in rows if not titles.good_vi(r["title_vi"]) and not titles.good_vi(r["original_title"])]
    for r in todo:
        key = titles.title_key(r)
        h = _hash(key)
        row = db.q1("SELECT text, attempts FROM translations WHERE src_hash=?", (h,))
        if row and (row["text"] or row["attempts"] >= 3):
            continue
        status["pending_titles"] = status.get("pending_titles", len(todo)) - 1
        vi, err = translate_title(r)
        db.x("""INSERT INTO translations(src_hash,src,text,model,attempts,error,created_at) VALUES(?,?,?,?,1,?,?)
                ON CONFLICT(src_hash) DO UPDATE SET text=excluded.text, model=excluded.model,
                attempts=translations.attempts+1, error=excluded.error, created_at=excluded.created_at""",
             (h, key, vi, config.settings.translate_model, err, db.now()))
        if vi:
            r["title_vi"] = vi
            db.x("UPDATE titles SET title_vi=?, search=? WHERE id=? AND meta_locked=0", (vi, search_text(r), r["id"]))
            status["titles_done"] = status.get("titles_done", 0) + 1
            log.info("đặt tên: %s -> %s", r["title_en"] or r["title_vi"], vi)
        else:
            status["failed"] += 1
            log.warning("đặt tên lỗi (%s): %s", err, r["title_en"])
    status["pending_titles"] = 0


def _targets():
    """Các đoạn văn cần dịch: {văn bản gốc: tên phim (ngữ cảnh)}."""
    out = {}
    for r in db.q("SELECT title_vi, title_en, overview FROM titles WHERE overview IS NOT NULL AND overview<>'' AND meta_locked=0"):
        if needs(r["overview"]):
            out.setdefault(r["overview"], r["title_vi"] or r["title_en"] or "")
    for r in db.q("""SELECT t.title_vi, s.overview FROM seasons s JOIN titles t ON t.id=s.title_id
                     WHERE s.overview IS NOT NULL AND s.overview<>'' AND t.meta_locked=0"""):
        if needs(r["overview"]):
            out.setdefault(r["overview"], r["title_vi"] or "")
    for r in db.q("""SELECT t.title_vi, e.overview FROM episodes e JOIN titles t ON t.id=e.title_id
                     WHERE e.overview IS NOT NULL AND e.overview<>'' AND t.meta_locked=0"""):
        if needs(r["overview"]):
            out.setdefault(r["overview"], r["title_vi"] or "")
    return out


def _apply(src, vi):
    n = db.x("UPDATE titles SET overview=?, updated_at=? WHERE overview=? AND meta_locked=0", (vi, db.now(), src)).rowcount
    db.x("UPDATE seasons SET overview=? WHERE overview=? AND title_id IN (SELECT id FROM titles WHERE meta_locked=0)", (vi, src))
    db.x("UPDATE episodes SET overview=? WHERE overview=? AND title_id IN (SELECT id FROM titles WHERE meta_locked=0)", (vi, src))
    return n


def repair():
    """Sửa dữ liệu cũ (chạy mỗi lượt, rẻ & lặp lại được):
    - bản dịch dính khung câu lệnh -> làm sạch, cập nhật cả tóm tắt đang hiển thị;
    - "tóm tắt" là thông báo lỗi dịch vụ dịch (và bản dịch của nó) -> xoá, đánh dấu lấy lại TMDB."""
    fixed = cleared = 0
    for r in db.q("SELECT src_hash, src, text FROM translations WHERE text IS NOT NULL"):
        if junk(r["src"]) or junk(r["text"]):
            for v in (r["src"], r["text"]):
                cleared += db.x("UPDATE titles SET overview=NULL, tmdb_fetched_at=NULL, updated_at=? WHERE overview=? AND meta_locked=0",
                                (db.now(), v)).rowcount
                db.x("UPDATE seasons SET overview=NULL WHERE overview=?", (v,))
                db.x("UPDATE episodes SET overview=NULL WHERE overview=?", (v,))
            db.x("DELETE FROM translations WHERE src_hash=?", (r["src_hash"],))
            continue
        new = _clean(r["text"])
        if new != r["text"] and new:
            db.x("UPDATE translations SET text=? WHERE src_hash=?", (new, r["src_hash"]))
            fixed += db.x("UPDATE titles SET overview=?, updated_at=? WHERE overview=? AND meta_locked=0",
                          (new, db.now(), r["text"])).rowcount
            db.x("UPDATE seasons SET overview=? WHERE overview=?", (new, r["text"]))
            db.x("UPDATE episodes SET overview=? WHERE overview=?", (new, r["text"]))
    for tbl in ("titles", "seasons", "episodes"):
        lock = " AND meta_locked=0" if tbl == "titles" else ""
        for r in db.q(f"SELECT rowid, overview FROM {tbl} WHERE overview LIKE '%tóm tắt%'{lock}"):
            new = _clean(r["overview"])
            if new and new != r["overview"]:
                fixed += db.x(f"UPDATE {tbl} SET overview=? WHERE rowid=?", (new, r["rowid"])).rowcount
        for r in db.q(f"SELECT rowid, overview FROM {tbl} WHERE overview IS NOT NULL AND overview<>''"):
            if junk(r["overview"]):
                extra = ", tmdb_fetched_at=NULL" if tbl == "titles" else ""
                cleared += db.x(f"UPDATE {tbl} SET overview=NULL{extra} WHERE rowid=?", (r["rowid"],)).rowcount
    if fixed or cleared:
        log.info("sửa tóm tắt: %d làm sạch, %d xoá (thông báo lỗi)", fixed, cleared)
    return fixed, cleared


def run_once(limit=None):
    s = config.settings
    status.update(enabled=bool(s.translate_url), model=s.translate_model)
    try:
        repair()
    except Exception:  # noqa
        log.exception("repair overview")
    if not s.translate_url:
        try:
            titles.normalize_all()
        except Exception:  # noqa
            log.exception("normalize titles")
        return
    status.update(running=True, last_error=None, last_run=db.now())
    try:
        _translate_titles()  # tên phim trước (hiện ở mọi nơi), rồi tới tóm tắt
        todo = _targets()
        status["pending"] = len(todo)
        for i, (src, title) in enumerate(todo.items()):
            if limit is not None and i >= limit:
                break
            h = _hash(src)
            row = db.q1("SELECT text, attempts FROM translations WHERE src_hash=?", (h,))
            if row and row["text"]:
                _apply(src, row["text"])
            elif row and row["attempts"] >= 3:
                pass  # đã thử nhiều lần không được – để nguyên bản gốc
            else:
                t0 = time.time()
                vi, err = translate(src, title)  # Unavailable -> dừng lượt này, thử lại sau
                db.x("""INSERT INTO translations(src_hash,src,text,model,attempts,error,created_at) VALUES(?,?,?,?,1,?,?)
                        ON CONFLICT(src_hash) DO UPDATE SET text=excluded.text, model=excluded.model,
                        attempts=translations.attempts+1, error=excluded.error, created_at=excluded.created_at""",
                     (h, src, vi, s.translate_model, err, db.now()))
                if vi:
                    _apply(src, vi)
                    status["done"] += 1
                    log.info("dịch xong (%.1fs): %s", time.time() - t0, title)
                else:
                    status["failed"] += 1
                    log.warning("dịch lỗi (%s): %s", err, title)
            status["pending"] = max(0, len(todo) - i - 1)
    except Unavailable as e:
        status["last_error"] = str(e)
        log.warning("%s", e)
    except Exception as e:  # noqa
        status["last_error"] = str(e)[:300]
        log.exception("translate")
    finally:
        status["running"] = False


def kick():
    _event.set()


def _loop():
    _event.wait(timeout=20)  # chờ app ổn định (hoặc được kick sau lượt quét)
    while True:
        _event.clear()
        run_once()
        _event.wait(timeout=1800)


def start():
    global _thread
    status.update(enabled=bool(config.settings.translate_url), model=config.settings.translate_model)
    if _thread is None:  # khi tắt dịch vẫn chạy để chuẩn hoá tên phim
        _thread = threading.Thread(target=_loop, daemon=True, name="translate")
        _thread.start()
