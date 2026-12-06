"""Phần YouTube (Video + Âm nhạc + Karaoke): thành viên tìm trên YouTube, chọn video -> yêu cầu chờ duyệt -> quản trị duyệt
-> runner trên host tải bằng yt-dlp vào /mnt/xpen240/Media/<Video|Am-Nhac|Karaoke>/<Tên (Năm) {tmdb-yt-ID}>/ -> quét
-> hiện ở danh mục "YouTube – Video" / "Âm nhạc" / "Karaoke", xem bằng trình phát như phim (web + các app).

Website (container) chỉ đọc NAS: nó ghi hàng đợi <data>/import/yt/queue.json, runner đọc, KIỂM TRA LẠI (mã video
11 ký tự, loại), tự lấy tên/mô tả từ YouTube và ghi trạng thái <data>/import/yt/state.json.
Trạng thái yêu cầu: pending -> approved -> downloading -> importing -> ready | rejected | error.
"""
import json
import threading
import logging
import os
import re
import shutil
import time

from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from . import config, db, notify
from .web import ApiError, body, ok, rate_limit, route

log = logging.getLogger("hgvm.youtube")

KINDS = {"music": "Âm nhạc", "karaoke": "Karaoke", "video": "Video"}
RE_KARAOKE = re.compile(r"karaoke|karaok\b|thiếu giọng|beat\s+(?:chuẩn|gốc|tone)|\btone\s+(?:nam|nữ)\b", re.I)


def kind_for(kind, title):
    """Chọn "Âm nhạc" mà tên là karaoke (Karaoke Tone Nữ…, beat chuẩn…) -> tự xếp vào mục Karaoke."""
    return "karaoke" if kind == "music" and RE_KARAOKE.search(title or "") else kind
RE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
RE_FB_ID = re.compile(r"^[0-9]{12,25}$")   # video Facebook (01/12/2026) – mã YouTube luôn đúng 11 ký tự nên không lẫn
RE_FB_URL = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)?(?:facebook\.com|fb\.watch|fb\.com)/\S+", re.I)


def vid_ok(v):
    return bool(v and (RE_ID.match(v) or RE_FB_ID.match(v)))


def is_fb(v):
    return bool(v and RE_FB_ID.match(v))


def vid_url(v):
    return f"https://www.facebook.com/watch/?v={v}" if is_fb(v) else f"https://youtu.be/{v}"


def site_vi(v):
    return "Facebook" if is_fb(v) else "YouTube"
RE_URL_LIST = re.compile(r"(?:youtube\.com|youtu\.be)/\S*[?&]list=([\w-]+)")   # link danh sách phát / album YouTube Music
RE_URL_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})")
MAX_DURATION = 4 * 3600      # video dài hơn 4 giờ không nhận (thường là livestream ghi lại)
MAX_DURATION_VIDEO = 24 * 3600   # mục Video (phim tổng hợp nhiều mùa trên Facebook/YouTube) nhận tới 24 giờ


def too_long(dur, kind=None):
    return bool(dur and dur > (MAX_DURATION_VIDEO if kind in (None, "video") else MAX_DURATION))

