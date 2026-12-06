"""Nguồn phim trên cloud (5 ổ Google Drive mount bằng rclone, CHỈ ĐỌC trong container) cho yêu cầu phim.

1. Chỉ mục: đọc tên thư mục phim (không mở vào trong – rclone rất chậm) theo cấu trúc riêng của từng nguồn,
   tách tên/năm/mã TMDB, đoán phim lẻ hay phim bộ. Làm mới 12 giờ/lần ở luồng nền.
2. Tìm nguồn cho yêu cầu: khớp mã TMDB (TV1K/TV1K1) hoặc tên (Anh/gốc/Việt, bỏ dấu & dấu câu) + năm.
   "Chính xác" = trùng mã TMDB, hoặc trùng tên chính + đúng năm + đúng loại.
3. Chất lượng: chỉ đọc file trong thư mục ứng viên (độ phân giải, nguồn, codec, âm thanh, thuyết minh/phụ đề Việt,
   số tập, dung lượng) rồi chấm điểm "hợp lý cho gia đình" (1080p + tiếng Việt + H.264 cao nhất, REMUX quá nặng bị trừ).
4. Tự động: có nguồn chính xác -> tạo việc tải bản điểm cao nhất; không chắc chắn -> treo ở Quản Trị cho người chọn.
Việc chép thật do dịch vụ trên host làm (tools/import_runner.py) – website không ghi NAS.
"""
import json
import logging
import os
import random
import re
import subprocess
import threading
import time

from .. import config, db, security
from . import tmdb, viet

log = logging.getLogger("hgvm.cloud")

# nguồn -> remote rclone + các mẫu đường dẫn tới thư mục phim ("*" = một cấp thư mục) + loại mặc định
SOURCES = {
    "TV1K": {"remote": "gdrive_tv1k:", "patterns": [("TV Shows/*/*", "tv")]},
    "TV1K1": {"remote": "gdrive_tv1k1:", "patterns": [("Movies/*/*", "movie"), ("TV Shows/*/*", "tv")]},
    "LTTA_2024": {"remote": "gdrive_ltta-2024:", "patterns": [("*/*", None)]},
    "LTTA_Meback": {"remote": "gdrive_ltta-meback:", "patterns": [("LTTA 4K [Back Up]/*/*", None), ("LTTA ME BACKUP/*/*", None)]},
    "LTTA_New": {"remote": "gdrive_ltta-new:", "patterns": [("*", None)]},
}
SKIP_CAT = re.compile(r"music|z18|xxx|adult|^000 up", re.I)
VIDEO = (".mkv", ".mp4", ".ts", ".avi", ".m4v", ".mov", ".wmv", ".flv", ".m2ts")
SUBS = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".sup")
EXTRA = ("info.json", "poster.jpg", "backdrop.jpg", "folder.jpg", "fanart.jpg", "logo.png")
INDEX_REFRESH_SEC = 12 * 3600
RESOLVE_RETRY_SEC = 12 * 3600
# Google Drive từ chối tải file: cannotDownloadFile (chủ sở hữu chặn/bị gắn cờ) -> coi như hỏng lâu dài;
# Bị chặn -> tự chuyển sang nguồn khác.
BLOCK_PATTERNS = (("cannotDownloadFile", 30 * 86400), ("chặn tải", 30 * 86400))
# Lỗi kiểu "hết quota" (Google dùng cả cho file bị giới hạn chỉ-xem/không-cho-tải và file hết quota riêng):
# đọc thử một file ĐỐI CHỨNG đã từng tải được của cùng nguồn –
#   đọc được  -> lỗi riêng file đó: chặn file (1 ngày, lặp lại 7 rồi 30 ngày), lấy nguồn khác, nguồn vẫn chạy;
#   lỗi luôn  -> nguồn hết quota thật: tạm dừng CẢ NGUỒN 1 giờ (lặp lại 2, 4, 8, tối đa 12 giờ), tự chạy lại khi hết hạn.
# Tải xong một việc từ nguồn đó thì đặt lại bậc dừng.
QUOTA_PATTERNS = ("downloadQuotaExceeded", "download quota", "userRateLimitExceeded", "rateLimitExceeded",
                  "dailyLimitExceeded", "quotaExceeded", "quota exceeded")
QUOTA_BASE_SEC, QUOTA_MAX_SEC = 3600, 12 * 3600
FILE_BLOCK_STEPS = (86400, 7 * 86400, 30 * 86400)

RE_TMDB = re.compile(r"\{tmdb-(\d+)\}", re.I)
RE_YEAR = re.compile(r"\((\d{4})(?:\s*[-–]\s*\d{4})?\)")
RE_EPS_SUFFIX = re.compile(r"\s-\s*(\d{1,4})\s*$")
RE_SE = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,4})")
RE_E = re.compile(r"(?:^|[ ._\-\[(])(?:[Ee][Pp]?|t[aậ]p)[ ._]?(\d{1,4})(?!\d)", re.I)

_index_lock = threading.Lock()
_resolve_lock = threading.Lock()


def mount_root():
    return config.settings.cloud_root


def mounted(source=None):
    """Nguồn cloud có đang mount (thư mục nguồn có nội dung) không. source=None: có ít nhất một nguồn.
    Máy làm đầu não mà không có rclone (vd .178 – GĐ C) -> False: KHÔNG tìm nguồn, KHÔNG kiểm bản cloud,
    KHÔNG chặn file/tạm dừng nguồn (đọc lỗi do chưa mount không phải do Google) – chỉ mục cũ giữ nguyên."""
    root = mount_root()

    def ok(src):
        p = os.path.join(root, src)
        try:
            return os.path.isdir(p) and bool(os.listdir(p))
        except OSError:
            return False
    return ok(source) if source else any(ok(s) for s in SOURCES)


