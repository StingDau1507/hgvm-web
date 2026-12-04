"""Phim bộ từ video YouTube/Facebook (người dùng yêu cầu 01/12/2026).

Một bộ = thư mục <ổ>/Media/Phim-Bo/<Tên (Năm) {tmdb-ser-<mã>}>/ chứa các tập '[Tên tập] - S01E05 - {1080p} {WEB-DL}.mp4'
-> bộ quét nhận như phim bộ thường (web, app điện thoại, TV hiện danh sách tập, xem tiếp tập sau, không phải sửa app).

Tạo bộ: quản trị chọn video ĐÃ TẢI trong mục YouTube -> "Gom thành phim bộ". Website chỉ đọc NAS: ghi việc vào
<data>/import/yt/series.json; runner (YtSeries) đổi tên file video vào thư mục bộ (phần còn lại cất vào <bộ>/.goc/), báo
series-state.json -> website đổi đường dẫn file trong DB (giữ mã file) rồi quét lại.
Tập còn thiếu (đã bị xoá ở nền tảng này): "Thêm tập từ link" – link chính + link nguồn thay thế (YouTube/Facebook);
runner tải nguồn chính, lỗi thì tự thử nguồn kia, ghi thẳng vào thư mục bộ. Chỉ giữ 1 bản.
Trạng thái tập: queued (chờ gom) -> moved | download (đang tải, request_id) -> done | error.
"""
import json
import os
import re
import secrets
import time

from starlette.routing import Route

from . import db, youtube
from .web import ApiError, body, ok, route