MAX_PENDING_PER_USER = 30
ACTIVE = ("pending", "approved", "downloading", "importing")
STATUS_VI = {"pending": "Chờ duyệt", "approved": "Đã duyệt – chờ tải", "downloading": "Đang tải", "importing": "Đang nhập",
             "ready": "Đã có", "rejected": "Từ chối", "error": "Lỗi", "deleted": "Đã xoá"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_requests (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                 -- video | music | karaoke
    yt_id TEXT NOT NULL,
    title TEXT NOT NULL, channel TEXT, duration INTEGER, note TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT, progress REAL, title_id TEXT,
    decided_by TEXT, decided_at INTEGER,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS yt_requests_status ON yt_requests(status);
CREATE INDEX IF NOT EXISTS yt_requests_yt ON yt_requests(yt_id);
-- video không tải nữa: đã xoá vì tải nhầm (deleted) hoặc YouTube chặn ở Việt Nam (blocked, vd. khiếu nại bản quyền)
-- -> lưu cả danh sách phát bỏ qua, video bị chặn không nhận yêu cầu lẻ
CREATE TABLE IF NOT EXISTS yt_skip (
    yt_id TEXT PRIMARY KEY, reason TEXT NOT NULL, title TEXT, detail TEXT, at INTEGER NOT NULL
);
-- lưu cả danh sách phát: 1 lần duyệt cho nhiều video (yt_requests.batch_id)
CREATE TABLE IF NOT EXISTS yt_batches (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    playlist_id TEXT NOT NULL, title TEXT NOT NULL, channel TEXT, kind TEXT NOT NULL,
    n INTEGER NOT NULL, total_sec INTEGER, tg_mid INTEGER, created_at INTEGER NOT NULL,
    done_at INTEGER, stopped_by TEXT
);
"""
MB_PER_MIN = 12          # ước tính dung lượng 1080p (đo thực tế 7–17 MB/phút)
MAX_BATCH = 1000         # mỗi lần lưu cả danh sách (duyệt 1 lần); danh sách dài hơn -> "Lưu tiếp" phần còn lại
PLAYLIST_MAX = 5000      # đọc tối đa ngần này video của một danh sách phát

CATEGORIES = [("tv", "phim-bo-online", "Phim bộ (YouTube/Facebook)", ["Phim-Bo"], 199, 0),
              ("movie", "youtube-video", "YouTube – Video", ["Video"], 200, 0),
              ("movie", "am-nhac", "Âm nhạc", ["Am-Nhac"], 210, 0),
              ("movie", "karaoke", "Karaoke", ["Karaoke"], 205, 0)]


def ensure_schema():
    for stmt in SCHEMA.strip().split(";"):
        if stmt.strip():
            db.x(stmt)
    for kind, slug, name, folders, sort, kid in CATEGORIES:
        db.x("INSERT OR IGNORE INTO categories(kind,slug,name,folders,sort,kid_safe) VALUES(?,?,?,?,?,?)",
             (kind, slug, name, json.dumps(folders), sort, kid))
    cols = {r["name"] for r in db.q("PRAGMA table_info(yt_requests)")}
    if "tg_mid" not in cols:
        db.x("ALTER TABLE yt_requests ADD COLUMN tg_mid INTEGER")
    if "batch_id" not in cols:
        db.x("ALTER TABLE yt_requests ADD COLUMN batch_id INTEGER")
    db.x("CREATE INDEX IF NOT EXISTS yt_requests_batch ON yt_requests(batch_id)")
    bcols = {r["name"] for r in db.q("PRAGMA table_info(yt_batches)")}
    for c in ("done_at INTEGER", "stopped_by TEXT"):
        if c.split()[0] not in bcols:
            db.x(f"ALTER TABLE yt_batches ADD COLUMN {c}")
    for c in ("alt_id TEXT", "series_ep INTEGER", "thumb TEXT"):   # nguồn thay thế / tập phim bộ / ảnh (Facebook)
        if c.split()[0] not in cols:
            db.x(f"ALTER TABLE yt_requests ADD COLUMN {c}")
    from . import yt_trash
    yt_trash.ensure_schema()
    from . import yt_move
    yt_move.ensure_schema()
    from . import yt_series
    yt_series.ensure_schema()
    migrate_skips()
    _tg_listen()
    fill_channels()
    # yêu cầu đang chờ duyệt chưa có nút Telegram (gửi trước khi có tính năng này / gửi lỗi) -> gửi nút
    if notify.enabled("requests") and all(notify.creds()):
        for r in db.q("SELECT id FROM yt_requests WHERE status='pending' AND tg_mid IS NULL AND batch_id IS NULL AND created_at>?", (db.now() - 3 * 86400,)):
            _tg_ask(r["id"], None)


def migrate_skips():
    """Video đã xoá + yêu cầu lỗi vĩnh viễn có từ trước -> yt_skip; yêu cầu lỗi đó tự từ chối (khỏi hiện mãi ở Quản trị)."""
    for r in db.q("SELECT yt_id, title FROM yt_deletes WHERE state NOT IN ('restored') AND yt_id NOT IN (SELECT yt_id FROM yt_skip)"):
        skip_add(r["yt_id"], "deleted", r["title"])
    for r in db.q("SELECT id, yt_id, title, error FROM yt_requests WHERE status='error' AND error IS NOT NULL"):
        if RE_BLOCKED.search(r["error"]):
            skip_add(r["yt_id"], "blocked", r["title"], r["error"])
            db.x("UPDATE yt_requests SET status='rejected', error=?, decided_by='tự động', updated_at=? WHERE id=?",
                 ("Bị chặn ở Việt Nam (bản quyền) – không tải được", db.now(), r["id"]))


# ---------- duyệt bằng nút Telegram ----------
def who_name(user):
    return user["display_name"] or user["username"]


def _tg_listen():
    notify.on_callback("yt", _tg_decide, lambda: bool(db.q1(
        """SELECT 1 FROM yt_requests r LEFT JOIN yt_batches b ON b.id=r.batch_id
           WHERE (r.status='pending' AND (r.tg_mid IS NOT NULL OR b.tg_mid IS NOT NULL))
              OR (b.tg_mid IS NOT NULL AND r.status IN ('approved','downloading')) LIMIT 1""")))   # lô đang tải: nút "Dừng phần còn lại"


def _fmt_len(s):
    return "" if not s else f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _tg_text(r, who_asked):
    dur = f" · {_fmt_len(r['duration'])}" if r["duration"] else ""
    return (f"▶️ {who_asked} muốn lưu {site_vi(r['yt_id'])} ({KINDS.get(r['kind'], r['kind'])}){dur}\n{r['title'][:200]}\n"
            f"Kênh: {r['channel'] or '?'}\n{vid_url(r['yt_id'])}")


def _tg_ask(rid, why):
    def run():
        r = db.q1("SELECT y.*, COALESCE(u.display_name,u.username) who FROM yt_requests y LEFT JOIN users u ON u.id=y.user_id WHERE y.id=?", (rid,))
        if not r:
            return
        mid = notify.send_buttons(_tg_text(r, r["who"]) + (f"\n⚠️ {why}" if why else ""),
                                  [[("✅ Tải về", f"yt:{rid}:ok"), ("❌ Từ chối", f"yt:{rid}:no")]])
        if mid:
            db.x("UPDATE yt_requests SET tg_mid=? WHERE id=?", (mid, rid))
            _tg_listen()
        else:  # chưa cấu hình nút / gửi lỗi -> tin thường
            notify.send("requests", f"▶️ {r['who']} muốn lưu YouTube ({KINDS[r['kind']]}): {r['title'][:120]}")
    threading.Thread(target=run, daemon=True, name="yt-tg").start()


def _tg_done(r, text):
    if r and r["tg_mid"]:
        threading.Thread(target=notify.edit_message, args=(r["tg_mid"], f"{config.settings.site_name}: {text}"), daemon=True).start()


def _batch_decide(bid, ok_, who):
    b = db.q1("SELECT * FROM yt_batches WHERE id=?", (bid,))
    if not b:
        return "Yêu cầu không còn"
    ids = [r["id"] for r in db.q("SELECT id FROM yt_requests WHERE batch_id=? AND status='pending'", (bid,))]
    if not ids:
        return "Đã xử lý trước đó"
    n = decide(ids, "approve" if ok_ else "reject", who)
    db.audit("yt_" + ("approve" if ok_ else "reject"), None, {"batch": bid, "ids": ids, "by": who})
    if b["tg_mid"]:
        text = (f"✅ Đã duyệt ({who}) – đang tải {n} video" if ok_ else f"❌ Đã từ chối ({who})") + f" của danh sách phát: {b['title'][:150]}"
        # đã duyệt: giữ 1 nút dừng phần còn lại (lỡ chọn nhầm danh sách)
        btn = [[("⏹ Dừng phần còn lại", f"yt:b{bid}:stop")]] if ok_ and n else None
        threading.Thread(target=notify.edit_message, args=(b["tg_mid"], f"{config.settings.site_name}: {text}", btn), daemon=True).start()
    return (f"Đã duyệt – tải {n} video" if ok_ else f"Đã từ chối {n} video") if n else "Không đổi được"


def batch_counts(bid):
    return {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM yt_requests WHERE batch_id=? GROUP BY status", (bid,))}


def batch_stop(bid, who):
    """Dừng phần chưa tải của một lô (chờ duyệt / chờ tải / đang tải). Video đã tải xong giữ nguyên."""
    b = db.q1("SELECT * FROM yt_batches WHERE id=?", (bid,))
    if not b:
        return 0
    n = db.x("""UPDATE yt_requests SET status='rejected', error=?, decided_by=?, updated_at=?
                WHERE batch_id=? AND status IN ('pending','approved','downloading')""",
             (f"Dừng cả danh sách ({who})", who, db.now(), bid)).rowcount
    if n:
        db.x("UPDATE yt_batches SET stopped_by=?, done_at=? WHERE id=?", (who, db.now(), bid))
        export_queue()   # runner thấy việc không còn trong hàng -> dừng video đang tải
        db.audit("yt_batch_stop", None, {"batch": bid, "n": n, "by": who})
        c = batch_counts(bid)
        _tg_done(b, f"⏹ Đã dừng ({who}) danh sách phát: {b['title'][:150]} – đã tải {c.get('ready', 0)}, bỏ {n} video")
    return n


def batches_tick():
    """Lô đã duyệt mà hết việc (tải xong / lỗi) -> báo Telegram 1 lần."""
    for b in db.q("""SELECT * FROM yt_batches WHERE done_at IS NULL AND EXISTS (SELECT 1 FROM yt_requests r WHERE r.batch_id=yt_batches.id
                     AND r.status IN ('ready','error')) AND NOT EXISTS (SELECT 1 FROM yt_requests r WHERE r.batch_id=yt_batches.id
                     AND r.status IN ('pending','approved','downloading','importing'))"""):
        db.x("UPDATE yt_batches SET done_at=? WHERE id=?", (db.now(), b["id"]))
        c = batch_counts(b["id"])
        msg = f"📚 Xong danh sách phát: {b['title'][:150]} – đã tải {c.get('ready', 0)} video" + (f", lỗi {c['error']}" if c.get("error") else "")
        _tg_done(b, msg)
        notify.send("requests", msg)


def _tg_decide(arg, who):
    rid, _, ok_ = arg.partition(":")
    if rid.startswith("b") and rid[1:].isdigit():   # cả danh sách phát
        if ok_ == "stop":
            n = batch_stop(int(rid[1:]), who)
            return f"Đã dừng {n} video chưa tải" if n else "Không còn video nào đang chờ tải"
        return _batch_decide(int(rid[1:]), ok_ == "ok", who)
    if not rid.isdigit():
        return "Không hợp lệ"
    r = db.q1("SELECT * FROM yt_requests WHERE id=?", (int(rid),))
    if not r:
        return "Yêu cầu không còn"
    if r["status"] != "pending":
        return "Đã xử lý trước đó: " + STATUS_VI.get(r["status"], r["status"])
    n = decide([int(rid)], "approve" if ok_ == "ok" else "reject", who)
    if n:
        db.audit("yt_" + ("approve" if ok_ == "ok" else "reject"), None, {"ids": [int(rid)], "by": who})
    return ("Đã duyệt – đang tải" if ok_ == "ok" else "Đã từ chối") if n else "Không đổi được"


def yt_dir():
    d = os.path.join(config.settings.data_dir, "import", "yt")
    os.makedirs(d, exist_ok=True)
    return d


def _write_json(path, data):
    # tệp tạm riêng mỗi luồng: scheduler (luồng phụ) và handler quản trị (vòng sự kiện) có thể ghi cùng lúc (gói ổn định 2)
    tmp = f"{path}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def export_queue():
    """Việc đã duyệt/đang tải -> queue.json cho runner (chỉ dữ liệu, runner kiểm tra lại)."""
    # runner lấy theo thứ tự này: video lưu riêng lẻ trước, video thuộc lô (danh sách phát / cả kênh) sau
    from . import yt_series
    jobs = []
    for r in db.q("SELECT id, yt_id, kind, decided_at, alt_id, series_ep FROM yt_requests WHERE status IN ('approved','downloading') "
                  "ORDER BY batch_id IS NOT NULL, decided_at, id"):
        j = {"id": r["id"], "yt_id": r["yt_id"], "kind": r["kind"], "gen": r["decided_at"] or 0}
        if r["alt_id"]:
            j["alt"] = r["alt_id"]
        if r["series_ep"]:
            sr = yt_series.job_target(r["series_ep"])
            if not sr:
                continue
            j["series"] = sr
        jobs.append(j)
    if transport() == "api":
        _export_jobs(jobs)
        jobs = []   # runner kiểu file (nếu còn chạy) thấy hàng rỗng -> không tải trùng
    _write_json(os.path.join(yt_dir(), "queue.json"), {"jobs": jobs, "at": db.now()})


# ---------- trao đổi với worker qua API (GĐ B, docs/ha-plan.md) ----------
# HGVM_YT_TRANSPORT=file (mặc định, như cũ: queue.json/state.json) | api (hàng đợi jobs, worker kéo việc qua /api/worker).
YT_JOB = "yt.fetch"


def transport():
    return "api" if os.environ.get("HGVM_YT_TRANSPORT", "file").strip().lower() == "api" else "file"


def _export_jobs(jobs):
    """Việc đã duyệt -> bảng jobs (mỗi lần duyệt = gen riêng); việc không còn trong danh sách -> huỷ."""
    from . import worker_api
    keep = set()
    for j in jobs:
        key = f"yt:{j['id']}:{j['gen']}"
        keep.add(key)
        worker_api.enqueue(YT_JOB, j, needs=["yt"], dedupe_key=key, max_attempts=1)
    for r in db.q("SELECT id, dedupe_key FROM jobs WHERE kind=? AND status IN ('queued','running')", (YT_JOB,)):
        if r["dedupe_key"] not in keep:
            worker_api.cancel(r["id"], "yêu cầu không còn được duyệt")


def _api_state():
    """Trạng thái việc từ bảng jobs theo đúng dạng state.json của runner kiểu file (tick() dùng chung)."""
    # Gói ổn định 2 (06/12/2026): trước đây đọc + giải JSON MỌI việc yt.fetch (1.535 dòng, đa số 'queued' hoặc 'done' từ lâu)
    # mỗi phút. tick() chỉ dùng kết quả của yêu cầu đang approved/downloading (vòng chính) và importing (quét lại) – việc
    # 'queued' bị bỏ qua (không có trạng thái) -> chỉ đọc việc running/done/failed của đúng các yêu cầu đó. Kết quả với các
    # yêu cầu này GIỐNG HỆT bản cũ (cùng ORDER BY id: việc mới hơn đè việc cũ).
    out = {}
    for r in db.q("""SELECT * FROM jobs WHERE kind=? AND status IN ('running','done','failed')
                     AND CAST(json_extract(payload, '$.id') AS INTEGER) IN
                         (SELECT id FROM yt_requests WHERE status IN ('approved','downloading','importing'))
                     ORDER BY id""", (YT_JOB,)):
        try:
            p = json.loads(r["payload"] or "{}")
            res = json.loads(r["result"] or "{}") if r["result"] else {}
            prog = json.loads(r["progress"] or "null") if r["progress"] else None
        except ValueError:
            continue
        st = {"running": "downloading", "done": "done", "failed": "error"}.get(r["status"])
        if not st or "id" not in p:
            continue
        js = {"gen": p.get("gen", 0), "status": st, "error": r["error"]}
        if st == "downloading":
            js["progress"] = (prog or {}).get("pct") if isinstance(prog, dict) else None
        if st == "done":
            js["path"] = res.get("path")
        out[str(p["id"])] = js
    return out


def ext_id(yt_id):
    return ("fb-" if is_fb(yt_id) else "yt-") + yt_id


def _available(yt_id):
    r = db.q1("SELECT id FROM titles WHERE kind='movie' AND ext_id=? AND status IN ('active','review')", (ext_id(yt_id),))
    if r:
        return r["id"]
    from . import yt_series   # video đã gom thành tập phim bộ -> coi như đã có (mở bộ phim)
    return yt_series.title_of_vid(yt_id)


# ---------- nhận diện nhạc AI (theo chữ: tên, kênh, mô tả) ----------
# Ưu tiên ca sĩ thể hiện thật: bài có dấu hiệu AI xếp cuối + gắn nhãn. Chỉ bắt cụm rõ nghĩa vì "ai" trong tiếng Việt
# còn là "người nào" (Ai Lên Xứ Hoa Đào); chữ "AI" viết hoa đứng riêng chỉ tính khi câu không viết hoa toàn bộ.
RE_AI = re.compile(r"suno|\budio\b|riffusion|mureka|tr[ií] tu[eệ] nh[aâ]n t[aạ]o|nh[aạ]c ai\b|nhacai\b|sunoai|"
                   r"\bai[ -]?(?:cover|music|song|voice|generated|vocal|singer|version|remix)\b|"
                   r"\b(?:cover|gi[oọ]ng|ca s[iĩ]|y[eế]u t[oố]|t[aạ]o b[oở]i|b[aả]n|phi[eê]n b[aả]n|tr[iì]nh b[aà]y)\s+(?:b[aằ]ng\s+)?ai\b|"
                   r"made (?:with|by) ai|#ai\b|\(ai\)|\[ai\]", re.I)
RE_AI_CAPS = re.compile(r"(?<![A-Za-zÀ-ỹ])AI(?![A-Za-zÀ-ỹ])")
RE_OFFICIAL = re.compile(r" - topic$|\bvevo\b|\bofficial\b|ch[ií]nh th[uứ]c", re.I)


def ai_reason(*texts):
    """Lý do nghi là nhạc AI (chuỗi ngắn) hoặc None."""
    for t in texts:
        if not t:
            continue
        m = RE_AI.search(t)
        if m:
            return m.group(0).strip()
        letters = [c for c in t if c.isalpha()]
        upper = sum(c.isupper() for c in letters)
        if letters and upper / len(letters) < 0.6 and RE_AI_CAPS.search(t):
            return "AI"
    return None


def rank(items):
    """Ca sĩ thật trước: kênh chính thức/xác minh -> bình thường -> kênh có đăng nhạc AI -> bài AI."""
    ai_channels = {it["channel"] for it in items if it.get("ai") and it.get("channel")}
    for i, it in enumerate(items):
        if not it.get("ai") and it.get("channel") in ai_channels:
            it["ai_channel"] = True
        tier = 3 if it.get("ai") else 2 if it.get("ai_channel") else 0 if it.get("official") else 1
        it["_k"] = (tier, i)
    items.sort(key=lambda x: x.pop("_k"))
    return items


# ---------- tìm trên YouTube (yt-dlp, không tải) ----------
def _thumb(vid):
    return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"


def _norm(e):
    vid = e.get("id")
    if not vid or not RE_ID.match(vid):
        return None
    if e.get("ie_key") not in (None, "Youtube") or e.get("_type") == "playlist":
        return None
    dur = e.get("duration")
    ch = e.get("channel") or e.get("uploader")
    return {"yt_id": vid, "title": (e.get("title") or "").strip()[:200], "channel": ch,
            "ai": ai_reason(e.get("title"), ch, (e.get("description") or "")[:500]),
            "official": bool(e.get("channel_is_verified")) or bool(ch and RE_OFFICIAL.search(ch)),
            "duration": int(dur) if dur else None, "views": e.get("view_count"), "thumb": _thumb(vid),
            "live": e.get("live_status") in ("is_live", "is_upcoming") or bool(e.get("is_live"))}

RE_FB_STAT = re.compile(r"^[\d.,]+\s*[KMB]?\s*(views|reactions|comments|shares|plays|lượt xem|lượt thích|cảm xúc|bình luận|lượt chia sẻ)\b", re.I)
RE_FB_PART = re.compile(r"^(mùa|phần|season|tập|tap|ep|part)\s*\d", re.I)


def fb_title(title, desc="", uploader=""):
    """Tiêu đề video Facebook gọn: bỏ "1.2M views · 7.6K reactions |", tên trang, hashtag;
    "Mùa 1 - Mùa 3 | Tên" -> "Tên (Mùa 1-3)". Facebook ghép cả mô tả vào tiêu đề nên ưu tiên dòng đầu mô tả."""
    first = (desc or "").strip().split("\n")[0].strip()
    t = (title or "").strip()
    base = first if first and first.lower() not in ("", "facebook") else t.split("\n")[0]
    segs = [s.strip() for s in re.split(r"\s+\|\s+", base)]
    segs = [s for s in segs if s and not RE_FB_STAT.match(re.sub(r"^.*?·\s*", "", s) if "·" in s else s)
            and not RE_FB_STAT.match(s) and s != (uploader or "").strip()]
    segs = [re.sub(r"^(\s*[\[(【]\s*(\d{1,2}\s*\+|full|hd|4k|vietsub|thuyết minh|review)\s*[\])】])+\s*", "", s, flags=re.I) or s
            for s in segs]   # bỏ nhãn đầu "[16+]", "[FULL]"… để nhận "Mùa 7 - Mùa 9"
    parts = [s for s in segs if RE_FB_PART.match(s) and len(s) <= 40]
    main = [s for s in segs if s not in parts]
    name = max(main, key=len) if main else (parts.pop(0) if parts else "")
    name = re.sub(r"(^|\s)#\S+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" -–|·")
    for p in parts:
        p = re.sub(r"(mùa|phần|season|tập|tap|ep|part)\s*(\d+)\s*[-–]\s*(?:\1\s*)?(\d+)", r"\1 \2-\3", p, flags=re.I)
        name += f" ({p})"
    if not name or name.lower().startswith(("video by", "reel by", "facebook")):
        name = name if name and not name.lower().startswith(("video by", "reel by")) else (uploader and f"Video của {uploader}") or "Video Facebook"
    return name[:200]


def fb_info(url):
    """Một video Facebook công khai (video, reel, fb.watch) -> mục giống kết quả tìm YouTube."""
    import yt_dlp
    if not re.match(r"https?://", url):
        url = "https://" + url
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 20}
    with yt_dlp.YoutubeDL(opts) as y:
        e = y.extract_info(url, download=False)
    if e.get("_type") == "playlist" or not RE_FB_ID.match(str(e.get("id") or "")):
        raise ApiError(400, "Link này không phải một video Facebook (trang/nhóm/danh sách chưa hỗ trợ – dán link từng video)")
    dur = e.get("duration")
    ch = e.get("uploader") or e.get("channel")
    title = fb_title(e.get("title"), e.get("description"), ch)
    return {"yt_id": str(e["id"]), "site": "fb", "title": title[:200], "channel": ch, "ai": None, "official": False,
            "duration": int(dur) if dur else None, "views": e.get("view_count"), "thumb": e.get("thumbnail"),
            "live": bool(e.get("is_live")) or e.get("live_status") in ("is_live", "is_upcoming")}


def _search(q, n=20):
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
            "socket_timeout": 15, "noplaylist": True}
    m = RE_URL_ID.search(q)
    with yt_dlp.YoutubeDL(opts) as y:
        if m:
            vid = m.group(1)
            e = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False, process=False)
            e = {**e, "id": vid, "ie_key": "Youtube"}
            return [x for x in [_norm(e)] if x]
        info = y.extract_info(f"ytsearch{n}:{q}", download=False)
    return [x for x in (_norm(e) for e in (info.get("entries") or [])) if x]


@route()
async def search(request):
    user = request.state.user
    q = (request.query_params.get("q") or "").strip()[:200]
    if not q:
        return ok({"items": []})
    rate_limit(f"yt-search:{user['id']}", 30, 60)
    if RE_FB_URL.search(q):   # dán link video Facebook (01/12/2026): đọc 1 video, lưu như video YouTube
        try:
            it = await run_in_threadpool(fb_info, RE_FB_URL.search(q).group(0))
        except ApiError:
            raise
        except Exception as e:  # noqa
            log.warning("link Facebook %s lỗi: %s", q[:120], str(e)[:300])
            raise ApiError(502, "Không đọc được video Facebook này (video riêng tư, trong nhóm kín, hoặc link không phải video)")
        return ok({"items": _mark([it]), "site": "fb"})
    pm = RE_URL_LIST.search(q)
    if pm and RE_PLAYLIST.match(pm.group(1)) and not RE_URL_ID.search(q):
        # dán link danh sách phát / album (vd. music.youtube.com/playlist?list=OLAK…): hiện các video trong đó + nút lưu cả danh sách
        pid = pm.group(1)
        try:
            info = await run_in_threadpool(_playlist_info, pid)
        except Exception as e:  # noqa
            log.warning("danh sách phát %s lỗi: %s", pid, e)
            raise ApiError(502, "Không lấy được danh sách phát này (riêng tư hoặc không tồn tại?)")
        name = _pl_channel(info)
        items = _mark(_videos_of(info, name))
        return ok({"items": items, "playlist": {"id": pid, "title": info.get("title") or "Danh sách phát", "channel": name,
                                                "count": len(items)}})
    try:
        items = await run_in_threadpool(_search, q)
    except Exception as e:  # noqa – yt-dlp ném nhiều loại lỗi
        log.warning("tìm YouTube lỗi: %s", e)
        raise ApiError(502, "Không tìm được trên YouTube lúc này, thử lại sau")
    mine = {r["yt_id"]: r["status"] for r in db.q("SELECT yt_id, status FROM yt_requests WHERE status IN (%s)" % ",".join("?" * len(ACTIVE)), ACTIVE)}
    for it in items:
        it["available"] = _available(it["yt_id"])
        it["requested"] = mine.get(it["yt_id"])
        it["too_long"] = too_long(it["duration"])
        it["long"] = bool(it["duration"] and it["duration"] > MAX_DURATION)
    return ok({"items": rank(items)})


# ---------- toàn bộ video của một kênh (kênh của video đã tải) ----------
CHANNEL_TTL = 30 * 60          # quá hạn này: vẫn trả bản cũ ngay, làm mới ở nền
CHANNEL_STALE = 7 * 86400      # cũ hơn nữa mới bắt chờ tải lại
PREWARM_AGE = 3 * 3600         # kênh của video đã tải: tự làm mới ở nền khi cũ hơn mức này
# Làm nóng kênh khi khởi động lạnh (05/12/2026): 59 kênh x 3 tab yt-dlp cùng lúc trong tiến trình web giành GIL -> vòng
# xử lý uvicorn treo nhiều phút. Hoãn sau khởi động + giới hạn số kênh làm mới song song (mỗi lượt scheduler 60 s).
PREWARM_DELAY = int(os.environ.get("HGVM_YT_PREWARM_DELAY", "240"))      # giây sau khi nạp mô-đun
PREWARM_PARALLEL = int(os.environ.get("HGVM_YT_PREWARM_PARALLEL", "2"))  # số kênh làm nóng cùng lúc (0 = tắt prewarm)
_LOADED_AT = time.time()
CHANNEL_MAX = 5000     # đọc tới ngần này video của kênh (trước 500: kênh lớn bị cắt)
_chan_cache = {}   # "c:<kênh>" | "p:<danh sách phát>" -> (thời điểm, dữ liệu); có bản trên đĩa (cache/yt-chan)
_refreshing = set()
RE_PLAYLIST = re.compile(r"^(PL|OL|UU|FL|RD)[\w-]{8,64}$")
_chan_lock = threading.Lock()


def _channel_id(name):
    """Tên kênh (titles.channel) -> mã kênh UC…, dò từ một video đã tải của kênh; nhớ trong settings."""
    ids = db.get_setting("yt_channel_ids") or {}
    if ids.get(name):
        return ids[name]
    import yt_dlp
    for r in db.q("SELECT ext_id FROM titles WHERE channel=? AND ext_id LIKE 'yt-%' ORDER BY added_at DESC LIMIT 3", (name,)):
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 15}) as y:
                e = y.extract_info("https://www.youtube.com/watch?v=" + r["ext_id"][3:], download=False, process=False)
        except Exception as e:  # noqa
            log.warning("dò kênh %s: %s", name, str(e)[:200])
            continue
        cid = e.get("channel_id")
        if cid and re.match(r"^UC[\w-]{20,}$", cid):
            ids[name] = cid
            db.set_setting("yt_channel_ids", ids)
            return cid
    return None


def _flat(url, limit=CHANNEL_MAX):
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
                           "socket_timeout": 15, "playlistend": limit}) as y:
        return y.extract_info(url, download=False) or {}


def _videos_of(info, name):
    out = []
    for e in info.get("entries") or []:
        t = (e.get("title") or "").strip()
        if not t or t in ("[Private video]", "[Deleted video]") or e.get("availability") in ("private", "needs_auth", "subscriber_only"):
            continue   # video riêng tư / đã xoá / chỉ hội viên: không phát được
        it = _norm({**e, "channel": e.get("channel") or name})
        if it:
            it["official"] = False
            out.append(it)
    return out


def _cache_file(key):
    import hashlib
    d = os.path.join(config.settings.cache_dir, "yt-chan")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, hashlib.sha1(key.encode()).hexdigest() + ".json")


def _cache_get(key):
    with _chan_lock:
        c = _chan_cache.get(key)
    if c:
        return c
    try:   # sau khi khởi động lại: đọc bản đã lưu trên đĩa
        with open(_cache_file(key)) as fh:
            d = json.load(fh)
        c = (d["t"], d["v"])
        with _chan_lock:
            _chan_cache.setdefault(key, c)
        return c
    except Exception:  # noqa
        return None


def _cache_put(key, v):
    now = time.time()
    with _chan_lock:
        _chan_cache[key] = (now, v)
        for k in [k for k, (t, _) in _chan_cache.items() if now - t > CHANNEL_STALE]:
            _chan_cache.pop(k, None)
    try:
        p = _cache_file(key)
        with open(p + ".tmp", "w") as fh:
            json.dump({"t": now, "v": v}, fh, default=str)
        os.replace(p + ".tmp", p)
    except Exception as e:  # noqa
        log.info("lưu cache %s: %s", key, e)


def _refresh_bg(key, fn):
    """Làm mới ở nền (mỗi khoá chỉ một luồng)."""
    with _chan_lock:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def run():
        try:
            _cache_put(key, fn())
        except Exception as e:  # noqa
            log.info("làm mới %s lỗi: %s", key, str(e)[:200])
        finally:
            with _chan_lock:
                _refreshing.discard(key)
    threading.Thread(target=run, daemon=True, name="yt-refresh").start()


def _playlist_info(pid):
    # khoá "pl:" (không dùng lại bản "p:" cũ chỉ đọc 500 video đầu)
    return _cached("pl:" + pid, lambda: _flat(f"https://www.youtube.com/playlist?list={pid}", PLAYLIST_MAX))


def _cached(key, fn):
    """Mới (< 30 phút): trả luôn. Cũ (< 7 ngày): trả luôn bản cũ + làm mới ở nền. Không có: chờ tải."""
    c = _cache_get(key)
    if c:
        age = time.time() - c[0]
        if age < CHANNEL_TTL:
            return c[1]
        if age < CHANNEL_STALE:
            _refresh_bg(key, fn)
            return c[1]
    v = fn()
    _cache_put(key, v)
    return v


def prewarm():
    """Giữ sẵn trang kênh của các kênh có video đã tải (ít kênh) – mở trang kênh không phải chờ YouTube."""
    if PREWARM_PARALLEL <= 0 or time.time() - _LOADED_AT < PREWARM_DELAY:
        return
    with _chan_lock:
        room = PREWARM_PARALLEL - sum(1 for k in _refreshing if k.startswith("c:"))
    if room <= 0:
        return
    ids = db.get_setting("yt_channel_ids") or {}
    for r in db.q("SELECT DISTINCT channel FROM titles WHERE ext_id LIKE 'yt-%' AND channel IS NOT NULL"):
        cid = ids.get(r["channel"])
        if not cid:
            continue
        c = _cache_get("c:" + cid)
        if (not c or time.time() - c[0] > PREWARM_AGE) and ("c:" + cid) not in _refreshing:
            _refresh_bg("c:" + cid, _channel_loader(cid, r["channel"]))
            room -= 1
            if room <= 0:
                return


def _playlist_counts(pls):
    """Số video (+ ảnh nếu thiếu) của từng danh sách phát – trang kênh không trả; đọc song song phần đầu mỗi danh sách."""
    import yt_dlp
    from concurrent.futures import ThreadPoolExecutor

    def one(p):
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
                                   "socket_timeout": 15, "playlistend": 1}) as y:
                info = y.extract_info(f"https://www.youtube.com/playlist?list={p['id']}", download=False, process=False) or {}
                p["count"] = p.get("count") or info.get("playlist_count")
                if not p.get("thumb"):   # khoá học không kèm ảnh -> ảnh video đầu tiên
                    first = next(iter(info.get("entries") or []), None) or {}
                    if RE_ID.match(first.get("id") or ""):
                        p["thumb"] = _thumb(first["id"])
        except Exception:  # noqa
            pass
    if pls:
        with ThreadPoolExecutor(12) as ex:
            list(ex.map(one, pls))


def _channel_data(cid, name):
    """-> {info, items (mới nhất trước), playlists} của kênh – giống trang kênh trên YouTube."""
    return _cached("c:" + cid, _channel_loader(cid, name))


def _channel_loader(cid, name):
    def tab(t):
        try:
            return _flat(f"https://www.youtube.com/channel/{cid}/{t}", 200).get("entries") or []
        except Exception as e:  # noqa – kênh không có tab này
            log.info("%s của %s: %s", t, name, str(e)[:200])
            return []

    def load():
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(3) as ex:   # video, danh sách phát, khoá học: tải song song
            fv = ex.submit(_flat, f"https://www.youtube.com/channel/{cid}/videos")
            fp, fc = ex.submit(tab, "playlists"), ex.submit(tab, "courses")
            v, tabs = fv.result(), {"playlist": fp.result(), "course": fc.result()}
        thumbs = v.get("thumbnails") or []
        wide = [t for t in thumbs if t.get("width") and t.get("height") and t["width"] > 2 * t["height"]]
        square = [t for t in thumbs if t.get("width") and t.get("width") == t.get("height")]
        banner = min(wide, key=lambda t: abs(t["width"] - 1280))["url"] if wide else None
        avatar = max(square, key=lambda t: t["width"])["url"] if square else None
        pls, seen = [], set()
        # "Danh sách phát" + "Khoá học" (YouTube coi khoá học cũng là danh sách phát)
        for typ, entries in tabs.items():
            for e in entries:
                pid = e.get("id") or ""
                if not RE_PLAYLIST.match(pid) or pid in seen:
                    continue
                seen.add(pid)
                th = (e.get("thumbnails") or [{}])[-1].get("url")
                pls.append({"id": pid, "title": (e.get("title") or "").strip()[:200], "thumb": th,
                            "count": e.get("playlist_count"), "type": typ})
        _playlist_counts([p for p in pls if not p["count"] or not p["thumb"]][:24])
        return {"info": {"name": v.get("channel") or name, "handle": v.get("uploader_id"),
                         "followers": v.get("channel_follower_count"), "avatar": avatar, "banner": banner,
                         "url": f"https://www.youtube.com/channel/{cid}"},
                "items": _videos_of(v, name), "playlists": pls}
    return load


# lỗi tải vĩnh viễn (tải lại cũng không được): chặn theo quốc gia / bản quyền, video riêng tư hoặc đã bị gỡ
RE_BLOCKED = re.compile(r"legal complaint|claimed content|copyright|not available in your country|blocked it in your country|"
                        r"has been removed|Private video|account associated with this video has been terminated", re.I)
SKIP_VI = {"deleted": "Đã xoá (tải nhầm)", "blocked": "Bị chặn ở Việt Nam"}


def skip_add(yt_id, reason, title=None, detail=None):
    db.x("INSERT OR REPLACE INTO yt_skip(yt_id, reason, title, detail, at) VALUES(?,?,?,?,?)",
         (yt_id, reason, (title or "")[:200] or None, (detail or "")[:300] or None, db.now()))


def skip_map():
    return {r["yt_id"]: r["reason"] for r in db.q("SELECT yt_id, reason FROM yt_skip")}


def _mark(items):
    mine = {r["yt_id"]: r["status"] for r in db.q("SELECT yt_id, status FROM yt_requests WHERE status IN (%s)" % ",".join("?" * len(ACTIVE)), ACTIVE)}
    skip = skip_map()
    ids = [ext_id(it["yt_id"]) for it in items]
    avail = {}
    for i in range(0, len(ids), 500):   # một truy vấn cho cả nhóm (kênh có thể vài nghìn video)
        part = ids[i:i + 500]
        for r in db.q("SELECT id, ext_id FROM titles WHERE kind='movie' AND status IN ('active','review') AND ext_id IN (%s)"
                      % ",".join("?" * len(part)), part):
            avail[r["ext_id"][3:]] = r["id"]
    from . import yt_series
    sers = yt_series.titles_of_vids([it["yt_id"] for it in items if it["yt_id"] not in avail])
    avail.update(sers)
    return [dict(it, available=avail.get(it["yt_id"]), series=it["yt_id"] in sers, requested=mine.get(it["yt_id"]),
                 skip=skip.get(it["yt_id"]), skip_vi=SKIP_VI.get(skip.get(it["yt_id"])),
                 too_long=too_long(it["duration"]), long=bool(it["duration"] and it["duration"] > MAX_DURATION)) for it in items]


def _pl_channel(info):
    """Tên kênh của danh sách phát; album YouTube Music không ghi kênh -> lấy theo video đầu."""
    n = info.get("channel") or info.get("uploader")
    if not n:
        n = next((e.get("channel") or e.get("uploader") for e in info.get("entries") or [] if e.get("channel") or e.get("uploader")), None)
    return (n or "").removesuffix(" - Topic") or "YouTube"


def _known_channel(request, allow_empty=False):
    name = (request.query_params.get("channel") or "").strip()
    if allow_empty and not name:
        return ""   # danh sách phát mở từ link dán vào: kênh lấy theo danh sách
    if not name or not db.q1("SELECT 1 FROM titles WHERE channel=? AND ext_id LIKE 'yt-%'", (name,)):
        raise ApiError(404, "Không có kênh này trong các video đã tải")
    return name


@route()
async def channel(request):
    """Trang kênh (kênh của video đã tải): thông tin kênh, toàn bộ video (mới nhất trước), danh sách phát."""
    user = request.state.user
    name = _known_channel(request)
    rate_limit(f"yt-chan:{user['id']}", 30, 60)
    try:
        cid = await run_in_threadpool(_channel_id, name)
        if not cid:
            raise ApiError(502, "Không tìm được kênh trên YouTube lúc này")
        d = await run_in_threadpool(_channel_data, cid, name)
    except ApiError:
        raise
    except Exception as e:  # noqa
        log.warning("kênh %s lỗi: %s", name, e)
        raise ApiError(502, "Không lấy được video của kênh lúc này, thử lại sau")
    return ok({"items": _mark(d["items"]), "playlists": d["playlists"], "info": d["info"], "channel": name, "url": d["info"]["url"]})


@route()
async def playlist(request):
    """Video trong một danh sách phát của kênh đã có video tải về."""
    user = request.state.user
    name = _known_channel(request, allow_empty=True)
    pid = (request.query_params.get("id") or "").strip()
    if not RE_PLAYLIST.match(pid):
        raise ApiError(400, "Danh sách phát không hợp lệ")
    rate_limit(f"yt-chan:{user['id']}", 30, 60)
    try:
        info = await run_in_threadpool(_playlist_info, pid)
    except Exception as e:  # noqa
        log.warning("danh sách phát %s lỗi: %s", pid, e)
        raise ApiError(502, "Không lấy được danh sách phát lúc này, thử lại sau")
    name = name or _pl_channel(info)
    return ok({"title": info.get("title"), "items": _mark(_videos_of(info, name)), "channel": name})


# ---------- yêu cầu của thành viên ----------
def _row(r):
    d = dict(r)
    d["url"] = vid_url(d["yt_id"])
    if d.get("alt_id"):
        d["alt_url"] = vid_url(d["alt_id"])
        d["alt_site"] = "fb" if is_fb(d["alt_id"]) else "yt"
    d["can_alt"] = d["status"] in ("error", "rejected")
    d["status_vi"] = STATUS_VI.get(d["status"], d["status"])
    d["thumb"] = d.get("thumb") if is_fb(d["yt_id"]) else _thumb(d["yt_id"])
    d["site"] = "fb" if is_fb(d["yt_id"]) else "yt"
    d["kind_vi"] = KINDS.get(d["kind"], d["kind"])
    d["ai"] = ai_reason(d["title"], d.get("channel"), d.get("note"))
    return d


@route()
async def my_requests(request):
    user = request.state.user
    # video lẻ; video thuộc lô (lưu cả danh sách) gộp thành 1 dòng/lô ở "batches" (trừ video lỗi)
    rs = db.q("""SELECT * FROM yt_requests WHERE user_id=? AND (batch_id IS NULL OR status='error')
                 ORDER BY created_at DESC LIMIT 200""", (user["id"],))
    bs = [dict(b, counts=batch_counts(b["id"]), kind_vi=KINDS.get(b["kind"], b["kind"])) for b in db.q(
        "SELECT * FROM yt_batches WHERE user_id=? AND (done_at IS NULL OR done_at > ?) ORDER BY id DESC LIMIT 20",
        (user["id"], db.now() - 3 * 86400))]
    return ok({"items": [_row(r) for r in rs], "batches": bs})


@route()
async def create(request):
    user = request.state.user
    d = await body(request)
    vid = (d.get("yt_id") or "").strip()
    kind = d.get("kind")
    if not vid_ok(vid) or kind not in KINDS:
        raise ApiError(400, "Video không hợp lệ")
    title = (d.get("title") or "").strip()[:200] or vid
    kind = kind_for(kind, title)
    dur = d.get("duration")
    try:
        dur = int(dur) if dur else None
    except (TypeError, ValueError):
        dur = None
    if too_long(dur, kind):
        raise ApiError(400, "Video dài quá 24 giờ – không nhận" if kind == "video" else "Video dài quá 4 giờ – mục Video mới nhận video dài (tới 24 giờ)")
    if d.get("live"):
        raise ApiError(400, "Không nhận video đang phát trực tiếp")
    tid = _available(vid)
    if tid:
        raise ApiError(400, "Video này đã có trên web")
    if db.q1("SELECT 1 FROM yt_skip WHERE yt_id=? AND reason='blocked'", (vid,)):
        raise ApiError(400, "YouTube chặn video này ở Việt Nam (bản quyền) – không tải được")
    if db.q1("SELECT 1 FROM yt_requests WHERE yt_id=? AND status IN (%s)" % ",".join("?" * len(ACTIVE)), (vid, *ACTIVE)):
        raise ApiError(400, "Video này đã được yêu cầu, đang chờ xử lý")
    if db.q1("SELECT COUNT(*) n FROM yt_requests WHERE user_id=? AND status='pending' AND batch_id IS NULL", (user["id"],))["n"] >= MAX_PENDING_PER_USER:
        raise ApiError(400, f"Bạn đang có {MAX_PENDING_PER_USER} yêu cầu chờ duyệt – đợi quản trị duyệt bớt")
    now = db.now()
    channel = (d.get("channel") or "")[:120] or None
    # "Lưu lại" = tải về máy chủ -> chỉ tải khi quản trị đồng ý (nút Telegram hoặc trang Quản trị).
    # Quản trị/biên tập tự bấm lưu (self_approve) thì coi như đã duyệt.
    ai = ai_reason(title, channel) or (d.get("ai") and str(d["ai"])[:40])
    auto = bool(d.get("self_approve") and user["role"] in ("admin", "editor"))
    thumb = d.get("thumb") if is_fb(vid) and isinstance(d.get("thumb"), str) and d["thumb"].startswith("https://") else None
    rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,note,status,decided_by,decided_at,created_at,updated_at,thumb)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
         (user["id"], kind, vid, title, channel, dur, (d.get("note") or "")[:300] or None,
          "approved" if auto else "pending", who_name(user) if auto else None, now if auto else None, now, now, (thumb or "")[:1000] or None))
    who = user["display_name"] or user["username"]
    if auto:
        export_queue()
        notify.send("requests", f"💾 {who} lưu {site_vi(vid)} ({KINDS[kind]}): {title[:120]} – đang tải")
    else:
        why = f"nghi nhạc AI ({ai})" if ai else None
        if notify.enabled("requests"):
            _tg_ask(rid.lastrowid, why)
    return ok({"auto": auto, "status": "approved" if auto else "pending"})


@route("editor")
async def admin_alt(request):
    """Dòng báo lỗi ở Quản trị: dán link thay thế (Facebook/YouTube) -> tải lại; nguồn chính lỗi thì runner tải nguồn này.
    Tập phim bộ: tải vào đúng số tập của bộ; video lẻ: lưu như video tải từ link đó."""
    from . import yt_series
    d = await body(request)
    r = db.q1("SELECT * FROM yt_requests WHERE id=?", (int(request.path_params["id"]),))
    if not r:
        raise ApiError(404, "Không có yêu cầu này")
    if r["status"] not in ("error", "rejected"):
        raise ApiError(400, "Chỉ dán link thay thế cho video tải lỗi / bị chặn")
    try:
        alt = await run_in_threadpool(yt_series._resolve, d.get("url"))
    except ApiError:
        raise
    except Exception as e:  # noqa – yt-dlp
        raise ApiError(502, f"Không đọc được link: {str(e)[:200]}")
    if not alt:
        raise ApiError(400, "Dán link video thay thế (Facebook hoặc YouTube)")
    if alt[0] == r["yt_id"]:
        raise ApiError(400, "Link thay thế trùng video đang lỗi")
    now = db.now()
    db.x("""UPDATE yt_requests SET alt_id=?, status='approved', error=NULL, decided_by=?, decided_at=?, updated_at=? WHERE id=?""",
         (alt[0], who_name(request.state.user), now, now, r["id"]))
    if r["series_ep"]:
        db.x("UPDATE yt_series_eps SET alt_vid=?, state='download', error=NULL, request_id=?, updated_at=? WHERE id=?",
             (alt[0], r["id"], now, r["series_ep"]))
    export_queue()
    db.audit("yt_alt", request.state.user["id"], {"id": r["id"], "alt": alt[0]})
    return ok({"alt": alt[0], "site": "fb" if is_fb(alt[0]) else "yt"})


def _free_gb():
    try:
        st = shutil.disk_usage(os.path.join(config.settings.roots["xpen240"], "Media"))
        return st.free / 1e9
    except (OSError, KeyError):
        return None


@route()
async def save_playlist(request):
    """Lưu cả danh sách phát: tạo yêu cầu cho video chưa có; 1 tin Telegram duyệt cả lô (quản trị tự lưu thì duyệt luôn)."""
    user = request.state.user
    d = await body(request)
    kind = d.get("kind")
    pid = (d.get("id") or "").strip()
    name = (d.get("channel") or "").strip()
    if kind not in KINDS or not RE_PLAYLIST.match(pid):
        raise ApiError(400, "Danh sách phát không hợp lệ")
    if name and not db.q1("SELECT 1 FROM titles WHERE channel=? AND ext_id LIKE 'yt-%'", (name,)):
        raise ApiError(404, "Không có kênh này trong các video đã tải")
    rate_limit(f"yt-batch:{user['id']}", 5, 600)
    try:
        info = await run_in_threadpool(_playlist_info, pid)
    except Exception as e:  # noqa
        log.warning("danh sách phát %s lỗi: %s", pid, e)
        raise ApiError(502, "Không lấy được danh sách phát lúc này, thử lại sau")
    name = name or _pl_channel(info)   # lưu từ link dán vào
    items = _mark(_videos_of(info, name))
    title = (info.get("title") or d.get("title") or pid)[:200]
    return ok(_save_batch(user, d, kind, items, pid, title, name, f"https://www.youtube.com/playlist?list={pid}", "Danh sách phát",
                          playlists=[(pid, title, info.get("entries") or [])]))


def _save_batch(user, d, kind, items, key, title, name, link, label, playlists=None):
    """Tạo 1 lô yêu cầu từ danh sách video (key: mã danh sách phát, hoặc "ch:<mã kênh>" khi lưu mọi danh sách của kênh).
    playlists [(mã, tên, mục gốc)]: lưu vào mục Video -> mỗi danh sách phát là 1 phim bộ (1 thư mục trên Xpen, tập = vị trí)."""
    pid = key
    todo_all = [it for it in items if not it["available"] and not it["requested"] and not it["live"] and not too_long(it["duration"], kind) and not it["skip"]]
    todo, remaining = todo_all[:MAX_BATCH], max(0, len(todo_all) - MAX_BATCH)
    series_ep, n_series, gaps = {}, 0, []
    if playlists and kind == "video" and not db.q1(
            "SELECT 1 FROM yt_batches b JOIN yt_requests r ON r.batch_id=b.id WHERE b.user_id=? AND b.playlist_id=? AND r.status='pending'",
            (user["id"], pid)):
        from . import yt_series
        want = {it["yt_id"] for it in todo}
        for p_id, p_title, entries in playlists:
            if not RE_PLAYLIST.match(p_id or ""):
                continue
            _, m, g = yt_series.plan_playlist(who_name(user), p_id, p_title, entries, [it for it in items if it["yt_id"] in want or it["available"] or it["skip"]])
            gaps += g
            for v, e in m.items():
                if v in series_ep:   # video nằm ở nhiều danh sách: thuộc danh sách đầu tiên, bỏ tập trùng
                    db.x("DELETE FROM yt_series_eps WHERE id=?", (e,))
                else:
                    series_ep[v] = e
            n_series += 1
    if not todo:
        if n_series:
            yt_series.gap_requests(user, gaps, name, title, None)
            return {"auto": True, "n": 0, "skipped": len(items), "remaining": 0, "total_sec": 0, "gb": 0, "series": n_series, "gaps": len(gaps)}
        raise ApiError(400, "Mọi video trong danh sách đã có trên web hoặc đang chờ tải")
    if db.q1("SELECT 1 FROM yt_batches b JOIN yt_requests r ON r.batch_id=b.id WHERE b.user_id=? AND b.playlist_id=? AND r.status='pending'",
             (user["id"], pid)):
        raise ApiError(400, "Danh sách này đang chờ quản trị duyệt")
    auto = bool(d.get("self_approve") and user["role"] in ("admin", "editor"))
    now = db.now()
    total = sum(it["duration"] or 0 for it in todo)
    free = _free_gb()
    if free and total / 60 * MB_PER_MIN / 1000 > free * 0.5:
        raise ApiError(400, f"Danh sách quá lớn so với chỗ trống trên Xpen240 (còn {free:.0f} GB)")
    if kind == "music" and sum(kind_for(kind, it["title"]) == "karaoke" for it in todo) * 2 > len(todo):
        kind = "karaoke"   # lô đa số là karaoke -> ghi lô là Karaoke (từng video vẫn xét riêng theo tên)
    bid = db.x("INSERT INTO yt_batches(user_id,playlist_id,title,channel,kind,n,total_sec,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (user["id"], pid, title, name, kind, len(todo), total, now)).lastrowid
    who = who_name(user)
    for it in todo:
        ep = series_ep.get(it["yt_id"])
        rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,note,status,decided_by,decided_at,created_at,updated_at,batch_id,series_ep)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
             (user["id"], "video" if ep else kind_for(kind, it["title"]), it["yt_id"], it["title"] or it["yt_id"], name, it["duration"], f"{label}: {title}"[:300],
              "approved" if auto else "pending", who if auto else None, now if auto else None, now, now, bid, ep)).lastrowid
        if ep:
            db.x("UPDATE yt_series_eps SET request_id=? WHERE id=?", (rid, ep))
    if gaps:
        from . import yt_series
        yt_series.gap_requests(user, gaps, name, title, bid)
    if series_ep:   # tập nằm ngoài lô này (quá MAX_BATCH) -> lần "Lưu tiếp" tạo lại
        db.x("DELETE FROM yt_series_eps WHERE state='download' AND request_id IS NULL AND id IN (%s)" % ",".join("?" * len(series_ep)), list(series_ep.values()))
    gb = total / 60 * MB_PER_MIN / 1000
    skipped = len(items) - len(todo) - remaining
    if auto:
        export_queue()
        notify.send("requests", f"📚 {who} lưu {label.lower()} ({KINDS[kind]}): {title[:120]} – {len(todo)} video, đang tải")
    elif notify.enabled("requests"):
        free = _free_gb()
        text = (f"📚 {who} muốn lưu {label.upper()} ({KINDS[kind]})\n{title}\nKênh: {name}\n"
                f"{len(todo)} video · tổng {_fmt_len(total)} · ước tính ~{(f'{gb:.1f}' if gb < 10 else f'{gb:.0f}')} GB"
                + (f" (Xpen240 còn trống {free / 1000:.1f} TB)" if free else "")
                + (f"\nBỏ qua {skipped} video đã có / đang chờ / đã xoá / bị chặn bản quyền" if skipped else "")
                + (f"\nDanh sách còn {remaining} video nữa – lưu tiếp ở đợt sau" if remaining else "")
                + f"\n{link}")

        def run():
            mid = notify.send_buttons(text, [[("✅ Tải cả danh sách", f"yt:b{bid}:ok"), ("❌ Từ chối", f"yt:b{bid}:no")]])
            if mid:
                db.x("UPDATE yt_batches SET tg_mid=? WHERE id=?", (mid, bid))
                _tg_listen()
        threading.Thread(target=run, daemon=True, name="yt-tg-batch").start()
    return {"auto": auto, "n": len(todo), "skipped": skipped, "remaining": remaining, "total_sec": total, "gb": round(gb, 1), "series": n_series,
            "gaps": len(gaps)}


@route()
async def save_channel_playlists(request):
    """Lưu MỌI danh sách phát của một kênh (kênh của video đã tải): gom video của các danh sách (bỏ trùng) thành 1 lô duyệt 1 lần."""
    user = request.state.user
    d = await body(request)
    kind = d.get("kind")
    if kind not in KINDS:
        raise ApiError(400, "Chọn mục lưu (Âm nhạc / Karaoke / Video)")
    name = _known_channel(request) if request.query_params.get("channel") else (d.get("channel") or "").strip()
    if not name or not db.q1("SELECT 1 FROM titles WHERE channel=? AND ext_id LIKE 'yt-%'", (name,)):
        raise ApiError(404, "Không có kênh này trong các video đã tải")
    rate_limit(f"yt-batch:{user['id']}", 5, 600)
    try:
        cid = await run_in_threadpool(_channel_id, name)
        if not cid:
            raise ApiError(502, "Không tìm được kênh trên YouTube lúc này")
        ch = await run_in_threadpool(_channel_data, cid, name)
        pls = ch["playlists"][:400]   # trước đây chỉ 60 -> kênh nhiều danh sách bấm "lưu tiếp" mãi không tới phần sau
        if not pls:
            raise ApiError(400, "Kênh này không có danh sách phát nào")
        from concurrent.futures import ThreadPoolExecutor

        def one(p):
            try:
                return _playlist_info(p["id"])
            except Exception as e:  # noqa – một danh sách lỗi thì bỏ qua, lấy các danh sách khác
                log.info("danh sách %s lỗi: %s", p["id"], str(e)[:200])
                return None
        from concurrent.futures import wait as fwait
        ex = ThreadPoolExecutor(6)
        futs = [ex.submit(one, p) for p in pls]
        # app chờ tối đa 40 s: quá 28 s thì lưu phần đã đọc xong; phần còn lại vẫn đọc tiếp ở nền (vào cache) -> bấm lại để lưu tiếp
        done, _ = await run_in_threadpool(fwait, futs, 28)
        ex.shutdown(wait=False)
        infos = [f.result() for f in futs if f in done]
        pl_infos = [(p["id"], p["title"], f.result()) for p, f in zip(pls, futs) if f in done and f.result()]
        unread = len(futs) - len(done)
    except ApiError:
        raise
    except Exception as e:  # noqa
        log.warning("danh sách phát của kênh %s lỗi: %s", name, e)
        raise ApiError(502, "Không lấy được danh sách phát của kênh lúc này, thử lại sau")
    seen, vids = set(), []
    for info in infos:
        for it in _videos_of(info or {}, name):
            if it["yt_id"] not in seen:
                seen.add(it["yt_id"])
                vids.append(it)
    if not vids:
        raise ApiError(502, "Các danh sách phát của kênh đang được đọc, bấm lại sau ít phút" if unread
                       else "Không đọc được video nào trong các danh sách phát của kênh")
    n_ok = sum(1 for i in infos if i)
    title = f"Kênh {name} ({n_ok} danh sách phát)"[:200]
    try:
        r = _save_batch(user, d, kind, _mark(vids), "ch:" + cid, title, name, ch["info"]["url"] + "/playlists", "Mọi danh sách phát",
                        playlists=[(p_id, (i.get("title") or p_t or p_id)[:200], i.get("entries") or []) for p_id, p_t, i in pl_infos])
    except ApiError as e:
        if unread and e.status == 400 and "đã có" in str(e.message):
            raise ApiError(400, f"Các danh sách đã đọc xong đều đã lưu; còn {unread} danh sách đang đọc ở nền – bấm lại sau ít phút")
        raise
    return ok({**r, "unread": unread})


@route()
async def save_channel_videos(request):
    """Lưu MỌI video (tab Video) của một kênh thành 1 lô duyệt 1 lần; > MAX_BATCH video thì bấm lại để "Lưu tiếp"."""
    user = request.state.user
    d = await body(request)
    kind = d.get("kind")
    if kind not in KINDS:
        raise ApiError(400, "Chọn mục lưu (Âm nhạc / Karaoke / Video)")
    name = (d.get("channel") or "").strip()
    if not name or not db.q1("SELECT 1 FROM titles WHERE channel=? AND ext_id LIKE 'yt-%'", (name,)):
        raise ApiError(404, "Không có kênh này trong các video đã tải")
    rate_limit(f"yt-batch:{user['id']}", 5, 600)
    try:
        cid = await run_in_threadpool(_channel_id, name)
        if not cid:
            raise ApiError(502, "Không tìm được kênh trên YouTube lúc này")
        ch = await run_in_threadpool(_channel_data, cid, name)
    except ApiError:
        raise
    except Exception as e:  # noqa
        log.warning("video của kênh %s lỗi: %s", name, e)
        raise ApiError(502, "Không lấy được video của kênh lúc này, thử lại sau")
    if not ch["items"]:
        raise ApiError(400, "Kênh này không có video nào")
    title = f"Kênh {name} (mọi video)"[:200]
    return ok(_save_batch(user, d, kind, _mark(ch["items"]), "chv:" + cid, title, name, ch["info"]["url"] + "/videos", "Mọi video của kênh"))


@route()
async def cancel(request):
    user = request.state.user
    n = db.x("DELETE FROM yt_requests WHERE id=? AND user_id=? AND status='pending'",
             (int(request.path_params["id"]), user["id"])).rowcount
    if not n:
        raise ApiError(400, "Chỉ huỷ được yêu cầu đang chờ duyệt")
    return ok()


# ---------- quản trị ----------
@route("editor")
def admin_list(request):   # luồng phụ (gói ổn định 3)
    scope = request.query_params.get("scope") or "open"
    # video thuộc lô (lưu cả danh sách) hiện gộp ở phần "Danh sách phát"; ở đây chỉ hiện video đang tải / lỗi của lô
    # + video tự từ chối vì bị chặn bản quyền / đã xoá (7 ngày, tập phim bộ thì luôn hiện) -> dán link thay thế (Facebook) ngay tại dòng lỗi
    where = ("((r.status IN ('pending','approved','downloading','importing','error') AND (r.batch_id IS NULL OR r.status IN ('downloading','error')))"
             " OR (r.status='rejected' AND r.decided_by='tự động' AND (r.series_ep IS NOT NULL OR r.updated_at > ?)))"
             if scope == "open" else "1=1")
    rs = db.q(f"""SELECT r.*, u.username, u.display_name FROM yt_requests r JOIN users u ON u.id=r.user_id
                  WHERE {where} ORDER BY CASE r.status WHEN 'pending' THEN 0 WHEN 'error' THEN 1 WHEN 'rejected' THEN 3 ELSE 2 END,
                  r.created_at DESC LIMIT 300""", (db.now() - 7 * 86400,) if scope == "open" else ())
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM yt_requests GROUP BY status")}
    st = _read_json(os.path.join(yt_dir(), "state.json")) or {}
    batches = []
    for b in db.q("""SELECT b.*, u.display_name, u.username FROM yt_batches b JOIN users u ON u.id=b.user_id
                     WHERE b.done_at IS NULL OR b.done_at > ? ORDER BY b.id DESC LIMIT 30""", (db.now() - 7 * 86400,)):
        batches.append(dict(b, counts=batch_counts(b["id"]), kind_vi=KINDS.get(b["kind"], b["kind"])))
    return ok({"items": [_row(r) for r in rs], "counts": counts, "batches": batches,
               "runner": {"heartbeat": st.get("heartbeat"), "current": st.get("current"), "message": st.get("message")}})


@route("editor")
async def admin_batch_approve(request):
    user = request.state.user
    return ok({"message": _batch_decide(int(request.path_params["id"]), True, who_name(user))})


@route("editor")
async def admin_batch_stop(request):
    user = request.state.user
    n = batch_stop(int(request.path_params["id"]), who_name(user))
    return ok({"n": n})


@route("editor")
async def admin_decide(request):
    user = request.state.user
    d = await body(request)
    action = d.get("action")
    ids = [int(i) for i in (d.get("ids") or [request.path_params["id"]])][:200]
    n = decide(ids, action, user["display_name"] or user["username"])
    if n:
        db.audit("yt_" + str(action), user["id"], {"ids": ids})
    return ok({"changed": n})


def decide(ids, action, who):
    now = db.now()
    n = 0
    for i in ids:
        r = db.q1("SELECT * FROM yt_requests WHERE id=?", (i,))
        if not r:
            continue
        if action == "approve" and r["status"] in ("pending", "rejected", "error"):
            if db.q1("SELECT 1 FROM yt_skip WHERE yt_id=? AND reason='blocked'", (r["yt_id"],)):
                db.x("UPDATE yt_requests SET status='rejected', error=?, updated_at=? WHERE id=?",
                     ("Bị chặn ở Việt Nam (bản quyền) – không tải được", now, i))
                continue
            if _available(r["yt_id"]):
                db.x("UPDATE yt_requests SET status='ready', title_id=?, updated_at=? WHERE id=?", (_available(r["yt_id"]), now, i))
            else:
                db.x("""UPDATE yt_requests SET status='approved', error=NULL, progress=NULL, decided_by=?, decided_at=?, updated_at=?
                        WHERE id=?""", (who, now, now, i))
            if r["status"] == "pending":
                _tg_done(r, f"✅ Đã duyệt ({who}) – đang tải: {r['title'][:150]}")
            n += 1
        elif action == "reject" and r["status"] in ("pending", "approved", "error"):
            db.x("UPDATE yt_requests SET status='rejected', decided_by=?, decided_at=?, updated_at=? WHERE id=?", (who, now, now, i))
            if r["status"] == "pending":
                _tg_done(r, f"❌ Đã từ chối ({who}): {r['title'][:150]}")
            n += 1
        elif action == "delete" and r["status"] in ("rejected", "error", "ready", "deleted"):
            db.x("DELETE FROM yt_requests WHERE id=?", (i,))
            n += 1
    if n:
        export_queue()
    return n


# ---------- đồng bộ với runner (gọi mỗi phút từ scheduler) ----------
def _scan(path):
    """path: đường dẫn host runner ghi (/mnt/xpen240/Media/...)."""
    from .admin import _resolve_path
    from .library.scanner import ScanBusy, scanner
    try:
        scanner.start("quick", _resolve_path(path))
        return True
    except ScanBusy:
        return False
    except ApiError as e:
        log.warning("không quét được %s: %s", path, e.message)
        return False


def fill_channels():
    """Điền titles.channel cho video YouTube mới vào thư viện: info.json (runner ghi) -> yêu cầu -> lần phát. Chỉ đọc NAS."""
    for t in db.q("SELECT id, ext_id, root_key, rel_dir FROM titles WHERE ext_id LIKE 'yt-%' AND channel IS NULL LIMIT 200"):
        ch = None
        root = config.settings.roots.get(t["root_key"] or "")
        if root and t["rel_dir"]:
            try:
                with open(os.path.join(root, t["rel_dir"], "info.json"), encoding="utf-8") as f:
                    ch = (json.load(f) or {}).get("channel")
            except (OSError, ValueError):
                pass
        if not ch:
            vid = t["ext_id"][3:]
            r = db.q1("""SELECT channel FROM yt_requests WHERE yt_id=? AND channel IS NOT NULL AND channel<>''
                         UNION ALL SELECT channel FROM yt_seen WHERE yt_id=? AND channel IS NOT NULL AND channel<>'' LIMIT 1""", (vid, vid))
            ch = r and r["channel"]
        db.x("UPDATE titles SET channel=? WHERE id=?", ((ch or "").strip()[:120], t["id"]))


def tick():
    from . import yt_trash
    yt_trash.sync()   # xoá video tải nhầm: trạng thái thùng rác của runner
    from . import yt_move
    yt_move.sync()    # chuyển video sang mục khác (runner đổi tên thư mục)
    from . import yt_series
    yt_series.sync()  # phim bộ: gom video đã tải, tập tải từ link
    fill_channels()
    prewarm()
    batches_tick()
    st = _read_json(os.path.join(yt_dir(), "state.json")) or {}
    if transport() == "api":
        st = {"jobs": _api_state()}
    changed = False
    for jid, js in (st.get("jobs") or {}).items():
        try:
            r = db.q1("SELECT * FROM yt_requests WHERE id=?", (int(jid),))
        except ValueError:
            continue
        if not r or r["status"] not in ("approved", "downloading") or int(js.get("gen") or 0) != (r["decided_at"] or 0):
            continue  # việc cũ (trước lần duyệt lại) -> bỏ qua
        s = js.get("status")
        if s == "downloading":
            db.x("UPDATE yt_requests SET status='downloading', progress=?, updated_at=? WHERE id=? AND status IN ('approved','downloading')",
                 (js.get("progress"), db.now(), r["id"]))
        elif s == "done" and js.get("path"):
            # điều kiện trạng thái: tick chạy trên luồng phụ – quản trị có thể vừa từ chối/xoá yêu cầu sau lúc đọc r
            if not db.x("UPDATE yt_requests SET status='importing', progress=100, error=NULL, updated_at=? WHERE id=? "
                        "AND status IN ('approved','downloading')", (db.now(), r["id"])).rowcount:
                continue
            _scan(js["path"])
            changed = True
        elif s == "error":
            err = (js.get("error") or "Lỗi tải")[:500]
            if RE_BLOCKED.search(err):   # YouTube chặn ở VN / đã gỡ: tải lại vô ích -> nhớ để lần sau bỏ qua, tự từ chối
                skip_add(r["yt_id"], "blocked", r["title"], err)
                db.x("UPDATE yt_requests SET status='rejected', error=?, decided_by='tự động', updated_at=? WHERE id=? "
                     "AND status IN ('approved','downloading')", ("Bị chặn ở Việt Nam (bản quyền) – không tải được", db.now(), r["id"]))
            else:
                db.x("UPDATE yt_requests SET status='error', error=?, updated_at=? WHERE id=? AND status IN ('approved','downloading')",
                     (err, db.now(), r["id"]))
            changed = True
    # đã tải xong -> chờ bộ quét nhận vào thư viện
    for r in db.q("SELECT * FROM yt_requests WHERE status='importing'"):
        tid = _available(r["yt_id"]) or (r["alt_id"] and _available(r["alt_id"]))   # tải được từ nguồn thay thế
        if tid:
            if db.x("UPDATE yt_requests SET status='ready', title_id=?, updated_at=? WHERE id=? AND status='importing'",
                    (tid, db.now(), r["id"])).rowcount:
                notify.send("requests", f"✅ YouTube đã có: {r['title'][:120]}")
        elif db.now() - r["updated_at"] > 120:
            js = (st.get("jobs") or {}).get(str(r["id"])) or {}
            if js.get("path") and _scan(js["path"]):
                db.x("UPDATE yt_requests SET updated_at=? WHERE id=?", (db.now(), r["id"]))
    if changed:
        export_queue()


def queue_dirty():
    """Bảo đảm queue.json khớp DB (khởi động máy chủ)."""
    try:
        export_queue()
    except OSError as e:
        log.warning("ghi hàng đợi YouTube lỗi: %s", e)


@route("editor")
async def admin_sync(request):
    """Đọc ngay trạng thái runner (nút "Làm mới"; scheduler cũng gọi mỗi phút)."""
    await run_in_threadpool(tick)
    return ok()


routes = [
    Route("/api/yt/search", search),
    Route("/api/yt/channel", channel),
    Route("/api/yt/playlist", playlist),
    Route("/api/yt/playlist/save", save_playlist, methods=["POST"]),
    Route("/api/yt/channel/save-playlists", save_channel_playlists, methods=["POST"]),
    Route("/api/yt/channel/save-videos", save_channel_videos, methods=["POST"]),
    Route("/api/yt/requests", my_requests),
    Route("/api/yt/requests", create, methods=["POST"]),
    Route("/api/yt/requests/{id:int}", cancel, methods=["DELETE"]),
    Route("/api/admin/yt", admin_list),
    Route("/api/admin/yt/{id:int}", admin_decide, methods=["POST"]),
    Route("/api/admin/yt/bulk", admin_decide, methods=["POST"]),
    Route("/api/admin/yt/requests/{id:int}/alt", admin_alt, methods=["POST"]),
    Route("/api/admin/yt/sync", admin_sync, methods=["POST"]),
    Route("/api/admin/yt/batches/{id:int}/stop", admin_batch_stop, methods=["POST"]),
    Route("/api/admin/yt/batches/{id:int}/approve", admin_batch_approve, methods=["POST"]),
]