# ---------- tên ----------
def norm(s):
    s = security.fold(s or "").replace("&", " and ")
    s = re.sub(r"['’`]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def name_variants(s):
    n = norm(s)
    out = {n} if n else set()
    if n.startswith("the "):
        out.add(n[4:])
    return out


def parse_label(label):
    """Tên thư mục -> (các tên đã chuẩn hoá, năm, mã TMDB, gợi ý phim bộ)."""
    m = RE_TMDB.search(label)
    tmdb_id = int(m.group(1)) if m else None
    s = RE_TMDB.sub("", label)
    alts = re.findall(r"\[([^\]]+)\]", s)          # TV1K: "Tên (Năm) [Tên Việt]"
    s = re.sub(r"\[[^\]]*\]", " ", s)
    is_tv = bool(RE_EPS_SUFFIX.search(s))          # LTTA: "Tên (Năm) - 50" = 50 tập
    s = RE_EPS_SUFFIX.sub("", s)
    ym = RE_YEAR.search(s)
    year = int(ym.group(1)) if ym else None
    if ym:
        before, after = s[:ym.start()], s[ym.end():]
    else:
        before, after = s, ""
    parts = [before] + re.split(r"\s+-\s+|^-|\s*-\s*(?=[A-Za-z])", after)
    names = set()
    for p in parts + alts:
        for q in re.split(r"\s+-\s+|\s+aka\s+", p or "", flags=re.I):
            if q and not re.fullmatch(r"\s*(\d+|4k|uhd|hdr|1080p|2160p|720p)\s*", q, re.I):
                names |= name_variants(q)
    return [n for n in names if len(n) >= 2], year, tmdb_id, is_tv


def kind_hint(path_parts, default):
    if default:
        return default
    joined = " ".join(path_parts).upper()
    if re.search(r"TV|SHOW|SERIES", joined):
        return "tv"
    if re.search(r"MOVIE|REMUX|PHIM LE", joined):
        return "movie"
    return None


# ---------- chỉ mục ----------
def _walk(base, pattern):
    """[(đường dẫn tương đối, [các thư mục cha])] cho mẫu "A/*/*"."""
    levels = pattern.split("/")
    cur = [("", [])]
    for i, lv in enumerate(levels):
        nxt = []
        for rel, parents in cur:
            full = os.path.join(base, rel)
            if lv == "*":
                try:
                    ents = [e for e in os.scandir(full) if e.is_dir() and not e.name.startswith(".")]
                except OSError as ex:
                    raise OSError(f"{full}: {ex}")
                for e in ents:
                    if i < len(levels) - 1 and SKIP_CAT.search(e.name):
                        continue
                    nxt.append((os.path.join(rel, e.name) if rel else e.name, parents + ([e.name] if i < len(levels) - 1 else [])))
            else:
                p = os.path.join(rel, lv) if rel else lv
                if os.path.isdir(os.path.join(base, p)):
                    nxt.append((p, parents + [lv]))
        cur = nxt
    return cur


INDEX_BATCH = 200          # dòng ghi mỗi giao dịch khi làm mới chỉ mục (giữ khoá ghi ngắn: vài chục ms)
INDEX_PAUSE = 0.05         # nghỉ giữa các lô (s) – nhường khoá ghi + CPU cho web


def _index_apply(src, rows, now, batch=None, pause=None):
    """Đồng bộ cloud_items/cloud_names của MỘT nguồn với rows theo kiểu so khác biệt, mỗi lô một giao dịch ngắn.
    Trước đây: một giao dịch DELETE cả nguồn + INSERT lại toàn bộ -> giữ khoá ghi hàng chục giây.
    Giữa các lô người đọc luôn thấy dữ liệu hợp lệ (mỗi phim hoặc bản cũ hoặc bản mới; phim bị bỏ thì xoá sau cùng).
    Trả (thêm, sửa, xoá)."""
    batch = batch or INDEX_BATCH
    pause = INDEX_PAUSE if pause is None else pause
    old = {}
    for r in db.q("SELECT id, rel, kind, year, tmdb_id, label FROM cloud_items WHERE source=?", (src,)):
        old[r["rel"]] = r
    names_old = {}   # so theo tập tên (parse_label lấy từ set -> thứ tự đổi theo tiến trình)
    for r in db.q("""SELECT n.item_id, n.name FROM cloud_names n JOIN cloud_items i ON i.id=n.item_id
                     WHERE i.source=?""", (src,)):
        names_old.setdefault(r["item_id"], []).append(r["name"])
    new_rel = set()
    ops = []   # ("ins", row) | ("upd", id, row) | ("seen", id) | ("del", id)
    for row in rows:
        rel, kind, year, tid, label, names = row
        if rel in new_rel:
            continue   # trùng đường dẫn trong cùng nguồn: giữ bản đầu (UNIQUE(source, rel))
        new_rel.add(rel)
        o = old.get(rel)
        if o is None:
            ops.append(("ins", row))
        elif (o["kind"], o["year"], o["tmdb_id"], o["label"]) != (kind, year, tid, label) or sorted(names_old.get(o["id"], [])) != sorted(names):
            ops.append(("upd", o["id"], row))
        else:
            ops.append(("seen", o["id"]))
    ops += [("del", o["id"]) for rel, o in old.items() if rel not in new_rel]
    n_ins = n_upd = n_del = 0
    for k in range(0, len(ops), batch):
        with db.tx():
            c = db.conn()
            seen = [(now, op[1]) for op in ops[k:k + batch] if op[0] == "seen"]
            if seen:
                c.executemany("UPDATE cloud_items SET seen_at=? WHERE id=?", seen)
            for op in ops[k:k + batch]:
                if op[0] == "ins":
                    rel, kind, year, tid, label, names = op[1]
                    iid = c.execute("INSERT INTO cloud_items(source,rel,kind,year,tmdb_id,label,seen_at) VALUES(?,?,?,?,?,?,?)",
                                    (src, rel, kind, year, tid, label, now)).lastrowid
                    c.executemany("INSERT INTO cloud_names(item_id,name) VALUES(?,?)", [(iid, n) for n in names])
                    n_ins += 1
                elif op[0] == "upd":
                    iid, (rel, kind, year, tid, label, names) = op[1], op[2]
                    c.execute("UPDATE cloud_items SET kind=?, year=?, tmdb_id=?, label=?, seen_at=? WHERE id=?",
                              (kind, year, tid, label, now, iid))
                    c.execute("DELETE FROM cloud_names WHERE item_id=?", (iid,))
                    c.executemany("INSERT INTO cloud_names(item_id,name) VALUES(?,?)", [(iid, n) for n in names])
                    n_upd += 1
                elif op[0] == "del":
                    c.execute("DELETE FROM cloud_items WHERE id=?", (op[1],))   # cloud_names xoá theo ON DELETE CASCADE
                    n_del += 1
        if pause:
            time.sleep(pause)
    return n_ins, n_upd, n_del


def index_refresh():
    if not _index_lock.acquire(blocking=False):
        return
    try:
        root = mount_root()
        total, errors, t0 = 0, [], time.time()
        for src, cfg in SOURCES.items():
            base = os.path.join(root, src)
            rows = []
            try:
                if not os.path.isdir(base) or not os.listdir(base):
                    raise OSError("không đọc được hoặc trống (cloud chưa mount?)")
                for pat, kdef in cfg["patterns"]:
                    for rel, parents in _walk(base, pat):
                        label = os.path.basename(rel)
                        names, year, tid, is_tv = parse_label(label)
                        kind = kind_hint(parents, kdef) or ("tv" if is_tv else None)
                        rows.append((rel, kind, year, tid, label, names))
                        if len(rows) % 500 == 0:
                            time.sleep(INDEX_PAUSE)   # làm chậm có chủ đích: không giữ CPU/GIL liên tục
            except OSError as ex:
                errors.append(f"{src}: {ex}")
                continue  # giữ chỉ mục cũ của nguồn này
            ins, upd, dele = _index_apply(src, rows, db.now())
            total += len(rows)
            log.info("cloud %s: %d phim (thêm %d, sửa %d, bỏ %d)", src, len(rows), ins, upd, dele)
        prev = db.get_setting("cloud_sources") or {}
        ok_any = len(errors) < len(SOURCES)
        db.set_setting("cloud_sources", {"updated": db.now() if ok_any else prev.get("updated"), "tried": db.now(),
                                         "count": total, "errors": errors, "seconds": round(time.time() - t0)})
        log.info("chỉ mục cloud: %d phim, %ds, lỗi: %s", total, time.time() - t0, errors or "không")
    finally:
        _index_lock.release()


def index_status():
    st = db.get_setting("cloud_sources") or {}
    st["count"] = db.q1("SELECT COUNT(*) FROM cloud_items")[0]
    st["running"] = _index_lock.locked()
    return st


# ---------- chất lượng ----------
RE_SEASON_DIR = re.compile(r"(?:season|mua|phan|s)[ ._-]?(\d{1,2})\b", re.I)


def episode_key(rel):
    """"Season 2/Tên E05.mkv" -> "S02E05". Tên file có SxxEyy thì ưu tiên tên file."""
    name = os.path.basename(rel)
    m = RE_SE.search(name)
    if m:
        return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
    m = RE_E.search(name)
    if m:
        season = 1
        parent = os.path.basename(os.path.dirname(rel))
        sm = RE_SEASON_DIR.search(security.fold(parent)) if parent else None
        if sm:
            season = int(sm.group(1))
        return f"S{season:02d}E{int(m.group(1)):02d}"
    return None


def _tags(name):
    f = " " + norm(name) + " "
    res = 2160 if re.search(r" (2160p|4k|uhd) ", f) else 1080 if " 1080p " in f or " 1080i " in f else \
        720 if " 720p " in f else 480 if re.search(r" (480p|576p|sd) ", f) else None
    src = "REMUX" if " remux " in f else "BluRay" if re.search(r" (bluray|blu ray|bdrip|brrip) ", f) else \
        "WEB-DL" if re.search(r" (web dl|webdl|web|webrip|amzn|nf|dsnp|hmax|atvp) ", f) else "HDTV" if " hdtv " in f else None
    codec = "HEVC" if re.search(r" (x265|h265|h 265|hevc) ", f) else "H.264" if re.search(r" (x264|h264|h 264|avc) ", f) else \
        "AV1" if " av1 " in f else None
    audio = "Atmos" if " atmos " in f else "TrueHD" if " truehd " in f else "DTS" if re.search(r" dts", f) else \
        "DD+" if re.search(r" (ddp|dd\+|eac3|ddp5) ", f) else "AAC" if " aac " in f else None
    vi = bool(re.search(r" (vie|viet|tm|thuyet minh|long tieng|lt|vietsub ?tm) ", f))
    hdr = bool(re.search(r" (hdr|hdr10|dv|dovi|dolby vision) ", f))
    return res, src, codec, audio, vi, hdr


def probe(source, rel, depth=2):
    """Đọc file trong thư mục phim trên cloud -> danh sách file + tóm tắt chất lượng."""
    base = os.path.join(mount_root(), source, rel)
    files = []

    def walk(path, sub, d):
        for e in os.scandir(path):
            if e.name.startswith("."):
                continue
            r = os.path.join(sub, e.name) if sub else e.name
            if e.is_dir():
                if d < depth:
                    walk(e.path, r, d + 1)
            elif e.is_file():
                files.append((r, e.stat().st_size))
    walk(base, "", 1)
    vids = [(r, s) for r, s in files if r.lower().endswith(VIDEO)]
    subs = [r for r, _ in files if r.lower().endswith(SUBS)]
    tags = [_tags(os.path.basename(r)) for r, _ in vids] or [_tags(rel)]
    pick = lambda i: max(set(t[i] for t in tags), key=lambda v: sum(1 for t in tags if t[i] == v))  # giá trị phổ biến nhất
    folder_tags = _tags(rel)
    eps = sorted({k for k in (episode_key(r) for r, _ in vids) if k})
    vi_subs = any(re.search(r"(^|[ ._\-\[(])(vi|vie|viet|vietnamese|tv|tieng viet)([ ._\-\])]|$)", norm(os.path.splitext(os.path.basename(s))[0]).replace(" ", "."))
                  or re.search(r"\.(vi|vie)\.(srt|vtt|ass)$", s.lower()) for s in subs)
    out_files = []
    for r, s in files:
        low = r.lower()
        if low.endswith(VIDEO) or low.endswith(SUBS) or os.path.basename(low) in EXTRA:
            out_files.append({"rel": r, "size": s, "ep": episode_key(r) if not os.path.basename(low) in EXTRA else None})
    size = sum(s for _, s in vids)
    return {"files": out_files, "videos": len(vids), "size": size, "max_file": max([s for _, s in vids] or [0]),
            "res": pick(0) or folder_tags[0], "src": pick(1) or folder_tags[1], "codec": pick(2) or folder_tags[2],
            "audio": pick(3) or folder_tags[3], "vi_audio": any(t[4] for t in tags) or folder_tags[4],
            "hdr": any(t[5] for t in tags), "subs": len(subs), "vi_subs": bool(vi_subs), "eps": eps,
            "standard": source.startswith("TV1K")}


def score(q, kind, expected_eps=None):
    """Điểm "hợp lý cho gia đình": 1080p + tiếng Việt + H.264 + đủ tập; REMUX/4K quá nặng bị trừ."""
    if not q or not q.get("videos"):
        return -100
    s = {2160: 22, 1080: 30, 720: 15, 480: 5}.get(q.get("res"), 8)
    s += 25 if q.get("vi_audio") else 0
    s += 15 if q.get("vi_subs") else (4 if q.get("subs") else 0)
    s += {"H.264": 8, "HEVC": 5}.get(q.get("codec"), 2)
    s += {"WEB-DL": 6, "BluRay": 6, "REMUX": -12, "HDTV": 0}.get(q.get("src"), 2)
    s += 5 if q.get("standard") else 0
    gb = (q.get("max_file") or 0) / 1e9
    s -= 15 if gb > 30 else 6 if gb > 15 else 0
    if kind == "tv":
        n = len(q.get("eps") or []) or q.get("videos", 0)
        if expected_eps:
            s += round(30 * min(1.0, n / expected_eps))
        else:
            s += min(n, 30)
    return s


def quality_label(q):
    if not q:
        return ""
    bits = [f"{q['res']}p" if q.get("res") and q["res"] != 2160 else ("4K" if q.get("res") == 2160 else None),
            q.get("src"), q.get("codec"), "HDR" if q.get("hdr") else None, q.get("audio"),
            "Thuyết minh/Lồng tiếng" if q.get("vi_audio") else None,
            "Phụ đề Việt" if q.get("vi_subs") else (f"{q['subs']} phụ đề" if q.get("subs") else None)]
    return " · ".join(b for b in bits if b)


# ---------- thông tin TMDB ----------
def tmdb_info(kind, tmdb_id):
    t = "movie" if kind == "movie" else "tv"
    en = tmdb.get(f"/{t}/{tmdb_id}", {"language": "en-US"}, max_age=7 * 86400)
    try:
        vi = tmdb.get(f"/{t}/{tmdb_id}", {"language": "vi-VN"}, max_age=7 * 86400)
    except tmdb.TmdbError:
        vi = {}
    try:
        alt = tmdb.get(f"/{t}/{tmdb_id}/alternative_titles", {}, max_age=30 * 86400)
        alts = [a.get("title") for a in (alt.get("titles") or alt.get("results") or [])]
    except tmdb.TmdbError:
        alts = []
    date = en.get("release_date") or en.get("first_air_date") or ""
    primary = {en.get("title") or en.get("name"), en.get("original_title") or en.get("original_name"), vi.get("title") or vi.get("name")}
    return {"title_en": en.get("title") or en.get("name"), "year": int(date[:4]) if date[:4].isdigit() else None,
            "date": date, "primary": {n for p in primary if p for n in name_variants(p)},
            "alts": {n for p in alts if p for n in name_variants(p)},
            "genres": [g.get("id") for g in en.get("genres", [])], "countries": en.get("origin_country") or
            [c.get("iso_3166_1") for c in en.get("production_countries", [])],
            "language": en.get("original_language"), "episodes": en.get("number_of_episodes"),
            "runtime": en.get("runtime") or next(iter(en.get("episode_run_time") or []), None)}


def guess_category(kind, info):
    """Thư mục chờ trong Download-new – script nhập phim tự xếp vào đúng thư mục cuối (Chieu-Rap/Korea/…)."""
    g, c = set(info.get("genres") or []), set(info.get("countries") or [])
    if kind == "movie":
        if 16 in g:
            return "Animation"
        if info.get("year") == int(time.strftime("%Y")):
            return "Hot"  # script nhập: Hot + năm nay -> Chieu-Rap
        return "Main"  # -> Tong-Hop
    if 16 in g:
        return "Animation"
    if 99 in g:
        return "Documentary"
    if 10764 in g:
        return "Reality"
    for cc, cat in (("KR", "Asian [Korean]"), ("CN", "Asian [Chinese]"), ("TW", "Asian [Chinese]"), ("HK", "Asian [TVB]"),
                    ("JP", "Asian [Japanese]"), ("TH", "Asian [Thai]"), ("VN", "Asian [Vietnamese]")):
        if cc in c:
            return cat
    if c & {"US", "GB", "CA", "AU", "IE", "NZ"} or info.get("language") == "en":
        return "US"
    return "Asian [Khác]"


MOVIE_CATS = ["Hot", "Animation", "Main"]
TV_CATS = ["US", "Asian [Korean]", "Asian [Chinese]", "Asian [TVB]", "Asian [Japanese]", "Asian [Thai]", "Asian [Vietnamese]",
           "Asian [Khác]", "Animation", "Documentary", "Reality"]


def dest_name(info, tmdb_id):
    t = re.sub(r'[\\/:*?"<>|]+', " ", info.get("title_en") or "Unknown").strip()
    t = re.sub(r"\s+", " ", t)[:120]
    return f"{t} ({info.get('year') or 0}) {{tmdb-{tmdb_id}}}"


# ---------- tìm nguồn ----------
def find(kind, tmdb_id, info):
    """Các thư mục ứng viên: [{source, rel, label, kind, year, exact, why}]."""
    rows = {}
    for r in db.q("SELECT * FROM cloud_items WHERE tmdb_id=?", (tmdb_id,)):
        if r["kind"] in (None, kind):
            rows[(r["source"], r["rel"])] = (r, True, "trùng mã TMDB", True)  # 4 phần tử = khớp theo mã
    names = list(info["primary"] | info["alts"])
    if names:
        q = ",".join("?" * len(names))
        for r in db.q(f"""SELECT DISTINCT i.*, n.name AS hit FROM cloud_names n JOIN cloud_items i ON i.id=n.item_id
                          WHERE n.name IN ({q})""", tuple(names)):
            key = (r["source"], r["rel"])
            if key in rows or (r["kind"] and r["kind"] != kind) or (r["tmdb_id"] and r["tmdb_id"] != tmdb_id):
                continue
            y, want = r["year"], info.get("year")
            if want and y and abs(y - want) > 1:
                continue
            name_ok = r["hit"] in info["primary"] and bool(want and y == want)
            exact = name_ok and r["kind"] == kind
            why = "trùng tên + năm" if exact else ("trùng tên, " + ("lệch năm" if y and want and y != want else
                                                                   "thiếu năm" if not y else "chưa rõ phim lẻ/bộ" if not r["kind"]
                                                                   else "tên phụ"))
            rows[key] = (r, exact, why, name_ok, r["hit"])
    return [{"source": v[0]["source"], "rel": v[0]["rel"], "label": v[0]["label"], "kind": v[0]["kind"], "year": v[0]["year"],
             "exact": v[1], "why": v[2], "name_ok": v[3], "hit": v[4] if len(v) > 4 else None, "by_id": len(v) == 4}
            for v in rows.values()]


def library_episodes(kind, tmdb_id):
    if kind != "tv":
        return set()
    return {f"S{r['season']:02d}E{r['episode']:02d}" for r in db.q(
        """SELECT e.season, e.episode FROM episodes e JOIN titles t ON t.id=e.title_id
           WHERE t.kind='tv' AND t.tmdb_id=? AND EXISTS (SELECT 1 FROM files f WHERE f.episode_id=e.id AND f.status='active')""",
        (tmdb_id,))}


def resolve(kind, tmdb_id, max_probe=8, vi=True):
    """Tìm + đọc chất lượng các nguồn của một phim. Trả (candidates đã sắp theo điểm, info)."""
    info = tmdb_info(kind, tmdb_id)
    cands = find(kind, tmdb_id, info)
    cands.sort(key=lambda c: (not c["exact"], c["source"]))
    for c in cands[:max_probe]:
        try:
            q = probe(c["source"], c["rel"])
            c["quality"] = {k: v for k, v in q.items() if k != "files"}
            c["label_q"] = quality_label(q)
            c["score"] = score(q, kind, info.get("episodes"))
            if not c["kind"]:  # nguồn không ghi loại (LTTA_New…): đoán theo file bên trong
                n = max(len(q["eps"]), q["videos"])
                c["kind"] = "tv" if n >= 2 else "movie" if n == 1 else None
                if c["kind"] == kind and c.pop("name_ok", False):
                    c["exact"], c["why"] = True, "trùng tên + năm (loại theo file)"
                elif c["kind"] and c["kind"] != kind:
                    c["score"], c["why"] = -100, "khác loại (phim lẻ/bộ)"
        except OSError as e:
            c["quality"], c["score"], c["label_q"] = None, -100, f"không đọc được: {e}"
    # Chỉ tự tải khi chắc chắn 100%: thư mục ghi đúng mã TMDB, hoặc trùng tên chính + đúng năm + đúng loại
    # VÀ trên TMDB không có phim nào khác cùng tên cùng năm. Còn lại -> chờ quản trị xác nhận.
    bad = rejected_sources(kind, tmdb_id)
    blocked = blocked_sources()
    paused = quota_paused()
    for c in cands:
        if c["exact"] and not c.get("by_id"):
            other = name_clash(kind, tmdb_id, c.get("hit"), info.get("year"))
            if other:
                c["exact"] = False
                c["why"] = "trùng tên + năm nhưng TMDB còn phim khác cùng tên/năm (" + ", ".join(other[:3]) + ") – cần xác nhận"
        bl = blocked.get(f"{c['source']}/{c['rel']}")
        if bl:
            c["blocked"] = bl["why"]
        qp = paused.get(c["source"])
        if qp:
            c["blocked"], c["quota"] = "hết quota Google – tự thử lại lúc " + time.strftime("%H:%M %d/%m", time.localtime(qp["until"])), True
        if (c["source"], c["rel"]) in bad:
            c["exact"], c["rejected"] = False, True
            c["why"] = "đã xác nhận KHÔNG đúng phim này"
        c.pop("hit", None)
    cands.sort(key=lambda c: (bool(c.get("rejected")), not c["exact"], -(c.get("score") if c.get("score") is not None else -100)))
    # tiếng Việt: kiểm tra thật bộ file sẽ tải (tối đa 4 nguồn đầu); phim Việt thì không cần
    film_vi = info.get("language") == "vi"
    for c in (cands[:4] if vi else []):
        if c.get("rejected") or (c.get("score") is not None and c["score"] <= -100):
            continue
        if film_vi:
            c["vi"] = {"ok": True, "film_vi": True, "how": "phim Việt"}
        elif c.get("quota") or quota_paused().get(c["source"]):  # đang hết quota: không đọc thử (đọc sẽ lỗi và bị coi nhầm là file hỏng)
            c["vi"] = {"ok": False, "how": "chưa kiểm tra – nguồn đang hết quota"}
        else:
            try:
                c["vi"] = vi_check(kind, tmdb_id, c["source"], c["rel"])
            except OSError as e:
                c["vi"] = {"ok": False, "unreadable": True, "how": f"không đọc được: {e}"}
            # chưa mount trên MÁY NÀY (vd .178 đầu não không có rclone) -> không phải lỗi nguồn: không chặn/tạm dừng.
            # (lỗi do runner ở máy CÓ mount báo về vẫn đi qua classify_unreadable như cũ)
            if c["vi"].get("unreadable") and not c.get("blocked") and not mounted(c["source"]):
                c["vi"]["how"] = "chưa kiểm tra – nguồn chưa mount trên máy này"
            elif c["vi"].get("unreadable") and not c.get("blocked"):
                what, _ = classify_unreadable(c["source"], c["rel"], "không đọc được file")
                c["blocked"] = "nguồn hết quota Google" if what == "source" else "không đọc được file (chỉ cho xem/không cho tải?)"
                if what == "source":
                    c["quota"] = True
        c["vi_label"] = viet.label(c["vi"])
    return cands, info


def job_files(kind, tmdb_id, source, rel, replace=False):
    """Danh sách file sẽ tải (giống create_job): bỏ tập đã có, phim lẻ chỉ 1 bản."""
    q = probe(source, rel)
    have = set() if replace else library_episodes(kind, tmdb_id)
    files = [f for f in q["files"] if not (f["ep"] and f["ep"] in have)
             and not ("/" in f["rel"] and os.path.basename(f["rel"]).lower() in EXTRA)]
    if kind == "movie":
        files = pick_movie_files(files)
    return q, files


def vi_check(kind, tmdb_id, source, rel):
    """Bộ file sẽ tải có thuyết minh hoặc phụ đề Việt không (đọc file thật trên cloud). Phim bộ: kiểm tra tập đầu."""
    _, files = job_files(kind, tmdb_id, source, rel)
    if kind == "tv":
        vids = sorted(f["rel"] for f in files if f["rel"].lower().endswith(VIDEO))
        if vids:
            first = vids[0]
            stem = os.path.splitext(os.path.basename(first))[0].lower()
            d = os.path.dirname(first)
            files = [f for f in files if f["rel"] == first or (f["rel"].lower().endswith(SUBS) and os.path.dirname(f["rel"]) == d
                     and (os.path.basename(f["rel"]).lower().startswith(stem) or f.get("ep") == episode_key(first)))]
    return viet.check_files(os.path.join(mount_root(), source, rel), files)


def name_clash(kind, tmdb_id, hit, year):
    """Các phim KHÁC trên TMDB có cùng tên (đã chuẩn hoá) và cùng năm -> tên khớp không đủ để chắc chắn."""
    if not hit or not year:
        return ["thiếu tên/năm"]
    try:
        res = tmdb.search(kind, hit, year)
    except tmdb.TmdbError:
        return ["không tra được TMDB"]
    out = []
    for r in res:
        if r["tmdb_id"] == tmdb_id or r.get("year") != year:
            continue
        names = name_variants(r.get("title") or "") | name_variants(r.get("original_title") or "")
        if hit in names:
            out.append(f"TMDB {r['tmdb_id']}")
    return out


def rejected_sources(kind, tmdb_id):
    return {(r["source"], r["rel"]) for r in db.q("SELECT source, rel FROM cloud_rejects WHERE kind=? AND tmdb_id=?", (kind, tmdb_id))}


def reject_source(kind, tmdb_id, source, rel, by=None, undo=False):
    """Quản trị xác nhận một nguồn KHÔNG đúng phim (hoặc bỏ xác nhận). Hủy việc tải chưa xong từ nguồn đó.
    Mọi nguồn đều sai -> yêu cầu chuyển sang "Xử lý sau". Trả danh sách ứng viên đã cập nhật."""
    if undo:
        db.x("DELETE FROM cloud_rejects WHERE kind=? AND tmdb_id=? AND source=? AND rel=?", (kind, tmdb_id, source, rel))
    else:
        db.x("INSERT OR IGNORE INTO cloud_rejects(kind,tmdb_id,source,rel,by_user,created_at) VALUES(?,?,?,?,?,?)",
             (kind, tmdb_id, source, rel, by, db.now()))
        n = db.x("""UPDATE fetch_jobs SET status='cancelled', error='Nguồn bị xác nhận không đúng phim', updated_at=?, finished_at=?
                    WHERE req_key=? AND source=? AND rel=? AND status IN ('queued','copying','error')""",
                 (db.now(), db.now(), f"{kind}:{tmdb_id}", source, rel)).rowcount
        if n:
            db.x("UPDATE requests SET status='pending', updated_at=? WHERE kind=? AND tmdb_id=? AND status='approved'",
                 (db.now(), kind, tmdb_id))
            export_queue()
    r = db.q1("SELECT candidates FROM requests WHERE kind=? AND tmdb_id=? AND candidates IS NOT NULL ORDER BY id LIMIT 1",
              (kind, tmdb_id))
    cands = json.loads(r["candidates"]) if r else []
    bad = rejected_sources(kind, tmdb_id)
    for c in cands:
        if (c["source"], c["rel"]) in bad:
            c["exact"], c["rejected"], c["why"] = False, True, "đã xác nhận KHÔNG đúng phim này"
        elif c.get("rejected"):
            c.pop("rejected")
            c["why"] = "đã bỏ xác nhận sai – bấm Tìm lại để kiểm tra lại"
    cands.sort(key=lambda c: (bool(c.get("rejected")), not c["exact"], -(c.get("score") if c.get("score") is not None else -100)))
    db.x("UPDATE requests SET candidates=? WHERE kind=? AND tmdb_id=?", (json.dumps(cands, ensure_ascii=False), kind, tmdb_id))
    if cands and all(c.get("rejected") for c in cands):
        set_hold(kind, tmdb_id, True, "Các nguồn tìm được đều không đúng – chờ nguồn mới")
    return cands


def set_hold(kind, tmdb_id, hold, note=None):
    """Hàng "Xử lý sau": không tự tìm/tải lại, chỉ xem lại khi chỉ mục cloud có nguồn mới."""
    db.x("UPDATE requests SET hold=?, hold_note=?, updated_at=? WHERE kind=? AND tmdb_id=? AND status='pending'",
         (1 if hold else 0, note if hold else None, db.now(), kind, tmdb_id))


def active_job(key):
    return db.q1("SELECT * FROM fetch_jobs WHERE req_key=? AND status IN ('preparing','queued','copying','importing') ORDER BY id DESC LIMIT 1",
                 (key,))


def create_job(kind, tmdb_id, source, rel, category=None, auto=False, by=None, info=None, replace=False, upgrade=0):
    """Tạo việc tải: đọc lại danh sách file, bỏ tập đã có trong thư viện."""
    if source not in SOURCES or ".." in rel.split("/") or rel.startswith("/"):
        raise ValueError("Nguồn không hợp lệ")
    key = f"{kind}:{tmdb_id}"
    if active_job(key):
        raise ValueError("Phim này đang được tải")
    info = info or tmdb_info(kind, tmdb_id)
    cat = category or guess_category(kind, info)
    if cat not in (MOVIE_CATS if kind == "movie" else TV_CATS):
        raise ValueError("Thư mục không hợp lệ")
    q, files = job_files(kind, tmdb_id, source, rel, replace)  # phim lẻ: chỉ 1 bản tốt nhất (trừ CD1/CD2)
    vids = [f for f in files if f["rel"].lower().endswith(VIDEO)]
    if not vids:
        raise ValueError("Không còn tập/file nào cần tải (đã có đủ trong thư viện)")
    if kind == "tv":  # tập theo thứ tự S01E01, S01E02…; file không rõ tập đi cùng lượt đầu
        files.sort(key=lambda f: (f["ep"] is not None, f["ep"] or "", f["rel"]))
    now = db.now()
    backlog = int(is_backlog(kind, tmdb_id))
    jid = db.x("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,title,year,source,rel,category,dest_name,files,quality,auto,by_user,
                  bytes_total,backlog,upgrade,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (key, kind, tmdb_id, info.get("title_en"), info.get("year"), source, rel, cat, dest_name(info, tmdb_id),
                json.dumps(files, ensure_ascii=False), quality_label(q), int(auto), by,
                sum(f["size"] for f in files), backlog, int(upgrade), now, now)).lastrowid
    db.x("UPDATE requests SET status='approved', hold=0, hold_note=NULL, updated_at=? WHERE kind=? AND tmdb_id=? AND status='pending'",
         (now, kind, tmdb_id))
    export_queue()
    log.info("tạo việc tải #%d %s từ %s/%s (%s%s, %d file)", jid, key, source, rel, "tự động" if auto else by,
             ", tồn đọng" if backlog else "", len(files))
    return jid


RE_PART = re.compile(r"(?:^|[ ._\-\[(])(?:cd|disc|dvd|part|pt)[ ._\-]?(\d{1,2})(?=$|[ ._\-\])])", re.I)


def _stem(rel):
    return os.path.splitext(os.path.basename(rel))[0].lower()


def is_multi_part(names):
    """Phim chia phần (CD1/CD2, Part 1/Part 2): mọi file đều có số phần, các số khác nhau, phần tên còn lại giống nhau."""
    marks, rests = [], set()
    for n in names:
        m = list(RE_PART.finditer(_stem(n)))
        if not m:
            return False
        marks.append(m[-1].group(1))
        rests.add(RE_PART.sub(" ", _stem(n)).strip())
    return len(set(marks)) == len(marks) and len(rests) == 1


def file_score(rel, size, subs=()):
    """Điểm 1 file video theo chuẩn gia đình (giống score(): tiếng Việt > 1080p > H.264…), hoà thì file lớn hơn."""
    res, src, codec, audio, vi, hdr = _tags(os.path.basename(rel))
    st = _stem(rel)
    vi_sub = any(_stem(x).startswith(st) and re.search(r"(^|[._ \-])(vi|vie|viet)$", _stem(x)) for x in subs)
    q = {"videos": 1, "res": res, "src": src, "codec": codec, "vi_audio": vi, "vi_subs": vi_sub,
         "subs": sum(1 for x in subs if _stem(x).startswith(st)), "max_file": size}
    return score(q, "movie"), size


def pick_movie_files(files):
    """Thư mục phim lẻ có nhiều bản -> giữ 1 bản tốt nhất + phụ đề của nó + file phụ (info.json…)."""
    vids = [f for f in files if f["rel"].lower().endswith(VIDEO)]
    if len(vids) <= 1 or is_multi_part([f["rel"] for f in vids]):
        return files
    subs = [f["rel"] for f in files if f["rel"].lower().endswith(SUBS)]
    best = max(vids, key=lambda f: file_score(f["rel"], f["size"], subs))
    others = [_stem(f["rel"]) for f in vids if f is not best]
    bst = _stem(best["rel"])
    out = []
    for f in files:
        low = f["rel"].lower()
        if low.endswith(VIDEO):
            if f is best:
                out.append(f)
        elif low.endswith(SUBS):
            st = _stem(f["rel"])
            # phụ đề của bản khác: bỏ; phụ đề chung (không gắn với bản nào) hoặc của bản được chọn: giữ
            if st.startswith(bst) or not any(st.startswith(o) for o in others):
                out.append(f)
        else:
            out.append(f)
    log.info("phim lẻ nhiều bản: chọn %s, bỏ %d bản", best["rel"], len(vids) - 1)
    return out


def is_backlog(kind, tmdb_id):
    """Phim chỉ có yêu cầu tồn đọng (không thành viên nào yêu cầu)."""
    return not db.q1("""SELECT 1 FROM requests WHERE kind=? AND tmdb_id=? AND backlog=0
                        AND status IN ('pending','approved')""", (kind, tmdb_id))


# ---------- tự động xử lý yêu cầu ----------
def blocked_sources():
    """{"nguồn/thư mục": {"until", "why"}} còn hiệu lực."""
    st = db.get_setting("cloud_blocked") or {}
    now = time.time()
    return {k: v for k, v in st.items() if (v.get("until") or 0) > now}


def block_source(source, rel, why, ttl=None, count=True):
    """Chặn một thư mục/file nguồn. ttl=None: tăng dần theo số lần bị chặn (FILE_BLOCK_STEPS).
    count=False: chặn tạm, không tính là một lần bị chặn."""
    now = time.time()
    st = {k: v for k, v in (db.get_setting("cloud_blocked") or {}).items()
          if (v.get("until") or 0) > now - 60 * 86400}  # nhớ 60 ngày để tăng thời hạn khi bị lại
    key = f"{source}/{rel}"
    n = ((st.get(key) or {}).get("n") or 0) + int(count)
    if ttl is None:
        ttl = FILE_BLOCK_STEPS[min(max(n, 1), len(FILE_BLOCK_STEPS)) - 1]
    st[key] = {"until": now + ttl, "why": why, "at": db.now(), "n": n}
    db.set_setting("cloud_blocked", st)
    return now + ttl


_alive_cache = {}


CONTROL_MIN_AGE = 3 * 3600


def _control_files(source, exclude=None):
    """File video của nguồn đã từng tải thành công – làm đối chứng. Ưu tiên phim tải xong từ 3 giờ trước:
    phim vừa chép xong còn nằm trong bộ nhớ đệm của Linux, đọc thử "được" mà không hề hỏi Google
    (24/11: cả 3 nguồn hết quota nhưng bị xếp nhầm thành hàng chục file "bị giới hạn riêng")."""
    old, recent = [], []
    cutoff = db.now() - CONTROL_MIN_AGE
    for j in db.q("""SELECT rel, files, finished_at FROM fetch_jobs WHERE source=? AND status='done'
                     ORDER BY (COALESCE(finished_at, 0) < ?) DESC, id DESC LIMIT 30""", (source, cutoff)):
        for f in json.loads(j["files"] or "[]"):
            if f["rel"].lower().endswith(VIDEO) and (f.get("size") or 0) > 50e6:
                path = os.path.join(mount_root(), source, j["rel"], f["rel"])
                if path != exclude:
                    (old if (j["finished_at"] or 0) < cutoff else recent).append((path, f["size"]))
    return old + recent


def source_alive(source, exclude=None, timeout=60):
    """Nguồn còn tải được không: đọc 256 KB ở vị trí ngẫu nhiên của file đối chứng (tránh bộ nhớ đệm của rclone).
    True/False; None nếu không có file đối chứng. Ghi nhớ 10 phút."""
    c = _alive_cache.get(source)
    if c and time.time() - c[0] < 600:
        return c[1]
    res = None
    for path, size in _control_files(source, exclude)[:2]:
        bs = 256 * 1024
        skip = random.randint(1, max(1, int(size // bs) - 2))
        try:
            # iflag=direct: bỏ qua bộ nhớ đệm của Linux, buộc rclone hỏi Google thật
            out = subprocess.run(["dd", f"if={path}", f"bs={bs}", "count=1", f"skip={skip}", "iflag=direct", "status=none"],
                                 capture_output=True, timeout=timeout)
            ok = out.returncode == 0 and len(out.stdout) == bs
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            res = True
            break
        if os.path.exists(path):  # file đối chứng còn đó mà đọc lỗi -> nguồn lỗi
            res = False
    _alive_cache[source] = (time.time(), res)
    log.info("đọc thử file đối chứng nguồn %s: %s", source, {True: "được", False: "LỖI", None: "không có file đối chứng"}[res])
    return res


def classify_unreadable(source, rel, why, path=None):
    """Một file/thư mục của nguồn không tải/đọc được -> xác định lỗi riêng file hay cả nguồn hết quota.
    Trả ("source", until) hoặc ("file", until)."""
    p = quota_paused().get(source)
    if p:  # nguồn đã đang tạm dừng: không tính thêm lần
        return "source", p["until"]
    if source_alive(source, exclude=path) is False:
        return "source", quota_pause(source, why)
    # nhiều file KHÁC NHAU của cùng nguồn lần lượt bị từ chối trong 2 giờ: gần như chắc chắn cả nguồn/tài khoản hết
    # quota (hiếm khi nhiều file cùng bị giới hạn riêng một lúc) -> tạm dừng nguồn, không khoá oan từng file
    if why in QUOTA_PATTERNS:
        since = db.now() - 2 * 3600
        recent = [k for k, v in blocked_sources().items() if k.startswith(source + "/") and k != f"{source}/{rel}"
                  and (v.get("at") or 0) >= since and any(p in (v.get("why") or "") for p in QUOTA_PATTERNS)]
        if len(recent) >= 2:
            return "source", quota_pause(source, f"{why} – {len(recent) + 1} file liên tiếp")
    if why in QUOTA_PATTERNS:
        why = f"không cho tải – chỉ cho xem hoặc hết quota riêng file ({why})"
    return "file", block_source(source, rel, why)


def quota_state():
    return db.get_setting("cloud_quota") or {}


def quota_paused():
    """{nguồn: {"until", "why", "n"}} đang tạm dừng vì hết quota Google."""
    now = time.time()
    return {k: v for k, v in quota_state().items() if (v.get("until") or 0) > now}


def quota_pause(source, why):
    st = quota_state()
    e = st.get(source) or {}
    # lại hết quota trong vòng 6 giờ sau lần dừng trước -> dừng lâu gấp đôi
    n = (e.get("n") or 0) + 1 if (e.get("until") or 0) > time.time() - 6 * 3600 else 1
    until = time.time() + min(QUOTA_MAX_SEC, QUOTA_BASE_SEC * 2 ** (n - 1))
    st[source] = {"until": until, "n": n, "why": why, "at": db.now()}
    db.set_setting("cloud_quota", st)
    _alive_cache.pop(source, None)
    log.warning("nguồn %s hết quota Google (%s) – tạm dừng tới %s", source, why, time.strftime("%H:%M %d/%m", time.localtime(until)))
    return until


def quota_reset(source):
    st = quota_state()
    if (st.get(source) or {}).get("n"):
        st[source]["n"] = 0
        db.set_setting("cloud_quota", st)


def quota_last_resume():
    """Thời điểm gần nhất một nguồn hết thời gian tạm dừng (để dò lại các yêu cầu đã tìm trong lúc dừng)."""
    now = time.time()
    return max([v["until"] for v in quota_state().values() if (v.get("until") or 0) <= now] or [0])


def _error_blob(job, error):
    """Nội dung lỗi + các dòng rclone.log của file lỗi (runner bản cũ không ghi lý do)."""
    texts = [error or ""]
    m = re.search(r": (.+?) \(rclone", error or "")
    fname = os.path.basename(m.group(1)) if m else None
    if fname:
        try:
            with open(os.path.join(fetch_dir(), "rclone.log"), "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 512 * 1024))
                tail = f.read().decode("utf-8", "replace")
            hdr = f"#{job['id']} "
            i = tail.rfind(hdr)
            texts.append("\n".join(ln for ln in tail[i if i >= 0 else 0:].splitlines() if fname in ln or "ERROR" in ln))
        except OSError:
            pass
    return "\n".join(texts)


def _quota_reason(job, error, blob=None):
    blob = (blob if blob is not None else _error_blob(job, error)).lower()
    return next((p for p in QUOTA_PATTERNS if p.lower() in blob), None)


def _block_reason(job, error, blob=None):
    """Lỗi chép có phải do nguồn chặn tải không -> (lý do, thời hạn) hoặc None."""
    blob = blob if blob is not None else _error_blob(job, error)
    for pat, ttl in BLOCK_PATTERNS:
        if pat.lower() in blob.lower():
            return pat, ttl
    return None


def _on_job_error(j, error):
    """Việc tải lỗi do nguồn chặn tải -> ghi nhớ nguồn bị chặn, tìm lại nguồn khác cho yêu cầu.
    Hết quota Google -> tạm dừng cả nguồn, yêu cầu chờ rồi tự tải lại khi có quota (hoặc lấy nguồn khác)."""
    if j["source"] == "AIO":  # nguồn AIOStreams (debrid/HLS): không phải ổ Google – để quản trị thử lại/chọn bản khác
        log.info("việc tải AIOStreams #%s lỗi: %s", j["id"], (error or "")[:200])
        return False
    blob = _error_blob(j, error)
    q = _quota_reason(j, error, blob)
    if q:
        # chưa biết lỗi riêng file (chỉ cho xem/không cho tải) hay cả nguồn hết quota: tạm chặn file 1 giờ,
        # đọc thử file đối chứng ở luồng nền rồi kết luận
        block_source(j["source"], j["rel"], f"{q} – đang kiểm tra", 3600, count=False)
        db.x("UPDATE fetch_jobs SET error=? WHERE id=?", (
            f"Google từ chối tải ({q}) – đang kiểm tra: file bị giới hạn chỉ cho xem hay nguồn hết quota. {error or ''}"[:500], j["id"]))
        threading.Thread(target=_classify_job_error, args=(dict(j), q, error), daemon=True, name="cloud-quota-check").start()
        why = None
    else:
        r = _block_reason(j, error, blob)
        if not r:
            # lỗi chép không rõ lý do (mạng, mount rclone…): chặn tạm 6 giờ để không chép lại ngay cùng file mỗi vài phút
            # (24/11: "Freedom Writers" bị thử lại 11 lần liên tiếp)
            block_source(j["source"], j["rel"], "lỗi chép không rõ lý do – thử lại sau", 6 * 3600, count=False)
            return False
        why, ttl = r
        block_source(j["source"], j["rel"], why, ttl)
        db.x("UPDATE fetch_jobs SET error=? WHERE id=?", (f"Nguồn chặn tải ({why}) – tự tìm nguồn khác. {error or ''}"[:500], j["id"]))
    kind, tid = j["req_key"].split(":", 1)
    # yêu cầu đang "Đã duyệt" (đang tải) -> trở lại chờ để tìm nguồn khác
    db.x("UPDATE requests SET status='pending', resolved_at=NULL, updated_at=? WHERE kind=? AND tmdb_id=? AND status IN ('pending','approved')",
         (db.now(), kind, int(tid)))
    log.info("việc tải #%s: %s/%s %s", j["id"], j["source"], j["rel"], f"bị chặn ({why}) -> tìm nguồn khác" if why else "hết quota -> chờ")
    return True


def _classify_job_error(j, q, error):
    try:
        what, until = classify_unreadable(j["source"], j["rel"], q)
    except Exception as e:  # noqa
        log.warning("kiểm tra lỗi tải #%s: %s", j["id"], e)
        return
    at = time.strftime("%H:%M %d/%m", time.localtime(until))
    if what == "source":
        block_source(j["source"], j["rel"], f"{q} (nguồn hết quota)", max(60, until - time.time()), count=False)
        msg = f"Nguồn {j['source']} hết quota Google ({q}) – tạm dừng cả nguồn tới {at}, sau đó tự tải lại."
    else:
        msg = (f"File không cho tải ({q}): nguồn {j['source']} vẫn tải file khác bình thường -> file bị giới hạn chỉ cho xem "
               f"hoặc hết quota riêng. Chặn file tới {at}, tự lấy nguồn khác.")
        _record_file_block(j["source"], j["rel"])
    db.x("UPDATE fetch_jobs SET error=? WHERE id=?", ((msg + " " + (error or ""))[:500], j["id"]))
    log.info("việc tải #%s: %s", j["id"], msg)


def _record_file_block(source, rel):
    """Ghi nhãn chặn lên ứng viên của các yêu cầu đang chờ (để trang quản trị hiện đúng lý do)."""
    for r in db.q("SELECT id, candidates FROM requests WHERE status='pending' AND candidates LIKE ?", (f"%{rel}%",)):
        cands = json.loads(r["candidates"] or "[]")
        bl = blocked_sources().get(f"{source}/{rel}")
        for c in cands:
            if c["source"] == source and c["rel"] == rel and bl:
                c["blocked"] = bl["why"]
        db.x("UPDATE requests SET candidates=? WHERE id=?", (json.dumps(cands, ensure_ascii=False), r["id"]))


RE_FOLDER_YEAR = re.compile(r"\((\d{4})\)")


def dup_pick(kind, tmdb_id, cands, info):
    """Tồn đọng (người dùng chốt 04/12/2026): có từ 2 nguồn trở lên cùng tên + năm với phim (không cần xét TMDB còn phim
    khác cùng tên/năm, không cần có sẵn tiếng Việt – phụ đề Việt bổ sung sau khi tải) và trong đó có ít nhất 2 bản
    cùng dung lượng (thường là cùng một bản chép ở 2 kho; bản khác dung lượng thường là 4K) -> tự tải 1 trong các bản
    trùng dung lượng. Mọi nguồn đều khác dung lượng hoặc chỉ có 1 nguồn -> vẫn chờ quản trị."""
    years = {y for y in (info.get("year"),) if y}
    for r in db.q("SELECT DISTINCT year FROM requests WHERE kind=? AND tmdb_id=? AND status='pending'", (kind, tmdb_id)):
        if r["year"]:
            years.add(int(r["year"]))

    def same(c):
        if c.get("rejected") or (c.get("score") is None or c["score"] <= -100):
            return False
        if (c.get("kind") or kind) != kind:
            return False
        why = c.get("why") or ""
        if c.get("by_id") or why.startswith("trùng tên + năm"):
            return True
        if why == "trùng tên, lệch năm":  # năm thư mục khác TMDB nhưng đúng năm ghi trên yêu cầu
            m = RE_FOLDER_YEAR.search(c.get("label") or os.path.basename(c["rel"]))
            return bool(m and int(m.group(1)) in years)
        return False

    match = [c for c in cands if same(c)]
    if len(match) < 2:
        return None
    by_size = {}
    for c in match:
        size = (c.get("quality") or {}).get("max_file")
        if size:
            by_size.setdefault(size, []).append(c)
    dups = [g for g in by_size.values() if len(g) >= 2]
    if not dups:
        return None
    # nhiều cặp trùng (hiếm): cặp có điểm chất lượng cao nhất; trong cặp: nguồn không bị chặn, có tiếng Việt trước
    group = max(dups, key=lambda g: max(c.get("score") or -100 for c in g))
    free = [c for c in group if not c.get("blocked")]
    if not free:
        return None
    return min(free, key=lambda c: (not (c.get("vi") or {}).get("ok"), -(c.get("score") or -100)))


def _resolve_group(kind, tmdb_id, backlog):
    """Tìm nguồn cho một phim, lưu ứng viên; khớp chính xác + bật tự tải -> tạo việc tải. Trả True nếu đã tạo việc."""
    key = f"{kind}:{tmdb_id}"
    try:
        cands, info = resolve(kind, tmdb_id)
    except Exception as e:  # noqa
        log.warning("tìm nguồn %s: %s", key, e)
        db.x("UPDATE requests SET resolved_at=? WHERE kind=? AND tmdb_id=? AND status='pending'", (db.now(), kind, tmdb_id))
        return False
    prev = db.q1("SELECT candidates, MAX(hold) AS hold FROM requests WHERE kind=? AND tmdb_id=? AND status='pending'", (kind, tmdb_id))
    db.x("UPDATE requests SET candidates=?, resolved_at=? WHERE kind=? AND tmdb_id=? AND status='pending'",
         (json.dumps(cands, ensure_ascii=False), db.now(), kind, tmdb_id))
    if prev and prev["hold"]:
        # đang "Xử lý sau": chỉ quay lại hàng chờ khi có nguồn MỚI chưa bị xác nhận sai
        old = {(c["source"], c["rel"]) for c in json.loads(prev["candidates"] or "[]")}
        if not any((c["source"], c["rel"]) not in old and not c.get("rejected") for c in cands):
            return False
        set_hold(kind, tmdb_id, False)
    elif cands and all(c.get("rejected") for c in cands):
        set_hold(kind, tmdb_id, True, "Các nguồn tìm được đều không đúng – chờ nguồn mới")
        return False
    ok = [c for c in cands if c["exact"] and not c.get("rejected") and not c.get("blocked")
          and (c.get("score") or -100) > -100 and (c.get("vi") or {}).get("ok")]
    # thuyết minh > phụ đề Việt (đã đọc thật file), rồi theo điểm chất lượng
    best = min(ok, key=lambda c: (not (c["vi"].get("audio") or c["vi"].get("film_vi")), ok.index(c))) if ok else None
    if not best and backlog:
        best = dup_pick(kind, tmdb_id, cands, info)
        if best:
            log.info("tồn đọng %s: %s/%s – nhiều nguồn cùng tên + năm, có bản trùng dung lượng -> tự tải (phụ đề Việt bổ sung sau)",
                     key, best["source"], best["rel"])
    if not best and any(c["exact"] and not c.get("rejected") and not c.get("blocked") for c in cands):
        log.info("không tự tải %s: nguồn khớp không có thuyết minh/phụ đề Việt – chờ quản trị xác nhận", key)
    if best and config.settings.cloud_auto:
        try:
            create_job(kind, tmdb_id, best["source"], best["rel"], auto=True, info=info)
            return True
        except (ValueError, OSError) as e:
            log.info("không tự tải %s: %s", key, e)
    # 5 nguồn cloud không có phim (không có ứng viên khớp nào): thử AIOStreams – chỉ cho yêu cầu của thành viên
    if not backlog and config.settings.cloud_auto and not any(c["exact"] and not c.get("rejected") for c in cands):
        from . import aio_fetch
        if aio_fetch.auto_job(kind, tmdb_id):
            return True
    return False


UPGRADE_RECHECK_SEC = 14 * 86400


# Phim lẻ thiếu tiếng Việt trong thư viện (mỗi phim dò lại sau 14 ngày):
#   "novi"    – không thuyết minh, không phụ đề Việt: ƯU TIÊN; nhận bản có thuyết minh, không có thì bản phụ đề Việt
#   "subonly" – chỉ có phụ đề Việt: chỉ nhận bản có thuyết minh
_UPG_HAVING = {"novi": "SUM(f.vi_audio=1)=0 AND SUM(f.vi_sub=1)=0", "subonly": "SUM(f.vi_audio=1)=0 AND SUM(f.vi_sub=1)>0"}


def upgrade_targets(limit=3, mode="subonly"):
    return db.q(f"""SELECT t.id, t.tmdb_id, t.title_vi, t.original_title, t.countries, MAX(f.duration) AS dur FROM titles t
                    JOIN files f ON f.title_id=t.id AND f.status='active'
                    WHERE t.kind='movie' AND t.status='active' AND t.tmdb_id IS NOT NULL AND t.vi_ok=0
                      AND (t.upg_checked_at IS NULL OR t.upg_checked_at < ?)
                    GROUP BY t.id HAVING SUM(f.vi_checked_at IS NULL)=0 AND {_UPG_HAVING[mode]}
                    ORDER BY t.upg_checked_at IS NOT NULL, t.upg_checked_at, t.added_at DESC LIMIT ?""",
                (time.time() - UPGRADE_RECHECK_SEC, limit))


def upgrade_find(tmdb_id, lib_duration, mode="subonly"):
    """Bản tiếng Việt tốt hơn, chắc chắn đúng phim trên cloud: (ứng viên, ghi chú).
    subonly: chỉ đọc file khi tên gợi ý thuyết minh (hàng nghìn phim); novi: đọc 4 nguồn khớp đầu (ít phim)."""
    info = tmdb_info("movie", tmdb_id)
    if info.get("language") == "vi":
        return None, "phim Việt – không cần thuyết minh/phụ đề"
    cands, _ = resolve("movie", tmdb_id, vi=False)
    notes, found, read = [], [], 0
    for c in cands:
        if (c.get("quota") or quota_paused().get(c["source"])) and c["exact"] and not c.get("rejected"):
            notes.append(f"{c['source']}: hết quota Google")
            continue
        if not c["exact"] or c.get("rejected") or c.get("blocked") or (c.get("score") or -100) <= -100:
            continue
        q = c.get("quality") or {}
        if mode == "subonly" and not q.get("vi_audio"):
            continue  # tên file/thư mục không ghi ViE/TM/Lồng tiếng: bỏ qua (khỏi đọc hàng nghìn file)
        if mode == "novi" and read >= 4:
            break
        read += 1
        v = vi_check("movie", tmdb_id, c["source"], c["rel"])
        if v.get("unreadable"):
            what, _ = classify_unreadable(c["source"], c["rel"], "không đọc được file")
            notes.append(f"{c['source']}: hết quota Google" if what == "source"
                         else f"{c['source']}: không đọc được file (chỉ cho xem/không cho tải?)")
            continue
        if not (v.get("audio") or (mode == "novi" and v.get("sub"))):
            notes.append(f"{c['source']}: " + ("không có thuyết minh thật" if mode == "subonly" else "cũng không có tiếng Việt"))
            continue
        d = v.get("duration")
        if lib_duration and not d:
            notes.append(f"{c['source']}: không đọc được thời lượng")
            continue
        if lib_duration and d and abs(d - lib_duration) > max(180, 0.04 * lib_duration):
            notes.append(f"{c['source']}: thời lượng lệch {round(d / 60)}′ ≠ {round(lib_duration / 60)}′")
            continue
        c["vi"] = v
        found.append(c)
        if v.get("audio"):
            break  # thuyết minh: tốt nhất, khỏi đọc thêm
    if found:
        c = min(found, key=lambda x: (not x["vi"].get("audio"), found.index(x)))
        return c, f"{c['source']}: {viet.label(c['vi']).lower()}, thời lượng khớp"
    none = "chưa có bản thuyết minh trên cloud" if mode == "subonly" else "chưa có bản có thuyết minh/phụ đề Việt trên cloud"
    return None, "; ".join(notes) or none


def upgrade_step(limit=3):
    """Dò tối đa `limit` phim (phim không có tiếng Việt trước, rồi phim chỉ có phụ đề Việt);
    tìm thấy bản chắc chắn -> tạo 1 việc tải thay rồi dừng."""
    targets = [(t, "novi") for t in upgrade_targets(limit, "novi")]
    targets += [(t, "subonly") for t in upgrade_targets(limit - len(targets), "subonly")] if len(targets) < limit else []
    for t, mode in targets:
        key = f"movie:{t['tmdb_id']}"
        if active_job(key):
            continue
        if mode == "novi" and viet.title_is_vi_film(t):
            db.x("UPDATE titles SET upg_checked_at=?, upg_note=? WHERE id=?", (db.now(), "phim Việt", t["id"]))
            continue
        try:
            c, note = upgrade_find(t["tmdb_id"], t["dur"], mode)
        except (tmdb.TmdbError, OSError) as e:
            c, note = None, f"lỗi: {e}"
        if c and config.settings.cloud_auto:
            try:
                jid = create_job("movie", t["tmdb_id"], c["source"], c["rel"], auto=True, replace=True,
                                 upgrade=1 if c["vi"].get("audio") else 2)
                note = f"đã tạo việc #{jid} – " + note
            except (ValueError, OSError) as e:
                c, note = None, f"không tạo được việc: {e}"
        checked = db.now()
        if not c and "hết quota Google" in note and quota_paused():  # dò lại ngay khi nguồn có quota trở lại
            checked = min(v["until"] for v in quota_paused().values()) - UPGRADE_RECHECK_SEC + 60
        db.x("UPDATE titles SET upg_checked_at=?, upg_note=? WHERE id=?", (checked, note[:300], t["id"]))
        if c:
            log.info("nâng cấp tiếng Việt (%s) %s (%s): %s", mode, t["title_vi"], key, note)
            return True
    return False


LOW_WIDTH = 1200  # bản tốt nhất rộng dưới 1200 px = dưới 720p (cùng mốc với libclean.LOW_WIDTH)


def lowres_targets(limit=3):
    return db.q("""SELECT t.id, t.tmdb_id, t.title_vi, MAX(f.duration) AS dur, MAX(f.width) AS width,
                          MAX(f.vi_audio=1 OR f.vi_burn='tm') AS tm, MAX(f.vi_sub=1 OR f.vi_burn='sub') AS sub
                   FROM titles t JOIN files f ON f.title_id=t.id AND f.status='active'
                   WHERE t.kind='movie' AND t.status='active' AND t.tmdb_id IS NOT NULL AND t.keep=0
                     AND (t.res_checked_at IS NULL OR t.res_checked_at < ?)
                   GROUP BY t.id HAVING SUM(f.width IS NULL)=0 AND SUM(f.vi_checked_at IS NULL)=0 AND MAX(f.width) < ?
                   ORDER BY t.res_checked_at IS NOT NULL, t.res_checked_at, t.added_at DESC LIMIT ?""",
                (time.time() - UPGRADE_RECHECK_SEC, LOW_WIDTH, limit))


def lowres_find(t):
    """Bản ≥ 720p chắc chắn đúng phim trên cloud, không kém tiếng Việt hơn bản đang có (đọc thật file, thời lượng khớp)."""
    cands, _ = resolve("movie", t["tmdb_id"], vi=False)
    notes, found, read = [], [], 0
    for c in cands:
        if not c["exact"] or c.get("rejected") or c.get("blocked") or (c.get("score") or -100) <= -100:
            continue
        if c.get("quota") or quota_paused().get(c["source"]):
            notes.append(f"{c['source']}: hết quota Google")
            continue
        if ((c.get("quality") or {}).get("res") or 0) < 720:
            continue  # tên không ghi ≥ 720p: bỏ qua
        if read >= 4:
            break
        read += 1
        v = vi_check("movie", t["tmdb_id"], c["source"], c["rel"])
        if v.get("unreadable"):
            notes.append(f"{c['source']}: không đọc được file")
            continue
        if t["tm"] and not v.get("audio") or t["sub"] and not (v.get("audio") or v.get("sub")):
            notes.append(f"{c['source']}: bản ≥720p nhưng kém tiếng Việt hơn bản đang có")
            continue
        d = v.get("duration")
        if t["dur"] and (not d or abs(d - t["dur"]) > max(180, 0.04 * t["dur"])):
            notes.append(f"{c['source']}: thời lượng không khớp")
            continue
        c["vi"] = v
        found.append(c)
    if found:  # thuyết minh > phụ đề Việt > không, cùng loại theo thứ tự điểm chất lượng
        c = min(found, key=lambda x: (not x["vi"].get("audio"), not x["vi"].get("sub"), found.index(x)))
        return c, f"{c['source']}: {(c.get('quality') or {}).get('res')}p, {viet.label(c['vi']).lower()}, thời lượng khớp"
    return None, "; ".join(notes) or "chưa có bản ≥720p trên cloud"


def lowres_step(limit=3):
    """Phim lẻ dưới 720p: có bản ≥ 720p chắc chắn đúng phim trên cloud -> tạo việc tải thay (auto_import thay bản cũ
    sau khi bản mới đã vào thư viện). Dò lại mỗi 14 ngày. Dừng khi đã tạo 1 việc."""
    for t in lowres_targets(limit):
        key = f"movie:{t['tmdb_id']}"
        if active_job(key):
            continue
        try:
            c, note = lowres_find(t)
        except (tmdb.TmdbError, OSError) as e:
            c, note = None, f"lỗi: {e}"
        if c and config.settings.cloud_auto:
            try:
                jid = create_job("movie", t["tmdb_id"], c["source"], c["rel"], auto=True, replace=True, upgrade=3)
                note = f"đã tạo việc #{jid} – " + note
            except (ValueError, OSError) as e:
                c, note = None, f"không tạo được việc: {e}"
        db.x("UPDATE titles SET res_checked_at=?, res_note=? WHERE id=?", (db.now(), note[:300], t["id"]))
        if c:
            log.info("nâng chất lượng %s (%s, %spx): %s", t["title_vi"], key, t["width"], note)
            return True
    return False


def upgrade_stats():
    out = {}
    for mode in ("novi", "subonly"):
        r = db.q1(f"""SELECT COUNT(*) AS n, SUM(upg_checked_at IS NOT NULL) AS checked FROM (
                       SELECT t.id, t.upg_checked_at FROM titles t JOIN files f ON f.title_id=t.id AND f.status='active'
                       WHERE t.kind='movie' AND t.status='active' AND t.tmdb_id IS NOT NULL AND t.vi_ok=0
                       GROUP BY t.id HAVING SUM(f.vi_checked_at IS NULL)=0 AND {_UPG_HAVING[mode]})""")
        out[mode] = {"n": r["n"] or 0, "checked": r["checked"] or 0}
    j = db.q1("""SELECT SUM(status IN ('queued','copying','importing')) AS active, SUM(status='done') AS done
                 FROM fetch_jobs WHERE upgrade>0""")
    lr = db.q1("""SELECT COUNT(*) AS n, SUM(c IS NOT NULL) AS checked FROM (SELECT MAX(t.res_checked_at) AS c FROM titles t
                  JOIN files f ON f.title_id=t.id AND f.status='active'
                  WHERE t.kind='movie' AND t.status='active' AND t.tmdb_id IS NOT NULL AND t.keep=0
                  GROUP BY t.id HAVING SUM(f.width IS NULL)=0 AND MAX(f.width) < ?)""", (LOW_WIDTH,))
    jr = db.q1("SELECT SUM(status IN ('queued','copying','importing')) AS active, SUM(status='done') AS done FROM fetch_jobs WHERE upgrade=3")
    return {"sub_only": out["subonly"]["n"], "checked": out["subonly"]["checked"], "novi": out["novi"]["n"],
            "novi_checked": out["novi"]["checked"], "active": j["active"] or 0, "done": j["done"] or 0,
            "lowres": lr["n"] or 0, "lowres_checked": lr["checked"] or 0, "lowres_active": jr["active"] or 0,
            "lowres_done": jr["done"] or 0}


def backlog_room():
    """Còn được tạo việc tải tồn đọng không: không có việc/yêu cầu thành viên đang chờ, còn chỗ, còn hạn mức GB/ngày."""
    if db.q1("SELECT 1 FROM fetch_jobs WHERE backlog=0 AND status IN ('preparing','queued','copying','importing')"):
        return False
    if db.q1("""SELECT 1 FROM requests WHERE backlog=0 AND status='pending' AND tmdb_id IS NOT NULL AND resolved_at IS NULL"""):
        return False  # yêu cầu thành viên chưa tìm nguồn xong
    active = db.q1("SELECT COUNT(*) FROM fetch_jobs WHERE backlog=1 AND status IN ('queued','copying','importing')")[0]
    if active >= config.settings.backlog_active:
        return False
    return backlog_quota()["left"] > 0


def backlog_quota():
    """Hạn mức GB/ngày cho tồn đọng (cửa sổ trượt 24 giờ): {used, cap, left, resume_at}.
    Hết hạn mức -> tự chạy lại lúc resume_at (khi việc cũ nhất trôi ra khỏi cửa sổ 24 giờ)."""
    cap = config.settings.backlog_gb_day * 1e9
    if cap <= 0:  # HGVM_BACKLOG_GB_DAY=0: không giới hạn
        return {"used": 0, "cap": 0, "left": float("inf"), "resume_at": None}
    # việc lỗi chỉ tính phần đã chép thật (nguồn bị khoá thường không chép được byte nào)
    rows = db.q("""SELECT created_at, CASE WHEN status='error' THEN bytes_done ELSE bytes_total END AS b FROM fetch_jobs
                   WHERE backlog=1 AND status<>'cancelled' AND created_at>? ORDER BY created_at""", (db.now() - 86400,))
    used = sum(r["b"] or 0 for r in rows)
    resume, rest = None, used
    if used >= cap:
        for r in rows:
            rest -= r["b"] or 0
            if rest < cap:
                resume = r["created_at"] + 86400
                break
    return {"used": used, "cap": cap, "left": max(0, cap - used), "resume_at": resume}


def resolve_pending(limit=5):
    """Yêu cầu chờ chưa có việc tải: tìm nguồn; chính xác -> tự tải bản tốt nhất; không -> treo chờ quản trị chọn.
    Yêu cầu thành viên luôn trước; yêu cầu tồn đọng chỉ xử lý khi không còn việc của thành viên (backlog_room)."""
    if not tmdb.enabled() or not _resolve_lock.acquire(blocking=False):
        return
    try:
        idx = db.get_setting("cloud_sources") or {}
        if not idx.get("updated"):
            return
        # thành viên yêu cầu phim đang tải dạng tồn đọng -> nâng ưu tiên
        for j in db.q("""SELECT j.id FROM fetch_jobs j WHERE j.backlog=1 AND j.status IN ('queued','copying','importing')
                         AND EXISTS (SELECT 1 FROM requests r WHERE r.kind || ':' || r.tmdb_id = j.req_key AND r.backlog=0
                                     AND r.status IN ('pending','approved'))"""):
            db.x("UPDATE fetch_jobs SET backlog=0 WHERE id=?", (j["id"],))
            export_queue()
        groups = db.q("""SELECT kind, tmdb_id, MIN(resolved_at) AS ra, MAX(candidates IS NOT NULL AND candidates<>'[]') AS has,
                                MAX(hold) AS hold
                         FROM requests WHERE status='pending' AND tmdb_id IS NOT NULL GROUP BY kind, tmdb_id
                         HAVING MIN(backlog)=0 ORDER BY MIN(created_at)""")
        n = 0
        for g in groups:
            if n >= limit:
                break
            ra = g["ra"] or 0
            stale = (ra < idx["updated"] or ra < quota_last_resume()
                     or (not g["has"] and not g["hold"] and time.time() - ra > RESOLVE_RETRY_SEC))
            if g["ra"] and not stale:
                continue
            if active_job(f"{g['kind']}:{g['tmdb_id']}"):
                continue
            n += 1
            _resolve_group(g["kind"], g["tmdb_id"], False)
        # tồn đọng và hoàn thiện tiếng Việt dùng chung suất tải tồn đọng: xen kẽ 2 phim tồn đọng : 1 phim nâng cấp
        # (bên nào không tìm được bản chắc chắn thì nhường lượt cho bên kia)
        recent = [r["upgrade"] for r in db.q("SELECT upgrade FROM fetch_jobs WHERE backlog=1 ORDER BY id DESC LIMIT 2")]
        steps = (upgrade_step, backlog_step) if len(recent) == 2 and not any(recent) else (backlog_step, upgrade_step)
        for step in steps + (lowres_step,):  # phim lẻ dưới 720p: tải bản tốt hơn thay (chốt 27/11/2026)
            if backlog_room() and step():
                break
    finally:
        _resolve_lock.release()


BACKLOG_RETRY_SEC = 7 * 86400


def backlog_step(limit=3):
    """Tồn đọng: phim chưa tìm nguồn trước (theo thứ tự thêm vào), rồi phim đã tìm mà chưa tải được –
    có ứng viên khớp: dò lại khi chỉ mục cloud mới hơn; không có: dò lại sau 7 ngày.
    Mỗi lượt tìm tối đa `limit` phim, dừng khi đã tạo 1 việc."""
    idx = db.get_setting("cloud_sources") or {}
    for _ in range(limit):
        if not backlog_room():
            return False
        g = db.q1("""SELECT kind, tmdb_id FROM requests r WHERE status='pending' AND tmdb_id IS NOT NULL AND backlog=1 AND hold=0
                     AND (resolved_at IS NULL OR resolved_at < ?
                          OR (candidates IS NOT NULL AND candidates<>'[]' AND resolved_at < ?))
                     AND NOT EXISTS (SELECT 1 FROM requests m WHERE m.kind=r.kind AND m.tmdb_id=r.tmdb_id AND m.backlog=0)
                     ORDER BY resolved_at IS NOT NULL, resolved_at, id LIMIT 1""",
                  (time.time() - BACKLOG_RETRY_SEC, max(idx.get("updated") or 0, quota_last_resume())))
        if not g:
            return False
        if active_job(f"{g['kind']}:{g['tmdb_id']}"):
            db.x("UPDATE requests SET resolved_at=? WHERE kind=? AND tmdb_id=? AND backlog=1", (db.now(), g["kind"], g["tmdb_id"]))
            continue
        if _resolve_group(g["kind"], g["tmdb_id"], True):
            return True
    return False


def add_backlog(items, user_id, note="Tồn đọng"):
    """Thêm yêu cầu tồn đọng: [{kind, tmdb_id, title, year, poster_url}]. Bỏ qua phim đã có yêu cầu/đã có trong thư viện."""
    n = 0
    now = db.now()
    with db.tx():
        for it in items:
            if db.q1("SELECT 1 FROM requests WHERE kind=? AND tmdb_id=? AND status IN ('pending','approved','available')",
                     (it["kind"], it["tmdb_id"])) or db.q1(
                    "SELECT 1 FROM titles WHERE kind=? AND tmdb_id=? AND status IN ('active','review')", (it["kind"], it["tmdb_id"])):
                continue
            db.x("""INSERT INTO requests(user_id,kind,tmdb_id,title,year,poster_url,note,backlog,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,1,?,?)""", (user_id, it["kind"], it["tmdb_id"], it["title"][:200], it.get("year"),
                                                   it.get("poster_url"), note, now, now))
            n += 1
    return n


# ---------- giao tiếp với dịch vụ trên host ----------
def fetch_dir():
    d = os.path.join(config.settings.data_dir, "import", "fetch")
    os.makedirs(d, exist_ok=True)
    return d


def export_queue():
    """Ghi hàng đợi cho tools/import_runner.py (chỉ dữ liệu – runner tự kiểm tra lại mọi thứ trước khi chép)."""
    jobs = []
    for j in db.q("SELECT * FROM fetch_jobs WHERE status IN ('queued','copying','importing') ORDER BY backlog, id"):
        jobs.append({"id": j["id"], "kind": j["kind"], "backlog": bool(j["backlog"]), "source": j["source"], "rel": j["rel"], "category": j["category"],
                     "dest_name": j["dest_name"], "files": json.loads(j["files"])})
    path = os.path.join(fetch_dir(), "queue.json")
    tmp = f"{path}.{threading.get_ident()}.tmp"   # tệp tạm riêng mỗi luồng (gói ổn định 2)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated": db.now(), "jobs": jobs}, f, ensure_ascii=False)
    os.replace(tmp, path)


def sync_state():
    """Đọc trạng thái runner -> cập nhật fetch_jobs. Trả True nếu có việc vừa xong (để quét thư viện)."""
    try:
        with open(os.path.join(fetch_dir(), "state.json"), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return False
    finished = False
    for jid, js in (st.get("jobs") or {}).items():
        j = db.q1("SELECT * FROM fetch_jobs WHERE id=?", (int(jid),))
        if not j or j["status"] in ("done", "cancelled") or (j["status"] == "error" and js.get("status") == "error"):
            continue  # việc lỗi đã ghi nhận: giữ lời giải thích (chặn file/hết quota), không ghi đè bằng lỗi thô của runner
        status = js.get("status") or j["status"]
        if status not in ("queued", "copying", "importing", "done", "error"):
            continue
        db.x("""UPDATE fetch_jobs SET status=?, files_done=?, bytes_done=?, error=?, updated_at=?,
                finished_at=CASE WHEN ? IN ('done','error') THEN COALESCE(finished_at, ?) ELSE finished_at END WHERE id=?""",
             (status, len(js.get("done") or []), js.get("bytes_done") or 0, js.get("error"), db.now(), status, db.now(), j["id"]))
        if status == "done" and j["status"] != status:
            quota_reset(j["source"])
        if status in ("done", "error") and j["status"] != status:
            finished = True  # cả khi lỗi: phim có thể đã vào thư viện -> fulfill kiểm tra lại
        if status == "error" and j["status"] != "error":
            _on_job_error(j, js.get("error"))
            if j["upgrade"]:  # nâng cấp lỗi -> dò lại lượt sau (nguồn lỗi đã bị chặn)
                kind, tid = j["req_key"].split(":", 1)
                db.x("UPDATE titles SET upg_checked_at=NULL WHERE kind=? AND tmdb_id=?", (kind, int(tid)))
            export_queue()
    return finished


def runner_state():
    try:
        with open(os.path.join(fetch_dir(), "state.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def maybe_refresh():
    """Gọi mỗi phút từ scheduler."""
    st = db.get_setting("cloud_sources") or {}
    due = time.time() - (st.get("updated") or 0) > INDEX_REFRESH_SEC and time.time() - (st.get("tried") or 0) > 900
    if due and not _index_lock.locked():
        threading.Thread(target=index_refresh, daemon=True, name="cloud-index").start()
    elif not _resolve_lock.locked() and mounted():  # chưa mount nguồn nào: yêu cầu chờ, không ghi "không đọc được"
        threading.Thread(target=resolve_pending, daemon=True, name="cloud-resolve").start()
