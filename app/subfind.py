"""Phụ đề Việt do người dịch, tải từ SubDL / OpenSubtitles (giai đoạn 3 phụ đề Việt, người dùng chọn 30/11/2026).

- Khoá nhập ở Quản trị → Cài đặt (settings 'subfind'); trang chỉ hiện dạng che.
- Gửi ra ngoài: mã TMDB/IMDb, mùa/tập, "moviehash" OpenSubtitles (dấu vân tay 128 KB đầu+cuối file + kích thước), khoá API.
  Không gửi đường dẫn/tên file/thông tin người dùng.
- Việc: file chưa có tiếng Việt (vi_probe='none', giai đoạn 1 đã xác nhận) hoặc đang chỉ có bản dịch máy (giai đoạn 2).
  Phim lẻ trước (mới tải về trước nhất), file không có phụ đề Anh trước (không dịch máy được), rồi phim bộ.
- Mỗi bản tải về phải: là tiếng Việt, khớp thời gian với file (app/subsync.py; tham chiếu = phụ đề Anh của file, không có thì
  đoạn có tiếng nói do tools/videtect dò). Khớp -> <data>/subs/comm/<file>.vi.vtt, web/app hiện "Tiếng Việt · cộng đồng"
  (ẩn bản dịch máy). Không ghi NAS.
- Hết lượt tải ngày (SubDL 429 daily_limit, OpenSubtitles 406) -> nghỉ nguồn đó tới giờ reset; không tìm thấy -> thử lại sau 14 ngày.
"""
import hashlib
import io
import json
import logging
import os
import re
import struct
import tempfile
import threading
import time
import zipfile

import requests
from starlette.routing import Route

from . import config, db, subsync
from .stream import subs as subs_mod
from .web import ApiError, body, ip_of, ok, route

log = logging.getLogger("hgvm.subfind")