RE_SRC_DIR = re.compile(r"^Media/(?:Video|Am-Nhac|Karaoke)/[^/]+\{tmdb-(?:yt|fb)-([A-Za-z0-9_-]{11}|[0-9]{12,25})\}$")
RE_EP = re.compile(r"(?:tập|tap|t\.|ep(?:isode)?\.?|phần|phan|part|#)\s*0*(\d{1,4})\b", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_series (
    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, year INTEGER,
    root_key TEXT NOT NULL, rel_dir TEXT NOT NULL, title_id TEXT, who TEXT, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS yt_series_eps (
    id INTEGER PRIMARY KEY, series_id INTEGER NOT NULL REFERENCES yt_series(id) ON DELETE CASCADE,
    season INTEGER NOT NULL DEFAULT 1, episode INTEGER NOT NULL, name TEXT,
    src_title_id TEXT, src_vid TEXT, alt_vid TEXT, from_dir TEXT, request_id INTEGER,
    state TEXT NOT NULL, error TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    UNIQUE(series_id, season, episode)
);
CREATE INDEX IF NOT EXISTS yt_series_eps_vid ON yt_series_eps(src_vid);
CREATE INDEX IF NOT EXISTS yt_series_eps_alt ON yt_series_eps(alt_vid)
"""


def ensure_schema():
    for stmt in SCHEMA.strip().split(";"):
        if stmt.strip():
            db.x(stmt)
    if "playlist_id" not in {r["name"] for r in db.q("PRAGMA table_info(yt_series)")}:   # bộ = 1 danh sách phát YouTube
        db.x("ALTER TABLE yt_series ADD COLUMN playlist_id TEXT")
    # sắp lại thứ tự tập / đổi tên hiển thị của bộ (runner đổi tên file trong thư mục bộ) – 01/12/2026
    db.x("""CREATE TABLE IF NOT EXISTS yt_series_ops(id INTEGER PRIMARY KEY, series_id INTEGER NOT NULL, payload TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'queued', error TEXT, who TEXT, created_at INTEGER, updated_at INTEGER)""")


def _path(name):
    return os.path.join(youtube.yt_dir(), name)


def clean(t, n=100):
    """Giống runner yt_clean: tên an toàn cho thư mục/file."""
    t = re.sub(r'[\x00-\x1f/\\:*?"<>|{}\[\]()]', " ", t or "")
    t = re.sub(r"\s+", " ", t).strip(" .-_")
    return t[:n].rstrip(" .-_")


RE_PART = re.compile(r"(?:mùa|mua|season|phần|phan|part|quyển|quyen|vol\.?)\s*0*(\d{1,3})\b", re.I)


def part_number(title):
    """'Mùa 4-6' -> 4: chỉ để xếp thứ tự khi gom (không phải số tập)."""
    m = RE_PART.search(title or "")
    return int(m.group(1)) if m else None


def natural(t):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", t or "")]


def _norm(t):
    return re.sub(r"[\W_]+", " ", (t or "").lower()).strip()


def ep_name(title, series_name):
    """Tên tập gọn: bỏ phần lặp tên bộ ở đầu – "Tụ Bảo Tiên Bồn: … (Mùa 1-3)" trong bộ "Tụ Bảo Tiên Bồn: …" -> "Mùa 1-3"."""
    t = (title or "").strip()
    s = _norm(series_name)
    if not s or not _norm(t).startswith(s) or len(_norm(t)) <= len(s):
        return t
    for i in range(1, len(t) + 1):   # vị trí trong tên gốc ứng với hết tên bộ
        if _norm(t[:i]) == s and not t[i:i + 1].isalnum():
            rest = re.sub(r"^[\s\-–—:|·,.()\[\]]+|[\s\-–—:|·,.()\[\]]+$", "", t[i:])
            return _part_label(rest) or rest or t
    return t


def _part_label(t):
    """Phần còn lại vẫn dài mà có "Mùa/Phần N" -> chỉ lấy từ đó: "Ta Xuyên Không … (Phần 2 (91 Tập" -> "Phần 2 (91 Tập)"."""
    if len(t) <= 30:
        return None
    m = RE_PART.search(t)
    if not m:
        return None
    seg = re.sub(r"[\s\-–—:|·,.(\[]+$", "", t[m.start():]).strip()
    seg += ")" * max(0, seg.count("(") - seg.count(")"))
    return seg if len(seg) <= 40 else None


def _short(sid, title):
    s = db.q1("SELECT name FROM yt_series WHERE id=?", (sid,))
    return ep_name(title, s and s["name"])


def ep_number(title):
    m = RE_EP.search(title or "")
    return int(m.group(1)) if m and 0 < int(m.group(1)) < 10000 else None


# ---------- tra cứu: video đã nằm trong bộ nào ----------
_HAVE_SQL = """SELECT e.src_vid, e.alt_vid, s.title_id FROM yt_series_eps e JOIN yt_series s ON s.id=e.series_id
               WHERE s.title_id IS NOT NULL AND e.state IN ('moved','done','download') AND ({cond}) AND EXISTS (
                 SELECT 1 FROM episodes x JOIN files f ON f.episode_id=x.id AND f.status='active'
                 WHERE x.title_id=s.title_id AND x.season=e.season AND x.episode=e.episode)"""


def title_of_vid(vid):
    r = db.q1(_HAVE_SQL.format(cond="e.src_vid=? OR e.alt_vid=?"), (vid, vid))
    return r["title_id"] if r else None


def titles_of_vids(vids):
    out = {}
    vids = [v for v in vids if v]
    for i in range(0, len(vids), 400):
        part = vids[i:i + 400]
        q = ",".join("?" * len(part))
        for r in db.q(_HAVE_SQL.format(cond=f"e.src_vid IN ({q}) OR e.alt_vid IN ({q})"), (*part, *part)):
            for v in (r["src_vid"], r["alt_vid"]):
                if v:
                    out[v] = r["title_id"]
    return out


def job_target(ep_id):
    """Đích của việc tải 1 tập (runner kiểm tra lại)."""
    r = db.q1("SELECT e.*, s.rel_dir, s.name sname, s.year FROM yt_series_eps e JOIN yt_series s ON s.id=e.series_id WHERE e.id=?", (ep_id,))
    if not r:
        return None
    return {"dir": r["rel_dir"], "season": r["season"], "episode": r["episode"], "name": r["name"] or "",
            "title": r["sname"], "year": r["year"]}


# ---------- tạo bộ / gom ----------
def display_name(t, n=120):
    """Tên hiển thị của bộ: giữ dấu ":" "!"…, chỉ bỏ ký tự điều khiển và ngoặc nhọn (dùng làm mã thư mục)."""
    t = re.sub(r"[\x00-\x1f{}]", " ", t or "")
    return re.sub(r"\s+", " ", t).strip()[:n].strip()


def _new_series(name, year, who, playlist_id=None):
    name = display_name(name)
    if not clean(name, 120):
        raise ApiError(400, "Nhập tên phim bộ")
    code = secrets.token_hex(4)
    rel = f"Media/Phim-Bo/{clean(name, 120)} ({year}) {{tmdb-ser-{code}}}"
    sid = db.x("INSERT INTO yt_series(code, name, year, root_key, rel_dir, who, created_at, playlist_id) VALUES(?,?,?,?,?,?,?,?)",
               (code, name, year, "xpen240", rel, who, db.now(), playlist_id)).lastrowid
    return sid


def gather(ids, who, series_id=None, name=None, season=1):
    """Gom các video đã tải (mã phim) vào bộ (mới hoặc có sẵn). Số tập: đọc 'Tập N' trong tên, không có thì nối tiếp theo năm/ngày thêm."""
    rows = []
    for tid in ids:
        t = db.q1("SELECT id, ext_id, root_key, rel_dir, title_vi, title_en, year, added_at, status FROM titles WHERE id=?", (str(tid),))
        if not t or (t["ext_id"] or "")[:3] not in ("yt-", "fb-") or t["status"] not in ("active", "review") or t["root_key"] != "xpen240":
            continue
        m = RE_SRC_DIR.match(t["rel_dir"] or "")
        if not m or m.group(1) != t["ext_id"][3:]:
            continue
        if db.q1("SELECT 1 FROM yt_series_eps WHERE src_title_id=? AND state IN ('queued','moved')", (t["id"],)):
            continue
        rows.append(t)
    if not rows:
        raise ApiError(400, "Không có video hợp lệ để gom (chỉ video đã tải trong mục YouTube/Facebook, chưa thuộc bộ nào)")
    try:
        season = max(0, min(99, int(season or 1)))
    except (TypeError, ValueError):
        season = 1
    if series_id:
        s = db.q1("SELECT * FROM yt_series WHERE id=?", (int(series_id),))
        if not s:
            raise ApiError(404, "Không có bộ này")
        sid = s["id"]
    else:
        sid = _new_series(name, min((t["year"] for t in rows if t["year"]), default=None) or time.localtime().tm_year, who)
    used = {r["episode"] for r in db.q("SELECT episode FROM yt_series_eps WHERE series_id=? AND season=?", (sid, season))}
    rows.sort(key=lambda t: (ep_number(t["title_vi"] or t["title_en"]) or 10 ** 6, part_number(t["title_vi"] or t["title_en"]) or 10 ** 6,
                             natural(t["title_vi"] or t["title_en"]), t["year"] or 0, t["added_at"] or 0))
    nxt, now, out = max(used, default=0) + 1, db.now(), []
    for t in rows:
        title = (t["title_vi"] or t["title_en"] or "").strip()
        n = ep_number(title)
        if not n or n in used:
            while nxt in used:
                nxt += 1
            n = nxt
        used.add(n)
        eid = db.x("""INSERT INTO yt_series_eps(series_id, season, episode, name, src_title_id, src_vid, from_dir, state, created_at, updated_at)
                      VALUES(?,?,?,?,?,?,?, 'queued', ?, ?)""",
                   (sid, season, n, _short(sid, title)[:200], t["id"], t["ext_id"][3:], t["rel_dir"], now, now)).lastrowid
        out.append({"id": eid, "episode": n, "name": title})
    export()
    return sid, out


GAP_DELETED = "Video đã bị xoá / riêng tư trên YouTube – dán link Facebook làm nguồn thay thế"
GAP_BLOCKED = "YouTube chặn bản quyền ở Việt Nam – dán link Facebook làm nguồn thay thế"


def plan_playlist(who, pid, pl_title, entries, items):
    """Lưu danh sách phát vào mục Video = 1 phim bộ (1 thư mục trên Xpen), tập N = vị trí N trong danh sách.
    entries: mục gốc của danh sách (kể cả video đã xoá/riêng tư); items: video tải được (đã _mark).
    -> {yt_id: ep_id} cho video cần tải (website tạo yêu cầu tải gắn series_ep).
    Video đã tải lẻ trong Media/Video -> gom vào bộ; video bị chặn / đã xoá -> tập trống chờ link Facebook thay thế."""
    s = db.q1("SELECT * FROM yt_series WHERE playlist_id=?", (pid,))
    sid = s["id"] if s else _new_series(pl_title or pid, time.localtime().tm_year, who, pid)
    have = {}
    for r in db.q("SELECT id, episode, src_vid, alt_vid FROM yt_series_eps WHERE series_id=? AND season=1", (sid,)):
        for v in (r["src_vid"], r["alt_vid"]):
            if v:
                have[v] = r["id"]
    used = {r["episode"] for r in db.q("SELECT episode FROM yt_series_eps WHERE series_id=? AND season=1", (sid,))}
    by = {it["yt_id"]: it for it in items}
    now, todo, merges, gaps = db.now(), {}, 0, []

    def number(n):
        if n not in used:
            used.add(n)
            return n
        m = max(used) + 1
        used.add(m)
        return m

    for n, e in enumerate(entries or [], 1):
        vid = str(e.get("id") or "")
        if not youtube.vid_ok(vid) or vid in have:
            continue
        it = by.get(vid)
        title = _short(sid, clean((it or {}).get("title") or e.get("title") or "", 200))
        if it is None or (it.get("skip") == "blocked"):
            if it is None and e.get("title") not in ("[Deleted video]", "[Private video]") and e.get("availability") not in ("private", "needs_auth", "subscriber_only"):
                continue   # không phải video (vd. mục lạ) -> bỏ
            gaps.append(db.x("""INSERT INTO yt_series_eps(series_id, season, episode, name, src_vid, state, error, created_at, updated_at)
                    VALUES(?,1,?,?,?, 'error', ?, ?, ?)""",
                 (sid, number(n), title if it else f"Tập {n}", vid, GAP_BLOCKED if it else GAP_DELETED, now, now)).lastrowid)
            continue
        if it.get("skip") or it.get("live") or it.get("too_long") or it.get("series"):
            continue
        if it.get("available"):
            t = db.q1("SELECT id, rel_dir FROM titles WHERE id=?", (it["available"],))
            if t and (t["rel_dir"] or "").startswith("Media/Video/") and RE_SRC_DIR.match(t["rel_dir"]) and \
                    not db.q1("SELECT 1 FROM yt_series_eps WHERE src_title_id=? AND state IN ('queued','moved')", (t["id"],)):
                db.x("""INSERT INTO yt_series_eps(series_id, season, episode, name, src_title_id, src_vid, from_dir, state, created_at, updated_at)
                        VALUES(?,1,?,?,?,?,?, 'queued', ?, ?)""", (sid, number(n), title, t["id"], vid, t["rel_dir"], now, now))
                merges += 1
            continue
        if it.get("requested"):
            continue
        todo[vid] = db.x("""INSERT INTO yt_series_eps(series_id, season, episode, name, src_vid, state, created_at, updated_at)
                            VALUES(?,1,?,?,?, 'download', ?, ?)""", (sid, number(n), title, vid, now, now)).lastrowid
    if merges:
        export()
    return sid, todo, gaps


def gap_requests(user, ep_ids, channel, label, batch_id):
    """Tập trống -> 1 dòng LỖI trong Quản trị → YouTube (dán link thay thế ngay tại dòng đó). Không vào hàng tải."""
    now = db.now()
    for eid in ep_ids:
        e = db.q1("SELECT e.*, s.name sname FROM yt_series_eps e JOIN yt_series s ON s.id=e.series_id WHERE e.id=?", (eid,))
        if not e or e["request_id"]:
            continue
        rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,note,status,error,decided_by,decided_at,created_at,updated_at,batch_id,series_ep)
                      VALUES(?, 'video', ?,?,?,?, 'error', ?, 'tự động', ?,?,?,?,?)""",
                   (user["id"], e["src_vid"], f"{e['sname']} – tập {e['episode']}: {e['name'] or ''}".strip(" :")[:200], channel,
                    f"Phim bộ: {label}"[:300], e["error"], now, now, now, batch_id, eid)).lastrowid
        db.x("UPDATE yt_series_eps SET request_id=? WHERE id=?", (rid, eid))


def _resolve(url):
    """Link/mã video YouTube hoặc Facebook -> (mã, tên, kênh, thời lượng)."""
    u = (url or "").strip()
    if not u:
        return None
    if youtube.RE_FB_URL.search(u):
        it = youtube.fb_info(youtube.RE_FB_URL.search(u).group(0))
        return it["yt_id"], it["title"], it["channel"], it["duration"]
    m = youtube.RE_URL_ID.search(u)
    vid = m.group(1) if m else u
    if not youtube.vid_ok(vid):
        raise ApiError(400, f"Link không hợp lệ: {u[:80]}")
    return vid, None, None, None


def add_episode(sid, user, url, alt_url=None, episode=None, season=1, name=None):
    s = db.q1("SELECT * FROM yt_series WHERE id=?", (int(sid),))
    if not s:
        raise ApiError(404, "Không có bộ này")
    try:
        main = _resolve(url)
        alt = _resolve(alt_url) if alt_url else None
    except ApiError:
        raise
    except Exception as e:  # noqa – yt-dlp
        raise ApiError(502, f"Không đọc được link: {str(e)[:200]}")
    if not main:
        raise ApiError(400, "Dán link tập phim (YouTube hoặc Facebook)")
    if alt and alt[0] == main[0]:
        alt = None
    try:
        season = max(0, min(99, int(season or 1)))
        episode = int(episode) if episode else None
    except (TypeError, ValueError):
        raise ApiError(400, "Số tập không hợp lệ")
    used = {r["episode"] for r in db.q("SELECT episode FROM yt_series_eps WHERE series_id=? AND season=?", (s["id"], season))}
    if episode is None:
        episode = ep_number(name or main[1] or "") or max(used, default=0) + 1
    if not 1 <= episode <= 9999:
        raise ApiError(400, "Số tập không hợp lệ")
    if episode in used:
        raise ApiError(400, f"Bộ đã có tập {episode}")
    for v in (main[0], alt and alt[0]):
        if v and db.q1("SELECT 1 FROM yt_requests WHERE (yt_id=? OR alt_id=?) AND status IN ('pending','approved','downloading','importing')", (v, v)):
            raise ApiError(400, "Video này đang chờ tải")
    title = clean(name, 200) if name else _short(s["id"], clean(main[1] or (alt and alt[1]) or "", 200))
    title = title or f"Tập {episode}"
    now = db.now()
    eid = db.x("""INSERT INTO yt_series_eps(series_id, season, episode, name, src_vid, alt_vid, state, created_at, updated_at)
                  VALUES(?,?,?,?,?,?, 'download', ?, ?)""", (s["id"], season, episode, title, main[0], alt and alt[0], now, now)).lastrowid
    who = youtube.who_name(user)
    rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,note,status,decided_by,decided_at,created_at,updated_at,alt_id,series_ep)
                  VALUES(?,?,?,?,?,?,?, 'approved', ?,?,?,?,?,?)""",
               (user["id"], "video", main[0], title, main[2] or (alt and alt[2]), main[3] or (alt and alt[3]),
                f"Phim bộ: {s['name']} – tập {episode}"[:300], who, now, now, now, alt and alt[0], eid)).lastrowid
    db.x("UPDATE yt_series_eps SET request_id=? WHERE id=?", (rid, eid))
    youtube.export_queue()
    return {"id": eid, "episode": episode, "name": title, "request_id": rid}


# ---------- runner <-> website ----------
def export():
    ops = []
    for r in db.q("SELECT e.*, s.root_key FROM yt_series_eps e JOIN yt_series s ON s.id=e.series_id WHERE e.state='queued' ORDER BY e.id"):
        ops.append({"id": r["id"], "root_key": r["root_key"], "from": r["from_dir"], "vid": r["src_vid"], "series": job_target(r["id"]),
                    "created": r["created_at"]})   # mã việc có thể dùng lại sau khi xoá bộ -> runner so thời điểm
    renum = []
    for o in db.q("SELECT o.*, s.root_key, s.rel_dir FROM yt_series_ops o JOIN yt_series s ON s.id=o.series_id WHERE o.state='queued' ORDER BY o.id"):
        pl = json.loads(o["payload"])
        renum.append({"id": f"r{o['id']}", "root_key": o["root_key"], "dir": o["rel_dir"], "map": pl.get("map") or [], "created": o["created_at"],
                      "title": pl.get("title")})
    youtube._write_json(_path("series.json"), {"updated": db.now(), "ops": ops, "renum": renum})


def _apply_renum(o, js, now):
    """Runner đã đổi tên file trong thư mục bộ -> DB: đường dẫn file (giữ mã), số tập, tên bộ."""
    pl = json.loads(o["payload"])
    pairs = [(a, b) for a, b in (js.get("files") or {}).items() if isinstance(a, str) and isinstance(b, str)
             and a.startswith(o["rel_dir"] + "/") and b.startswith(o["rel_dir"] + "/")]
    with db.tx():   # đổi chéo: 2 bước qua đường dẫn tạm để không vướng UNIQUE(root_key, rel_path)
        for a, b in pairs:
            db.x("UPDATE files SET rel_path=? WHERE root_key=? AND rel_path=?", ("\x00renum\x00" + a, o["root_key"], a))
        for a, b in pairs:
            if db.q1("SELECT 1 FROM files WHERE root_key=? AND rel_path=?", (o["root_key"], b)):   # bộ quét đã thêm bản mới
                db.x("DELETE FROM files WHERE root_key=? AND rel_path=?", (o["root_key"], b))
            db.x("UPDATE files SET rel_path=? WHERE root_key=? AND rel_path=?", (b, o["root_key"], "\x00renum\x00" + a))
    mp = {(a[0], a[1]): b[1] for a, b in pl.get("map") or []}
    eps = db.q("SELECT id, season, episode FROM yt_series_eps WHERE series_id=?", (o["series_id"],))
    for e in eps:   # 2 bước để không vướng UNIQUE(series_id, season, episode)
        if (e["season"], e["episode"]) in mp:
            db.x("UPDATE yt_series_eps SET episode=? WHERE id=?", (-e["id"], e["id"]))
    for e in eps:
        if (e["season"], e["episode"]) in mp:
            db.x("UPDATE yt_series_eps SET episode=?, updated_at=? WHERE id=?", (mp[(e["season"], e["episode"])], now, e["id"]))
    if pl.get("title"):
        db.x("UPDATE yt_series SET name=? WHERE id=?", (pl["title"], o["series_id"]))
        if o["title_id"]:
            db.x("UPDATE titles SET title_vi=?, title_en=?, updated_at=? WHERE id=?", (pl["title"], pl["title"], now, o["title_id"]))
    db.x("DELETE FROM dir_state WHERE root_key=? AND rel_dir=?", (o["root_key"], o["rel_dir"]))
    db.x("UPDATE yt_series_ops SET state='done', updated_at=? WHERE id=?", (now, o["id"]))


RE_TAG = re.compile(r" - S(\d{1,3})E(\d{1,4}) - ")
VIDEO_EXT = (".mp4", ".mkv", ".webm")


def relink(s):
    """Người dùng tự đổi tên file trong thư mục bộ trên NAS (vd. "- S01E03 -" -> "- S01E39 -"): ghép file cũ/mới theo dung lượng,
    giữ nguyên mã file và mã tập (lịch sử xem), đổi đường dẫn + số tập trong DB. Chỉ đọc NAS. True = có thay đổi (cần quét lại)."""
    from .config import settings
    base = settings.roots.get(s["root_key"])
    try:
        names = os.listdir(os.path.join(base, s["rel_dir"])) if base else []
    except OSError:
        return False
    if not any(n.lower().endswith(VIDEO_EXT) for n in names):   # thư mục trống/không đọc được -> không đụng gì
        return False
    pre = s["rel_dir"] + "/"
    rows = db.q("SELECT id, rel_path, size, episode_id, title_id FROM files WHERE root_key=? AND substr(rel_path, 1, ?)=?",
                (s["root_key"], len(pre), pre))
    known = {r["rel_path"] for r in rows}
    have = set(names)
    gone = [r for r in rows if r["rel_path"][len(pre):] not in have and "/" not in r["rel_path"][len(pre):]]
    if not gone:
        return False
    new = {}
    for n in names:
        if n.lower().endswith(VIDEO_EXT) and pre + n not in known and RE_TAG.search(n):
            try:
                new.setdefault(os.path.getsize(os.path.join(base, s["rel_dir"], n)), []).append(n)
            except OSError:
                pass
    pairs = []   # (dòng file cũ, tên mới, mùa, tập)
    for r in gone:
        c = new.get(r["size"]) or []
        if len(c) == 1 and sum(1 for g in gone if g["size"] == r["size"]) == 1:
            m = RE_TAG.search(c[0])
            pairs.append((r, c[0], int(m.group(1)), int(m.group(2))))
    if not pairs:
        return False
    now = db.now()
    with db.tx():
        epmap = {}   # (mùa, tập) cũ -> mới
        for i, (r, n, se, ep) in enumerate(pairs):
            db.x("UPDATE files SET rel_path=? WHERE id=?", ("\x00relink\x00" + r["rel_path"], r["id"]))
            if r["episode_id"]:
                e = db.q1("SELECT season, episode FROM episodes WHERE id=?", (r["episode_id"],))
                if e and (e["season"], e["episode"]) != (se, ep):
                    epmap[(e["season"], e["episode"])] = (se, ep)
                    db.x("UPDATE episodes SET episode=? WHERE id=?", (-1000000 - i, r["episode_id"]))
        for r, n, se, ep in pairs:
            db.x("DELETE FROM files WHERE root_key=? AND rel_path=?", (s["root_key"], pre + n))   # bộ quét lỡ thêm bản mới
            db.x("UPDATE files SET rel_path=?, status='active', missing_since=NULL WHERE id=?", (pre + n, r["id"]))
            if r["episode_id"]:
                old = db.q1("SELECT id FROM episodes WHERE title_id=? AND season=? AND episode=? AND id<>?", (r["title_id"], se, ep, r["episode_id"]))
                if old:   # tập trống bộ quét đã tạo cho tên mới -> bỏ (chuyển file của nó nếu có)
                    db.x("UPDATE files SET episode_id=? WHERE episode_id=?", (r["episode_id"], old["id"]))
                    db.x("UPDATE progress SET episode_id=? WHERE episode_id=?", (r["episode_id"], old["id"]))
                    db.x("DELETE FROM episodes WHERE id=?", (old["id"],))
                db.x("UPDATE episodes SET season=?, episode=? WHERE id=?", (se, ep, r["episode_id"]))
        eps = db.q("SELECT id, season, episode FROM yt_series_eps WHERE series_id=?", (s["id"],))
        for e in eps:
            if (e["season"], e["episode"]) in epmap:
                db.x("UPDATE yt_series_eps SET episode=? WHERE id=?", (-e["id"], e["id"]))
        for e in eps:
            if (e["season"], e["episode"]) in epmap:
                se, ep = epmap[(e["season"], e["episode"])]
                db.x("UPDATE yt_series_eps SET season=?, episode=?, updated_at=? WHERE id=?", (se, ep, now, e["id"]))
        db.x("DELETE FROM dir_state WHERE root_key=? AND rel_dir=?", (s["root_key"], s["rel_dir"]))
    return True


def sync():
    """series-state.json của runner -> DB; sau khi quét: gắn mã phim của bộ, đặt tên tập, trạng thái tập tải từ link."""
    st = youtube._read_json(_path("series-state.json")) or {}
    changed, rescan = False, set()
    for sid, js in (st.get("items") or {}).items():
        try:
            r = db.q1("SELECT e.*, s.root_key, s.id AS sid FROM yt_series_eps e JOIN yt_series s ON s.id=e.series_id WHERE e.id=?", (int(sid),))
        except ValueError:
            continue
        if not r or r["state"] != "queued" or (js.get("at") or 0) < r["created_at"]:   # kết quả cũ của việc đã xoá cùng mã
            continue
        now = db.now()
        if js.get("status") == "moved":
            for old, new in (js.get("files") or {}).items():
                if not (isinstance(old, str) and isinstance(new, str) and old.startswith(r["from_dir"] + "/") and new.startswith("Media/Phim-Bo/")):
                    continue
                db.x("UPDATE files SET rel_path=? WHERE root_key=? AND rel_path=?", (new, r["root_key"], old))   # giữ mã file
            db.x("UPDATE titles SET status='hidden', updated_at=? WHERE id=?", (now, r["src_title_id"]))   # video lẻ -> thành tập
            db.x("DELETE FROM dir_state WHERE root_key=? AND rel_dir=?", (r["root_key"], r["from_dir"]))
            db.x("UPDATE yt_series_eps SET state='moved', error=NULL, updated_at=? WHERE id=?", (now, r["id"]))
            rescan.add(r["sid"])
            changed = True
        elif js.get("status") == "error":
            db.x("UPDATE yt_series_eps SET state='error', error=?, updated_at=? WHERE id=?", (str(js.get("error") or "")[:300], now, r["id"]))
            changed = True
    for o in db.q("SELECT o.*, s.rel_dir, s.root_key, s.title_id FROM yt_series_ops o JOIN yt_series s ON s.id=o.series_id WHERE o.state='queued'"):
        js = (st.get("items") or {}).get(f"r{o['id']}") or {}
        if (js.get("at") or 0) < o["created_at"]:
            js = {}
        now = db.now()
        if js.get("status") == "done":
            try:
                _apply_renum(o, js, now)
            except Exception as ex:  # noqa – một việc lỗi không được làm hỏng cả vòng tick
                import logging
                logging.getLogger("hgvm.yt_series").exception("sắp lại bộ %s", o["series_id"])
                db.x("UPDATE yt_series_ops SET state='error', error=?, updated_at=? WHERE id=?", (f"Lỗi cập nhật DB: {ex}"[:300], now, o["id"]))
                changed = True
                continue
            rescan.add(o["series_id"])
            changed = True
        elif js.get("status") == "error":
            db.x("UPDATE yt_series_ops SET state='error', error=?, updated_at=? WHERE id=?", (str(js.get("error") or "")[:300], now, o["id"]))
            changed = True
    for s in db.q("SELECT * FROM yt_series"):   # người dùng tự đổi tên file trên NAS
        try:
            if relink(s):
                rescan.add(s["id"])
                changed = True
        except Exception as ex:  # noqa
            import logging
            logging.getLogger("hgvm.yt_series").warning("ghép lại file bộ %s lỗi: %s", s["id"], ex)
    if changed:
        export()
    for sid in rescan:
        s = db.q1("SELECT rel_dir FROM yt_series WHERE id=?", (sid,))
        from .library.scanner import ScanBusy, scanner
        try:
            scanner.start("quick", ("xpen240", s["rel_dir"]))
        except ScanBusy:
            pass   # lượt quét định kỳ sau tự nhận
        except Exception as e:  # noqa
            import logging
            logging.getLogger("hgvm.yt_series").warning("quét bộ %s lỗi: %s", s["rel_dir"], e)
    # bộ đã được quét: gắn mã phim, đặt tên tập (bộ quét để trống tên tập có số)
    for s in db.q("SELECT * FROM yt_series"):
        if not s["title_id"]:
            t = db.q1("SELECT id FROM titles WHERE kind='tv' AND ext_id=?", ("ser-" + s["code"],))
            if not t:
                continue
            db.x("UPDATE yt_series SET title_id=? WHERE id=?", (t["id"], s["id"]))
            tid = t["id"]
        else:
            tid = s["title_id"]
        eps = db.q("SELECT season, episode, name FROM yt_series_eps WHERE series_id=? AND name IS NOT NULL", (s["id"],))
        names = [e["name"] for e in eps]
        for e in eps:
            db.x("UPDATE episodes SET name=? WHERE title_id=? AND season=? AND episode=? AND (name IS NULL OR name='' OR name IN (%s))"
                 % ",".join("?" * len(names)), (e["name"], tid, e["season"], e["episode"], *names))
    # tập tải từ link: theo trạng thái yêu cầu tải
    for e in db.q("""SELECT e.id, r.status, r.error FROM yt_series_eps e JOIN yt_requests r ON r.id=e.request_id
                     WHERE e.state='download' AND r.status IN ('ready','error','rejected')"""):
        st_ = "done" if e["status"] == "ready" else "error"
        db.x("UPDATE yt_series_eps SET state=?, error=?, updated_at=? WHERE id=?",
             (st_, None if st_ == "done" else (e["error"] or "Không tải được"), db.now(), e["id"]))


# ---------- API (chỉ admin) ----------
def _series_json(s):
    eps = [dict(r) for r in db.q("""SELECT e.id, e.season, e.episode, e.name, e.state, e.error, e.src_vid, e.alt_vid, e.request_id,
                                          r.status req_status, r.progress
                                   FROM yt_series_eps e LEFT JOIN yt_requests r ON r.id=e.request_id
                                   WHERE e.series_id=? ORDER BY e.season, e.episode""", (s["id"],))]
    for e in eps:
        e["src_site"] = "fb" if youtube.is_fb(e["src_vid"] or "") else "yt"
        e["alt_site"] = ("fb" if youtube.is_fb(e["alt_vid"]) else "yt") if e["alt_vid"] else None
    op = db.q1("SELECT state, error FROM yt_series_ops WHERE series_id=? ORDER BY id DESC LIMIT 1", (s["id"],))
    return {"id": s["id"], "name": s["name"], "year": s["year"], "title_id": s["title_id"], "rel_dir": s["rel_dir"], "episodes": eps,
            "op": dict(op) if op else None}


@route("admin")
async def admin_list(request):
    return ok({"items": [_series_json(s) for s in db.q("SELECT * FROM yt_series ORDER BY id DESC")]})


@route("admin")
async def admin_gather(request):
    user = request.state.user
    d = await body(request)
    ids = [str(i) for i in (d.get("ids") or [])][:500]
    if not ids:
        raise ApiError(400, "Chưa chọn video nào")
    sid, eps = gather(ids, youtube.who_name(user), d.get("series_id"), d.get("name"), d.get("season") or 1)
    db.audit("yt_series_gather", user["id"], {"series": sid, "ids": ids})
    return ok({"series_id": sid, "episodes": eps})


@route("admin")
async def admin_add_episode(request):
    from starlette.concurrency import run_in_threadpool
    user = request.state.user
    d = await body(request)
    r = await run_in_threadpool(add_episode, request.path_params["id"], user, d.get("url"), d.get("alt_url"),
                                d.get("episode"), d.get("season") or 1, d.get("name"))
    db.audit("yt_series_add", user["id"], {"series": request.path_params["id"], "ep": r["id"]})
    return ok(r)


@route("admin")
async def admin_edit_episode(request):
    """Sửa tên tập; thêm/đổi nguồn thay thế cho tập tải lỗi (tải lại)."""
    from starlette.concurrency import run_in_threadpool
    d = await body(request)
    e = db.q1("SELECT e.*, s.title_id FROM yt_series_eps e JOIN yt_series s ON s.id=e.series_id WHERE e.id=?", (request.path_params["id"],))
    if not e:
        raise ApiError(404, "Không có tập này")
    now = db.now()
    if d.get("name") is not None:
        name = clean(d["name"], 200)
        if not name:
            raise ApiError(400, "Tên tập trống")
        db.x("UPDATE yt_series_eps SET name=?, updated_at=? WHERE id=?", (name, now, e["id"]))
        if e["title_id"]:
            db.x("UPDATE episodes SET name=? WHERE title_id=? AND season=? AND episode=?", (name, e["title_id"], e["season"], e["episode"]))
    if d.get("alt_url"):
        if e["state"] != "error":
            raise ApiError(400, "Chỉ thêm nguồn thay thế cho tập tải lỗi / tập trống")
        try:
            alt = await run_in_threadpool(_resolve, d["alt_url"])
        except ApiError:
            raise
        except Exception as ex:  # noqa
            raise ApiError(502, f"Không đọc được link: {str(ex)[:200]}")
        db.x("UPDATE yt_series_eps SET alt_vid=?, state='download', error=NULL, updated_at=? WHERE id=?", (alt[0], now, e["id"]))
        if e["request_id"]:
            db.x("""UPDATE yt_requests SET alt_id=?, status='approved', error=NULL, decided_at=?, updated_at=? WHERE id=?""",
                 (alt[0] if alt[0] != e["src_vid"] else None, now, now, e["request_id"]))
        else:   # tập trống (video bị chặn/xoá trên YouTube) -> tải thẳng từ nguồn thay thế
            user = request.state.user
            rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,note,status,decided_by,decided_at,created_at,updated_at,series_ep)
                          VALUES(?, 'video', ?,?,?,?,?, 'approved', ?,?,?,?,?)""",
                       (user["id"], alt[0], e["name"] or f"Tập {e['episode']}", alt[2], alt[3], "Phim bộ: nguồn thay thế",
                        youtube.who_name(user), now, now, now, e["id"])).lastrowid
            db.x("UPDATE yt_series_eps SET request_id=? WHERE id=?", (rid, e["id"]))
        youtube.export_queue()
    return ok()


@route("admin")
async def admin_order(request):
    """Sắp lại thứ tự tập ({ids: [mã tập theo thứ tự mới]}) và/hoặc đổi tên hiển thị của bộ ({name}).
    Số tập mới = các số tập hiện có của những tập đó, xếp theo thứ tự mới (tập trống/đang tải giữ nguyên số)."""
    user = request.state.user
    d = await body(request)
    s = db.q1("SELECT * FROM yt_series WHERE id=?", (request.path_params["id"],))
    if not s:
        raise ApiError(404, "Không có bộ này")
    if db.q1("SELECT 1 FROM yt_series_ops WHERE series_id=? AND state='queued'", (s["id"],)):
        raise ApiError(400, "Bộ đang được sắp xếp lại – đợi khoảng 1 phút")
    if db.q1("SELECT 1 FROM yt_series_eps WHERE series_id=? AND state IN ('queued','download')", (s["id"],)):
        raise ApiError(400, "Bộ đang có tập chờ gom / đang tải – đợi xong rồi sắp lại")
    title = display_name(d.get("name")) if d.get("name") is not None else None
    if title is not None and not clean(title, 120):
        raise ApiError(400, "Tên bộ trống")
    mp = []
    ids = [int(i) for i in (d.get("ids") or []) if str(i).isdigit()]
    if ids:
        eps = {e["id"]: e for e in db.q("SELECT * FROM yt_series_eps WHERE series_id=? AND state IN ('moved','done')", (s["id"],))}
        if len(set(ids)) != len(ids) or any(i not in eps for i in ids):
            raise ApiError(400, "Danh sách tập không hợp lệ")
        if len({eps[i]["season"] for i in ids}) != 1:
            raise ApiError(400, "Chỉ sắp lại trong cùng một mùa")
        nums = sorted(eps[i]["episode"] for i in ids)
        mp = [[[eps[i]["season"], eps[i]["episode"]], [eps[i]["season"], n]] for i, n in zip(ids, nums) if eps[i]["episode"] != n]
    if title == s["name"]:
        title = None
    if not mp and not title:
        return ok({"queued": False})
    now = db.now()
    db.x("INSERT INTO yt_series_ops(series_id, payload, who, created_at, updated_at) VALUES(?,?,?,?,?)",
         (s["id"], json.dumps({"map": mp, "title": title}, ensure_ascii=False), youtube.who_name(user), now, now))
    db.audit("yt_series_order", user["id"], {"series": s["id"], "map": mp, "title": title})
    export()
    return ok({"queued": True, "moves": len(mp)})


routes = [
    Route("/api/admin/yt/series/{id:int}/order", admin_order, methods=["POST"]),
    Route("/api/admin/yt/series", admin_list),
    Route("/api/admin/yt/series", admin_gather, methods=["POST"]),
    Route("/api/admin/yt/series/{id:int}/episode", admin_add_episode, methods=["POST"]),
    Route("/api/admin/yt/series/eps/{id:int}", admin_edit_episode, methods=["POST"]),
]