SUBDL_API = os.environ.get("HGVM_SUBDL_URL", "https://api.subdl.com/api/v1/")
SUBDL_DL = os.environ.get("HGVM_SUBDL_DL", "https://dl.subdl.com")
OS_API = os.environ.get("HGVM_OS_URL", "https://api.opensubtitles.com/api/v1/")
UA = "HGVM v1.0"
GAP = 1.5                 # giây giữa 2 lần gọi cùng một nguồn
MAX_TRY = 5               # số bản phụ đề tối đa thử cho một file (lượt tải có hạn)
RETRY_NOTFOUND = 14 * 86400
SEARCH_TTL = 7 * 86400
SUB_EXT = (".srt", ".vtt", ".ass", ".ssa")
RE_VI = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sub_finds (
    file_id TEXT PRIMARY KEY, title_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',   -- queued | wait_ref (chờ dò tiếng nói) | done | notfound | error
    provider TEXT, release TEXT, score REAL, detail TEXT, tries INTEGER NOT NULL DEFAULT 0,
    prio INTEGER NOT NULL DEFAULT 0, next_at INTEGER, error TEXT,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, finished_at INTEGER
)
"""

status = {"pause": {}, "running": None, "message": None}   # pause: nguồn -> lúc dùng lại
_lock = threading.RLock()
_last_call = {}
_os_token = {"token": None, "base": None, "at": 0}


def ensure_schema():
    db.x(SCHEMA)
    db.x("CREATE INDEX IF NOT EXISTS sub_finds_state ON sub_finds(state, next_at)")


def cfg():
    c = db.get_setting("subfind") or {}
    return {"enabled": c.get("enabled", True), "subdl_key": c.get("subdl_key") or "", "os_key": c.get("os_key") or "",
            "os_user": c.get("os_user") or "", "os_pass": c.get("os_pass") or ""}


def _mask(k):
    return (k[:3] + "…" + k[-3:]) if len(k) > 8 else ("…" if k else "")


def comm_path(fid):
    return os.path.join(config.settings.data_dir, "subs", "comm", f"{fid}.vi.vtt")


def _dir(*p):
    d = os.path.join(config.settings.data_dir, "subs", "find", *p)
    os.makedirs(d, exist_ok=True)
    return d


class Quota(Exception):
    def __init__(self, provider, until, msg):
        super().__init__(msg)
        self.provider, self.until = provider, until


def _wait(provider):
    with _lock:
        gap = GAP - (time.time() - _last_call.get(provider, 0))
        _last_call[provider] = time.time() + max(0, gap)
    if gap > 0:
        time.sleep(gap)


def _next_utc_midnight():
    return (int(time.time()) // 86400 + 1) * 86400 + 60


# ---------- dấu vân tay OpenSubtitles ----------
def moviehash(path):
    size = os.path.getsize(path)
    if size < 131072:
        return None
    h = size
    with open(path, "rb") as fh:
        for pos in (0, size - 65536):
            fh.seek(pos)
            buf = fh.read(65536)
            for (v,) in struct.iter_unpack("<Q", buf):
                h = (h + v) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


# ---------- SubDL ----------
def _subdl_get(params):
    c = cfg()
    _wait("subdl")
    r = requests.get(SUBDL_API + "subtitles", params=dict(params, api_key=c["subdl_key"]), timeout=30,
                     headers={"User-Agent": UA})
    js = {}
    try:
        js = r.json()
    except ValueError:
        pass
    if r.status_code == 429:
        err = str(js.get("error") or "")
        raise Quota("subdl", _next_utc_midnight() if "limit" in err and "rate" not in err else time.time() + 120,
                    f"SubDL giới hạn: {err or 429}")
    if r.status_code in (401, 403) and "find" not in str(js.get("error") or "").lower():
        raise Quota("subdl", time.time() + 6 * 3600, f"SubDL từ chối khoá ({js.get('error') or js.get('message') or r.status_code})")
    if r.status_code >= 500:
        raise Quota("subdl", time.time() + 600, f"SubDL lỗi máy chủ {r.status_code}")
    if not js.get("status"):
        return []
    return js.get("subtitles") or []


def _uid(url):
    return (url or "").split("?")[0]   # SubDL gắn api_key vào link tải -> không lưu khoá vào DB


def subdl_search(t, season, episode):
    """-> [ứng viên]; mỗi ứng viên {prov, id, url, release, hi, pack, ep_hint}."""
    base = {"languages": "VI", "subs_per_page": 30, "releases": 1, "unpack": 1}
    if t["tmdb_id"]:
        base["tmdb_id"] = t["tmdb_id"]
    elif t["imdb_id"]:
        base["imdb_id"] = t["imdb_id"]
    else:
        return []
    if t["kind"] == "movie":
        items = _cached_search("subdl", t, 0, lambda: _subdl_get(dict(base, type="movie")))
    else:
        items = _cached_search("subdl", t, season, lambda: _subdl_get(dict(base, type="tv", season_number=season)))
    out = []
    for it in items:
        if (it.get("language") or "").upper() not in ("VI", "VIETNAMESE"):
            continue
        rel = it.get("release_name") or it.get("name") or ""
        if t["kind"] == "movie":
            out.append({"prov": "subdl", "id": _uid(it.get("url")), "url": it.get("url"), "release": rel, "hi": bool(it.get("hi"))})
            continue
        if it.get("season") not in (None, season):
            continue
        ef, ee = it.get("episode_from"), it.get("episode_end")
        ep = it.get("episode")
        single = ep == episode and (ef in (None, ep)) and (ee in (None, 0, ep))
        ranged = ef is not None and ee and ef <= episode <= ee
        if not (single or ranged or it.get("full_season")):
            continue
        member = next((u for u in it.get("unpack_files") or [] if u.get("episode") == episode and u.get("url")), None)
        if member:
            out.append({"prov": "subdl", "id": _uid(member["url"]), "url": member["url"], "release": member.get("name") or rel,
                        "hi": bool(member.get("hi"))})
        else:
            out.append({"prov": "subdl", "id": _uid(it.get("url")), "url": it.get("url"), "release": rel, "hi": bool(it.get("hi")),
                        "pack": not single})
    return out


def subdl_download(cand):
    _wait("subdl")
    r = requests.get(SUBDL_DL + cand["url"] if cand["url"].startswith("/") else cand["url"], timeout=60,
                     headers={"User-Agent": UA})
    if r.status_code == 429:
        raise Quota("subdl", _next_utc_midnight(), "SubDL hết lượt tải hôm nay")
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"SubDL tải lỗi {r.status_code}")
    return r.content


# ---------- OpenSubtitles ----------
def _os_headers(auth=False):
    c = cfg()
    h = {"Api-Key": c["os_key"], "User-Agent": UA, "Accept": "application/json"}
    if auth and c["os_user"] and c["os_pass"]:
        if not _os_token["token"] or time.time() - _os_token["at"] > 12 * 3600:
            _wait("os")
            r = requests.post(OS_API + "login", json={"username": c["os_user"], "password": c["os_pass"]},
                              headers=dict(h, **{"Content-Type": "application/json"}), timeout=30)
            if r.status_code != 200:
                raise Quota("os", time.time() + 6 * 3600, f"OpenSubtitles đăng nhập lỗi {r.status_code}")
            js = r.json()
            _os_token.update(token=js.get("token"), base=js.get("base_url"), at=time.time())
        h["Authorization"] = "Bearer " + (_os_token["token"] or "")
    return h


def _os_check(r):
    if r.status_code == 406:
        try:
            js = r.json()
        except ValueError:
            js = {}
        until = _next_utc_midnight()
        try:
            import datetime
            until = int(datetime.datetime.fromisoformat(js["reset_time_utc"].replace("Z", "+00:00")).timestamp()) + 60
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        raise Quota("os", until, f"OpenSubtitles hết lượt tải ({js.get('remaining', 0)} còn lại)")
    if r.status_code == 429:
        raise Quota("os", time.time() + 60, "OpenSubtitles gọi quá nhanh")
    if r.status_code in (401, 403):
        raise Quota("os", time.time() + 6 * 3600, f"OpenSubtitles từ chối khoá ({r.status_code})")
    if r.status_code >= 500:
        raise Quota("os", time.time() + 600, f"OpenSubtitles lỗi máy chủ {r.status_code}")


def os_search(t, season, episode, mhash):
    # tham số theo thứ tự chữ cái, chữ thường (không thì máy chủ chuyển hướng 301)
    p = [("ai_translated", "exclude"), ("languages", "vi")]
    if t["kind"] == "movie":
        if mhash:
            p.append(("moviehash", mhash))
        if t["tmdb_id"]:
            p.append(("tmdb_id", t["tmdb_id"]))
        elif t["imdb_id"]:
            p.append(("imdb_id", int(re.sub(r"\D", "", t["imdb_id"]) or 0)))
        else:
            return []
    else:
        p.append(("episode_number", episode))
        if t["tmdb_id"]:
            p.append(("parent_tmdb_id", t["tmdb_id"]))
        elif t["imdb_id"]:
            p.append(("parent_imdb_id", int(re.sub(r"\D", "", t["imdb_id"]) or 0)))
        else:
            return []
        p.append(("season_number", season))
    p.sort()

    def call():
        _wait("os")
        r = requests.get(OS_API + "subtitles", params=p, headers=_os_headers(), timeout=30)
        _os_check(r)
        if r.status_code != 200:
            return []
        return r.json().get("data") or []
    key_season = season * 1000 + episode if t["kind"] != "movie" else 0
    items = _cached_search("os", t, key_season, call, extra=mhash or "")
    out = []
    for it in items:
        a = it.get("attributes") or {}
        if (a.get("language") or "") != "vi" or a.get("machine_translated") or a.get("ai_translated") or not a.get("files"):
            continue
        out.append({"prov": "os", "id": str(a["files"][0]["file_id"]), "file_id": a["files"][0]["file_id"],
                    "release": a.get("release") or a["files"][0].get("file_name") or "", "hi": bool(a.get("hearing_impaired")),
                    "hash": bool(a.get("moviehash_match")), "dl": a.get("download_count") or 0})
    return out


def os_download(cand):
    _wait("os")
    r = requests.post(OS_API + "download", json={"file_id": cand["file_id"], "sub_format": "srt"},
                      headers=dict(_os_headers(auth=True), **{"Content-Type": "application/json"}), timeout=30)
    _os_check(r)
    if r.status_code != 200:
        raise RuntimeError(f"OpenSubtitles tải lỗi {r.status_code}")
    link = r.json().get("link")
    if not link:
        raise RuntimeError("OpenSubtitles không trả link tải")
    r2 = requests.get(link, timeout=60, headers={"User-Agent": UA})
    if r2.status_code != 200 or not r2.content:
        raise RuntimeError(f"OpenSubtitles tải file lỗi {r2.status_code}")
    return r2.content


# ---------- bộ đệm ----------
def _cached_search(prov, t, season, fn, extra=""):
    p = os.path.join(_dir("search"), f"{prov}_{t['id']}_{season}_{extra}.json")
    try:
        if time.time() - os.path.getmtime(p) < SEARCH_TTL:
            return json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        pass
    items = fn()
    with open(p + ".tmp", "w", encoding="utf-8") as fo:
        json.dump(items, fo)
    os.replace(p + ".tmp", p)
    return items


def _download(cand):
    """Tải (có bộ đệm – gói cả mùa dùng chung cho mọi tập, không tốn thêm lượt)."""
    p = os.path.join(_dir("dl"), hashlib.sha1(f"{cand['prov']}|{cand['id']}".encode()).hexdigest() + ".bin")
    if os.path.exists(p):
        return open(p, "rb").read()
    data = subdl_download(cand) if cand["prov"] == "subdl" else os_download(cand)
    with open(p + ".tmp", "wb") as fo:
        fo.write(data)
    os.replace(p + ".tmp", p)
    return data


RE_EP = re.compile(r"(?:s(\d{1,2})[ ._-]*e(\d{1,3})|(\d{1,2})x(\d{2,3})|\b(?:e|ep|tap|tập)[ ._-]*(\d{1,3})\b)", re.I)


def _ep_of(name):
    m = RE_EP.search(name)
    if not m:
        return None
    if m.group(2):
        return int(m.group(2))
    if m.group(4):
        return int(m.group(4))
    return int(m.group(5))


def members(data, episode=None):
    """Nội dung tải về (zip hoặc 1 file) -> [(tên, bytes)] phụ đề dạng chữ; phim bộ: chỉ file đúng tập (gói nhiều tập)."""
    if data[:2] != b"PK":
        return [("sub.srt", data)]
    out = []
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return []
    for n in z.namelist():
        if n.lower().endswith(SUB_EXT) and not n.startswith("__MACOSX"):
            out.append((n, z.read(n)))
    if episode is not None and len(out) > 1:
        hit = [(n, b) for n, b in out if _ep_of(os.path.basename(n)) == episode]
        out = hit
    return out


def to_cues(name, raw):
    """bytes phụ đề -> [(bắt đầu, kết thúc, chữ)] (qua bộ chuyển + lọc quảng cáo của app/stream/subs.py)."""
    fmt = os.path.splitext(name)[1].lower().lstrip(".") or "srt"
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in." + fmt)
        with open(src, "wb") as fo:
            fo.write(raw)
        out = os.path.join(td, "out.vtt")
        subs_mod._convert_file(src, fmt, out)
        return subsync.parse(open(out, encoding="utf-8").read())


def is_vietnamese(cues):
    txt = [c[2] for c in cues if c[2].strip()]
    if len(txt) < 30:
        return False
    return sum(1 for x in txt if RE_VI.search(x)) / len(txt) >= 0.4


# ---------- tham chiếu thời gian ----------
def _vad_dir():
    d = os.path.join(config.settings.data_dir, "vi-detect", "vad")
    return d


def _want_vad(f):
    p = os.path.join(config.settings.data_dir, "vi-detect", "vad-want.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with _lock:
        try:
            want = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            want = []
        if not any(w["id"] == f["id"] for w in want):
            want.append({"id": f["id"], "root_key": f["root_key"], "rel_path": f["rel_path"], "size": f["size"], "mtime": f["mtime"]})
        # bỏ việc đã xong
        want = [w for w in want if not _vad_ready(w)]
        with open(p + ".tmp", "w", encoding="utf-8") as fo:
            json.dump(want, fo, ensure_ascii=False)
        os.replace(p + ".tmp", p)


def _vad_ready(f):
    try:
        v = json.load(open(os.path.join(_vad_dir(), f"{f['id']}.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (v.get("size"), v.get("mtime")) != (f["size"], f["mtime"]):
        return None
    return v


def reference(f):
    """-> ('en'|'vad', [(a, b)]) | ('wait', None) | ('none', lý do)."""
    subs = json.loads(f["subs"] or "[]")
    from . import subtr
    idx = subtr.en_source(subs)
    if idx is not None:
        for _ in range(600):
            st, val = subs_mod.get_vtt(f, subs, idx)
            if st == "ready":
                cues = subsync.parse(open(val, encoding="utf-8", errors="replace").read())
                if len(cues) >= 30:
                    return "en", [(a, b) for a, b, _ in cues]
                break
            if st == "error":
                break
            time.sleep(3)
    v = _vad_ready(f)
    if v is None:
        _want_vad(f)
        return "wait", None
    if v.get("error") or len(v.get("speech") or []) < 30:
        return "none", f"không dò được tiếng nói ({v.get('error') or 'quá ít'})"
    return "vad", v["speech"]


# ---------- việc ----------
def enqueue():
    rows = db.q("""SELECT f.id, f.title_id FROM files f JOIN titles t ON t.id=f.title_id
                   WHERE f.status='active' AND t.status IN ('active','review')
                     AND (t.tmdb_id IS NOT NULL OR t.imdb_id IS NOT NULL) AND t.ext_id NOT LIKE 'yt-%'
                     AND NOT (COALESCE(f.vi_audio,0)=1 OR COALESCE(f.vi_sub,0)=1)
                     AND (f.vi_probe='none' OR EXISTS (SELECT 1 FROM sub_jobs j WHERE j.file_id=f.id AND j.state='done'))
                     AND NOT EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=f.id)""")
    now = db.now()
    for r in rows:
        db.x("INSERT OR IGNORE INTO sub_finds(file_id, title_id, created_at, updated_at) VALUES(?,?,?,?)",
             (r["id"], r["title_id"], now, now))
    if rows:
        log.info("phụ đề cộng đồng: thêm %d việc", len(rows))
    return len(rows)


def _next_item():
    now = db.now()
    return db.q1("""SELECT s.*, t.kind, f.added_at,
                           (f.subs LIKE '%"en"%' OR f.subs LIKE '%"eng"%') AS has_en
                    FROM sub_finds s JOIN files f ON f.id=s.file_id JOIN titles t ON t.id=s.title_id
                    WHERE f.status='active' AND (s.state='queued' OR (s.state IN ('notfound','error','wait_ref') AND s.next_at <= ?))
                    ORDER BY s.prio DESC, t.kind<>'movie', has_en, CASE WHEN t.kind='movie' THEN -f.added_at END,
                             s.title_id, f.rel_path LIMIT 1""", (now,))


def _providers():
    c = cfg()
    now = time.time()
    out = []
    if c["subdl_key"] and status["pause"].get("subdl", 0) <= now:
        out.append("subdl")
    if c["os_key"] and status["pause"].get("os", 0) <= now:
        out.append("os")
    return out


def _rank(cands, f):
    want_q = (f["quality"] or "").lower()
    want_s = re.sub(r"[^a-z]", "", (f["source"] or "").lower())

    def key(c):
        rel = re.sub(r"[^a-z0-9]", "", (c.get("release") or "").lower())
        return (not c.get("hash"), not (want_q and want_q in rel), not (want_s and want_s[:4] in rel),
                c.get("pack", False), c.get("hi", False), -(c.get("dl") or 0))
    return sorted(cands, key=key)


def process(item):
    """Một file: tìm -> tải -> kiểm tiếng Việt -> căn thời gian. Trả trạng thái mới."""
    f = db.q1("SELECT * FROM files WHERE id=?", (item["file_id"],))
    t = db.q1("SELECT * FROM titles WHERE id=?", (item["title_id"],))
    if not f or f["status"] != "active" or not t:
        return "error", {"error": "File không còn trong thư viện"}
    f, t = dict(f), dict(t)
    season = episode = None
    if f["episode_id"]:
        e = db.q1("SELECT season, episode FROM episodes WHERE id=?", (f["episode_id"],))
        season, episode = e["season"], e["episode"]
        if t["kind"] == "movie":
            season = episode = None
    if t["kind"] != "movie" and episode is None:
        return "error", {"error": "Không rõ mùa/tập"}
    detail = json.loads(item["detail"] or "{}")
    rejected = set(detail.get("rejected") or [])
    provs = _providers()
    if not provs:
        return None, None
    cands = []
    for prov in provs:
        try:
            if prov == "subdl":
                cands += subdl_search(t, season, episode)
            else:
                mh = None
                if t["kind"] == "movie":
                    try:
                        mh = moviehash(os.path.join(config.settings.roots[f["root_key"]], f["rel_path"]))
                    except (OSError, KeyError):
                        mh = None
                cands += os_search(t, season, episode, mh)
        except Quota as q:
            status["pause"][q.provider] = q.until
            log.warning("%s", q)
        except requests.RequestException as e:
            log.warning("tìm phụ đề %s lỗi mạng: %s", prov, e)
    cands = [c for c in _rank(cands, f) if f"{c['prov']}:{c['id']}" not in rejected]
    if not cands:
        if not _providers() and provs:
            return None, None   # nguồn vừa hết lượt giữa chừng -> làm lại sau
        return "notfound", {"next_at": db.now() + RETRY_NOTFOUND, "error": "Chưa có phụ đề Việt trên SubDL/OpenSubtitles"}
    kind, ref = reference(f)
    if kind == "wait":
        return "wait_ref", {"next_at": db.now() + 300, "error": f"Tìm thấy {len(cands)} bản, chờ dò tiếng nói để căn thời gian"}
    if kind == "none":
        return "error", {"next_at": db.now() + RETRY_NOTFOUND, "error": ref}
    tried, notes = 0, []
    for c in cands:
        if tried >= MAX_TRY:
            break
        try:
            data = _download(c)
        except Quota as q:
            status["pause"][q.provider] = q.until
            log.warning("%s", q)
            if not _providers():
                return None, None
            continue
        except (requests.RequestException, RuntimeError) as e:
            notes.append(f"{c['prov']}: {str(e)[:80]}")
            continue
        tried += 1
        for name, raw in members(data, episode)[:6]:
            try:
                cues = to_cues(name, raw)
            except Exception as e:  # noqa
                notes.append(f"{c['release'][:40]}: không đọc được ({str(e)[:60]})")
                continue
            if not is_vietnamese(cues):
                notes.append(f"{c['release'][:40]}: không phải tiếng Việt")
                continue
            r = subsync.fit([(a, b) for a, b, _ in cues], ref)
            if not r["ok"]:
                notes.append(f"{c['release'][:40]}: {r['why']}")
                continue
            out = subsync.apply(cues, r["parts"])
            p = comm_path(f["id"])
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p + ".tmp", "w", encoding="utf-8") as fo:
                fo.write(subsync.to_vtt(out))
            os.replace(p + ".tmp", p)
            return "done", {"provider": c["prov"], "release": c["release"][:200], "score": r["score"],
                            "detail": dict(detail, id=f"{c['prov']}:{c['id']}", ref=kind, parts=r["parts"], base=r["base"],
                                           cues=len(out), notes=notes[-5:])}
    return "notfound", {"next_at": db.now() + RETRY_NOTFOUND,
                        "error": f"{len(cands)} bản tìm được đều không dùng được: " + "; ".join(notes[-3:])}


def run_one():
    """Làm một việc. Trả True nếu có làm."""
    item = _next_item()
    if not item:
        return False
    status["running"] = item["file_id"]
    try:
        st, upd = process(dict(item))
    except Exception as e:  # noqa
        log.exception("phụ đề cộng đồng %s", item["file_id"])
        st, upd = "error", {"next_at": db.now() + 86400, "error": str(e)[:300]}
    finally:
        status["running"] = None
    if st is None:   # mọi nguồn hết lượt/chưa có khoá: để nguyên
        return False
    now = db.now()
    upd = upd or {}
    det = upd.get("detail")
    if det is None and item["detail"]:
        det = json.loads(item["detail"])
    db.x("""UPDATE sub_finds SET state=?, provider=COALESCE(?, provider), release=COALESCE(?, release), score=COALESCE(?, score),
                                 detail=?, tries=tries+1, prio=0, next_at=?, error=?, updated_at=?, finished_at=?
            WHERE file_id=?""",
         (st, upd.get("provider"), upd.get("release"), upd.get("score"), json.dumps(det, ensure_ascii=False) if det else None,
          upd.get("next_at"), upd.get("error"), now, now if st == "done" else None, item["file_id"]))
    if st == "done":
        log.info("phụ đề cộng đồng: %s ← %s (%s, điểm %s)", item["file_id"], upd.get("release"), upd.get("provider"), upd.get("score"))
    return True


_stop = threading.Event()
_thread = None


def _worker():
    last_enq = 0
    while not _stop.is_set():
        try:
            c = cfg()
            if not c["enabled"] or not (c["subdl_key"] or c["os_key"]):
                _stop.wait(60)
                continue
            if time.time() - last_enq > 600:
                enqueue()
                last_enq = time.time()
            if not _providers():
                _stop.wait(60)
                continue
            if not run_one():
                _stop.wait(30)
            else:
                _stop.wait(2)
        except Exception:  # noqa
            log.exception("worker phụ đề cộng đồng")
            _stop.wait(60)


def start():
    global _thread
    ensure_schema()
    if os.environ.get("HGVM_SUBFIND", "1") != "1":   # test: không chạy nền
        return
    _thread = threading.Thread(target=_worker, daemon=True, name="subfind")
    _thread.start()


def stop():
    _stop.set()


# ---------- API quản trị ----------
def _overview():
    c = cfg()
    counts = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) AS n FROM sub_finds GROUP BY state")}
    recent = [dict(r) for r in db.q("""SELECT s.file_id, s.state, s.provider, s.release, s.score, s.error, s.updated_at,
                                              COALESCE(t.title_vi, t.title_en) AS title, e.season, e.episode
                                       FROM sub_finds s JOIN titles t ON t.id=s.title_id JOIN files f ON f.id=s.file_id
                                       LEFT JOIN episodes e ON e.id=f.episode_id
                                       WHERE s.tries > 0 ORDER BY s.updated_at DESC LIMIT 40""")]
    now = time.time()
    return {"enabled": c["enabled"], "subdl_key": _mask(c["subdl_key"]), "os_key": _mask(c["os_key"]),
            "os_user": c["os_user"], "os_pass": bool(c["os_pass"]), "counts": counts, "recent": recent,
            "pause": {k: v for k, v in status["pause"].items() if v > now}, "running": status["running"]}


@route("admin")
def admin_get(request):   # luồng phụ (gói ổn định 3)
    return ok(_overview())


@route("admin")
async def admin_save(request):
    d = await body(request)
    c = db.get_setting("subfind") or {}
    for k in ("subdl_key", "os_key", "os_user", "os_pass"):
        if k in d and d[k] is not None:
            v = str(d[k]).strip()
            if v and k in ("subdl_key", "os_key") and not re.fullmatch(r"[A-Za-z0-9._\-]{8,128}", v):
                raise ApiError(400, "Khoá không đúng dạng")
            c[k] = v
            if k.startswith("os_"):
                _os_token.update(token=None, at=0)
            status["pause"].pop("subdl" if k == "subdl_key" else "os", None)
    if "enabled" in d:
        c["enabled"] = bool(d["enabled"])
    db.set_setting("subfind", c)
    db.audit("subfind_settings", request.state.user["id"],
             {k: ("…" if k in ("subdl_key", "os_key", "os_pass") else v) for k, v in d.items()}, ip_of(request))
    return ok()


@route("admin")
async def admin_item(request):
    d = await body(request)
    fid = request.path_params["fid"]
    s = db.q1("SELECT * FROM sub_finds WHERE file_id=?", (fid,))
    if not s:
        raise ApiError(404, "Không có việc này")
    det = json.loads(s["detail"] or "{}")
    if d.get("action") == "reject":   # bản sai (lệch/khác phim) -> bỏ, tìm bản khác
        if det.get("id"):
            det["rejected"] = sorted(set(det.get("rejected") or []) | {det.pop("id")})
        try:
            os.remove(comm_path(fid))
        except OSError:
            pass
        from . import subnas
        subnas.discard(fid, "comm")   # bản đã chép ra NAS -> runner chuyển vào thùng rác
        db.x("UPDATE sub_finds SET state='queued', prio=1, detail=?, error='Quản trị bỏ bản trước', updated_at=? WHERE file_id=?",
             (json.dumps(det, ensure_ascii=False), db.now(), fid))
    elif d.get("action") == "retry":
        db.x("UPDATE sub_finds SET state='queued', prio=1, error=NULL, updated_at=? WHERE file_id=?", (db.now(), fid))
    else:
        raise ApiError(400, "Thao tác không hợp lệ")
    db.audit("subfind_item", request.state.user["id"], {"file": fid, "action": d.get("action")}, ip_of(request))
    return ok()


routes = [
    Route("/api/admin/subfind", admin_get),
    Route("/api/admin/subfind", admin_save, methods=["POST"]),
    Route("/api/admin/subfind/item/{fid}", admin_item, methods=["POST"]),
]
