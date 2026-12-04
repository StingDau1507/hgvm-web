"""Phát tạm video YouTube (chưa lưu vào thư viện) qua trình phát HGVM – dùng được trên web và các app.

Máy chủ tải nhanh bản ≤ 720p (H.264 + AAC) vào bộ nhớ đệm trên ổ máy chủ (<cache>/yt/<id>.mp4, KHÔNG ghi NAS),
rồi phát như nguồn AIOStreams "qua máy chủ" (remux, mã hoá AES như phim). Bộ nhớ đệm giới hạn HGVM_YT_CACHE_GB (mặc định 20),
xoá bản cũ nhất khi đầy. Mỗi lượt phát ghi vào yt_plays (+ plays.mode='yt') để quản trị xem bài nào được nghe nhiều
mà quyết định lưu hẳn ("Nghe nhiều trên YouTube").
"""
import base64
import json
import logging
import os
import shutil
import re
import subprocess
import threading
import time

from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from . import config, db, notify, security

from . import ytcookies
from .web import ApiError, body, ok, rate_limit, route
from .youtube import MAX_DURATION, RE_ID, _available, _thumb, ai_reason

log = logging.getLogger("hgvm.ytplay")

FORMAT = ("bv[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv[height<=1080][vcodec^=avc1]+ba/"
          "bv[height<=1080]+ba/b[format_id!=18]")
SUGGEST_PLAYS, SUGGEST_USERS = 3, 2   # "Nên lưu": ≥ 3 lượt nghe từ ≥ 2 người
SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_seen (
    yt_id TEXT PRIMARY KEY, title TEXT, channel TEXT, duration INTEGER, first_at INTEGER, last_at INTEGER
);
CREATE TABLE IF NOT EXISTS yt_plays (
    id INTEGER PRIMARY KEY, user_id INTEGER, yt_id TEXT NOT NULL, play_id INTEGER, started_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS yt_plays_yt ON yt_plays(yt_id);
CREATE INDEX IF NOT EXISTS yt_plays_time ON yt_plays(started_at);
"""



def ensure_schema():
    for stmt in SCHEMA.strip().split(";"):
        if stmt.strip():
            db.x(stmt)


def cookies_path():
    return os.path.join(config.settings.data_dir, "yt-cookies.txt")


def _node():
    for p in (os.environ.get("HGVM_NODE"), "/usr/local/bin/node", "/usr/bin/node", shutil.which("node")):
        if p and os.path.exists(p):
            return p
    return None


def _work_dir():
    d = os.path.join(config.settings.cache_dir, "yt-work")
    os.makedirs(d, exist_ok=True)
    return d


# ---------- phát thẳng: yt-dlp chỉ lấy link luồng (vài giây), ffmpeg đọc thẳng từ YouTube – không tải về máy chủ ----------
URL_TTL = 3 * 3600          # link googlevideo hết hạn sau ~6 giờ
_urls = {}                  # yt_id -> (thời điểm, kết quả)
_ulock = threading.Lock()


def _codec(v):
    v = (v or "").lower()
    if v.startswith("avc"):
        return "h264"
    if v.startswith(("hev", "hvc")):
        return "hevc"
    if v.startswith("vp"):
        return "vp9"
    if v.startswith("av01"):
        return "av1"
    if v.startswith("mp4a"):
        return "aac"
    return v or None


def _probe(url, headers):
    """Đọc thử 1 byte: False nếu YouTube trả 403 (link không dùng được), lỗi khác coi như dùng được."""
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={**(headers or {}), "Range": "bytes=0-1"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status in (200, 206)
    except urllib.error.HTTPError as e:
        return e.code != 403
    except Exception:  # noqa: BLE001
        return True


def resolve(vid):
    """-> link luồng hình/tiếng + thông số. Lỗi -> ApiError."""
    with _ulock:
        c = _urls.get(vid)
        if c and time.time() - c[0] < URL_TTL:
            return c[1]
    res = _resolve(vid, True)
    # link lấy bằng cookie có lúc bị YouTube chặn (403) khi đọc luồng -> lấy lại không dùng cookie
    res.pop("_ck", None)
    if not (_probe(res["video"], res["vheaders"]) and (not res["audio"] or _probe(res["audio"], res["aheaders"]))):
        log.warning("phát YouTube %s: link bị 403 – lấy lại không dùng cookie/node", vid)
        res = _resolve(vid, False)
        res.pop("_ck", None)
    with _ulock:
        _urls[vid] = (time.time(), res)
        for k in [k for k, (t, _) in _urls.items() if time.time() - t > URL_TTL]:
            _urls.pop(k, None)
    return res


def _resolve(vid, use_cookies):
    work = os.path.join(_work_dir(), f"r-{vid}-{threading.get_ident()}")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    ck, used = cookies_path(), os.path.join(work, "c.txt")
    try:
        cmd = [os.environ.get("HGVM_PYTHON", "python3"), "-m", "yt_dlp", "--no-update", "--no-playlist", "--no-warnings",
               "--socket-timeout", "20", "-f", FORMAT, "--match-filter", f"!is_live & duration<={MAX_DURATION}", "-J"]
        node = _node() if use_cookies else None   # lấy lại (dự phòng): không cookie, không node -> client khác của yt-dlp
        if node:
            cmd += ["--js-runtimes", "node:" + node]
        gen = ytcookies.checkout(ck, used) if use_cookies else None
        if gen is not None:
            cmd += ["--cookies", used]
        cmd.append("https://www.youtube.com/watch?v=" + vid)
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=90)
        except subprocess.TimeoutExpired:
            raise ApiError(504, "YouTube trả lời quá chậm – thử lại", "upstream")
        if gen is not None:
            ytcookies.merge_back(ck, used, gen)
            ytcookies.report_run(ck, gen, r.stderr, r.returncode == 0, "phát")
        out = r.stdout.strip()
        if r.returncode != 0 or not out or out == "null":
            err = (r.stderr.strip().splitlines() or ["lỗi không rõ"])[-1].replace("ERROR: ", "")
            if "does not pass filter" in r.stderr or (r.returncode == 0 and (not out or out == "null")):
                err = "Video đang phát trực tiếp hoặc dài quá 4 giờ"
            elif re.search(r"not a bot|Sign in to confirm", r.stderr):
                log.warning("phát YouTube %s: bị chặn bot", vid)
                raise ApiError(503, "YouTube đang tạm chặn đường mạng của máy chủ (nghi là bot) – thử lại sau ít phút, "
                                    "hoặc bấm 💾 Lưu để tải về rồi xem", "yt_bot")
            log.warning("phát YouTube %s: %s", vid, err[:300])
            raise ApiError(502, "Không lấy được video từ YouTube: " + err[:200], "upstream")
        info = json.loads(out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    fmts = info.get("requested_formats") or [info]
    v = next((f for f in fmts if (f.get("vcodec") or "none") != "none"), None)
    a = next((f for f in fmts if f is not v and (f.get("acodec") or "none") != "none"), None)
    if not v or not v.get("url"):
        raise ApiError(502, "YouTube không trả luồng video phù hợp", "upstream")
    src_a = a or v
    res = {"video": v["url"], "vheaders": v.get("http_headers") or {}, "audio": a and a.get("url"),
           "aheaders": (a and a.get("http_headers")) or {}, "duration": info.get("duration"),
           "width": v.get("width"), "height": v.get("height"), "vcodec": _codec(v.get("vcodec")),
           "acodec": _codec(src_a.get("acodec")), "channels": src_a.get("audio_channels") or 2,
           "vbr": v.get("vbr") or v.get("tbr"), "title": info.get("title"), "channel": info.get("channel") or info.get("uploader"),
           "has_audio": (src_a.get("acodec") or "none") != "none", "_ck": gen is not None}
    return res


def _seen(vid, d):
    title = (d.get("title") or "").strip()[:200] or None
    db.x("""INSERT INTO yt_seen(yt_id,title,channel,duration,first_at,last_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(yt_id) DO UPDATE SET title=COALESCE(excluded.title,title), channel=COALESCE(excluded.channel,channel),
            duration=COALESCE(excluded.duration,duration), last_at=excluded.last_at""",
         (vid, title, (d.get("channel") or "")[:120] or None, int(d["duration"]) if str(d.get("duration") or "").isdigit() else None,
          db.now(), db.now()))


async def play(request, d, user, caps):
    """POST /api/play {yt: <mã video>, title, channel, duration} – gọi từ stream.api khi có trường yt."""
    from .stream.api import _audio_label, _default_audio, _err, device_name, seg_token
    from .stream.manager import StreamError, decide, manager
    from .web import ip_of
    vid = str(d.get("yt") or "")
    if not RE_ID.match(vid):
        raise ApiError(400, "Video không hợp lệ")
    rate_limit(f"yt-play:{user['id']}", 30, 300)
    tid = _available(vid)
    if tid:  # đã lưu trong thư viện -> phát bản trong thư viện (trình phát tự chuyển)
        return ok({"library": tid})
    _seen(vid, d)
    y = await run_in_threadpool(resolve, vid)
    if y.get("title") and not d.get("title"):
        d = dict(d, title=y["title"], channel=y.get("channel"))
        _seen(vid, d)
    audio = [{"i": 0, "codec": y["acodec"], "channels": y["channels"], "lang": "und", "title": "", "default": True}] \
        if y["has_audio"] else []
    f = {"id": None, "url": y["video"], "headers": y["vheaders"], "audio_url": y["audio"], "audio_headers": y["aheaders"],
         "duration": y["duration"], "container": "mov,mp4,m4a,3gp,3g2,mj2", "vcodec": y["vcodec"], "vprofile": "High",
         "pix_fmt": "yuv420p", "color_transfer": None, "width": y["width"], "height": y["height"],
         "bitrate": int((y["vbr"] or 0) * 1000) or None, "audio": json.dumps(audio), "subs": "[]"}
    audio_idx = _default_audio(audio)
    ip = ip_of(request)
    remote = not security.is_lan(ip)
    plain = not caps.get("secure", True)
    if plain and remote:
        raise ApiError(400, "Cần mở trang bằng HTTPS để xem từ Internet")
    plan = decide(f, caps, remote, user, d.get("quality") or "auto")
    start = float(d.get("start") or 0)
    if f.get("duration") and start > f["duration"] - 5:
        start = 0
    try:
        s = manager.create(user, f, None, None, plan, audio_idx, plain, ip, remote, start)
        await manager.wait_ready(s, 0, timeout=40)
        for _ in range(20):
            if s.codecs():
                break
            import asyncio
            await asyncio.sleep(0.1)
    except StreamError as e:
        if "s" in locals():
            manager.close(s.sid)
        with _ulock:
            _urls.pop(vid, None)   # link có thể đã hỏng -> lần sau lấy lại
        return _err(e)
    dev = device_name(request.headers.get("user-agent"), caps)
    db.x("UPDATE plays SET client=?, device=?, pos_start=?, height=?, watch_sec=0, mode=?, file_id=? WHERE id=?",
         ("tv" if caps.get("tv") else "web", dev, start, plan.get("height"), "yt", "yt:" + vid, s.play_id))
    _seen(vid, d)
    db.x("INSERT INTO yt_plays(user_id,yt_id,play_id,started_at) VALUES(?,?,?,?)", (user["id"], vid, s.play_id, db.now()))
    seen = db.q1("SELECT title, channel FROM yt_seen WHERE yt_id=?", (vid,))
    name = (seen and seen["title"]) or vid
    db.audit("play", user["id"], {"title": name[:120], "mode": "yt", "yt": vid}, ip)
    return ok({"direct": False, "yt": vid, "sid": s.sid, "epoch": s.epoch, "start": s.start_pos, "codecs": s.codecs(),
               "duration": f.get("duration"), "key": None if s.plain else base64.b64encode(s.key).decode(),
               "token": seg_token(s.sid, user["id"]), "token_ttl": config.settings.seg_token_ttl,
               "mode": "remux" if plan["vcopy"] else "transcode", "reason": "Phát tạm từ YouTube (chưa lưu). " + plan["reason"],
               "height": plan["height"], "quality": "auto", "qualities": ["auto"], "files": [], "subs": [],
               "audio": [{"idx": a["i"], "label": _audio_label(a)} for a in audio], "audio_idx": audio_idx,
               "title": {"id": None, "kind": "yt", "name": name, "channel": seen and seen["channel"]},
               "episode": None, "next": None, "remote": remote})


# ---------- quản trị: nghe nhiều trên YouTube ----------
@route("editor")
async def admin_popular(request):
    days = min(max(int(request.query_params.get("days") or 30), 1), 365)
    since = db.now() - days * 86400
    rs = db.q("""SELECT y.yt_id, s.title, s.channel, s.duration, COUNT(*) plays, COUNT(DISTINCT y.user_id) users,
                        MAX(y.started_at) last_at, COALESCE(SUM(p.watch_sec),0) listen_sec,
                        GROUP_CONCAT(DISTINCT COALESCE(u.display_name,u.username)) who
                 FROM yt_plays y LEFT JOIN yt_seen s ON s.yt_id=y.yt_id LEFT JOIN plays p ON p.id=y.play_id
                 LEFT JOIN users u ON u.id=y.user_id
                 WHERE y.started_at>? GROUP BY y.yt_id ORDER BY users DESC, plays DESC, last_at DESC LIMIT 200""", (since,))
    active = {r["yt_id"]: r["status"] for r in db.q("SELECT yt_id, status FROM yt_requests WHERE status IN ('pending','approved','downloading','importing')")}
    items = []
    for r in rs:
        d = dict(r)
        d["thumb"] = _thumb(d["yt_id"])
        d["available"] = _available(d["yt_id"])
        d["request"] = active.get(d["yt_id"])
        d["ai"] = ai_reason(d["title"], d["channel"])
        d["suggest"] = not d["available"] and not d["request"] and d["plays"] >= SUGGEST_PLAYS and d["users"] >= SUGGEST_USERS
        items.append(d)
    return ok({"items": items, "days": days, "rule": {"plays": SUGGEST_PLAYS, "users": SUGGEST_USERS}})


@route("editor")
async def admin_save(request):
    """Quản trị bấm "Tải về" một bài trong danh sách nghe nhiều -> tạo yêu cầu đã duyệt."""
    user = request.state.user
    d = await body(request)
    vid, kind = str(d.get("yt_id") or ""), d.get("kind") or "music"
    if not RE_ID.match(vid) or kind not in ("video", "music", "karaoke"):
        raise ApiError(400, "Video không hợp lệ")
    if _available(vid):
        raise ApiError(400, "Video này đã có trên web")
    if db.q1("SELECT 1 FROM yt_requests WHERE yt_id=? AND status IN ('pending','approved','downloading','importing')", (vid,)):
        db.x("UPDATE yt_requests SET status='approved', decided_by=?, decided_at=?, updated_at=? WHERE yt_id=? AND status='pending'",
             (user["display_name"] or user["username"], db.now(), db.now(), vid))
    else:
        s = db.q1("SELECT * FROM yt_seen WHERE yt_id=?", (vid,))
        now = db.now()
        from .youtube import kind_for
        kind = kind_for(kind, s and s["title"])
        db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,status,decided_by,decided_at,created_at,updated_at)
                VALUES(?,?,?,?,?,?,'approved',?,?,?,?)""",
             (user["id"], kind, vid, (s and s["title"]) or vid, s and s["channel"], s and s["duration"],
              user["display_name"] or user["username"], now, now, now))
    from .youtube import export_queue
    export_queue()
    return ok()


# ---------- cookie YouTube (tài khoản Premium): quản trị tải file cookies.txt lên ----------
def cookie_info():
    p = cookies_path()
    st = ytcookies.get_status(p)
    chk = {k: st.get(k) for k in ("ok", "error", "checked_at", "refreshed_at", "source", "last_check_error")}
    chk["checking"] = _check["running"]
    if not os.path.isfile(p):
        return {"present": False, **chk}
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            _, cookies = ytcookies.parse(f.read())
    except OSError:
        return {"present": False, **chk}
    now = time.time()
    exp = [int(c[4]) for c in (ln.split("\t") for ln in cookies.values()) if c[4].isdigit() and int(c[4]) > 0]
    soon = min((e for e in exp if e > now), default=None)
    return {"present": True, "count": len(cookies), "login": ytcookies.has_login(cookies), "updated": int(os.path.getmtime(p)),
            "expired": sum(1 for e in exp if e <= now), "next_expiry": soon, **chk}


# ---------- giữ phiên: 6 giờ/lần gọi nhẹ YouTube bằng cookie (lịch sử xem, 1 mục) để nhận cookie mới ----------
CHECK_EVERY = 6 * 3600
_check = {"running": False, "last": 0}


def check_cookies():
    """Chạy đồng bộ (luồng nền). Trả trạng thái mới."""
    p = cookies_path()
    work = os.path.join(_work_dir(), "ckcheck")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    try:
        used = os.path.join(work, "c.txt")
        gen = ytcookies.checkout(p, used)
        if gen is None:
            return ytcookies.get_status(p)
        cmd = [os.environ.get("HGVM_PYTHON", "python3"), "-m", "yt_dlp", "--no-update", "--socket-timeout", "30",
               "--cookies", used, "--flat-playlist", "-I", "1", "-J", ":ythis"]
        node = _node()
        if node:
            cmd[3:3] = ["--js-runtimes", "node:" + node]
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=180)
            code, err = r.returncode, r.stderr
        except subprocess.TimeoutExpired:
            return ytcookies.set_status(p, checked_at=int(time.time()), source="kiểm tra")   # mạng chậm: không kết luận
        ytcookies.merge_back(p, used, gen)
        now = int(time.time())
        bad = ytcookies.classify(err)
        if bad or code == 0:
            return ytcookies.set_status(p, ok=not bad, error=bad, checked_at=now, source="kiểm tra", last_check_error=None)
        # lỗi mạng / YouTube tạm thời: ghi lại, không kết luận cookie hỏng
        last = (err.strip().splitlines() or ["lỗi không rõ"])[-1][:200]
        return ytcookies.set_status(p, checked_at=now, source="kiểm tra", last_check_error=last)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        _check["running"] = False


def _start_check():
    if _check["running"]:
        return False
    _check["running"], _check["last"] = True, time.time()
    threading.Thread(target=check_cookies, daemon=True, name="yt-cookie-check").start()
    return True


def cookie_tick():
    """Gọi mỗi phút từ scheduler: đến hạn thì kiểm tra; cookie vừa hỏng -> báo Telegram một lần."""
    p = cookies_path()
    if not os.path.isfile(p):
        return
    st = ytcookies.get_status(p)
    if st.get("ok") is False and not st.get("notified_bad"):
        ytcookies.set_status(p, notified_bad=True)
        notify.send("yt_cookie", f"⚠️ Cookie YouTube hỏng: {st.get('error') or 'không rõ'}. "
                                 "Vào Quản trị → Yêu cầu → Tài khoản YouTube để tải file cookies.txt mới.")
    elif st.get("ok") and st.get("notified_bad"):
        ytcookies.set_status(p, notified_bad=False)
    last = max(st.get("checked_at") or 0, _check["last"])
    if time.time() - last >= CHECK_EVERY:
        _start_check()


@route("admin")
async def admin_cookies(request):
    p = cookies_path()
    if request.method == "GET":
        return ok(cookie_info())
    if request.method == "DELETE":
        for f in (p, ytcookies.status_path(p)):
            try:
                os.remove(f)
            except OSError:
                pass
        db.audit("yt_cookies_delete", request.state.user["id"])
        return ok(cookie_info())
    d = await body(request)
    if d.get("check"):
        _start_check()
        return ok(cookie_info())
    text = d.get("text") or ""
    if len(text) > 512 * 1024:
        raise ApiError(400, "File quá lớn")
    n = ytcookies.save_upload(p, text)
    if not n:
        raise ApiError(400, "Không phải file cookies.txt (định dạng Netscape) của youtube.com")
    db.audit("yt_cookies_upload", request.state.user["id"], {"lines": n})
    _start_check()
    return ok(cookie_info())


routes = [
    Route("/api/admin/yt/popular", admin_popular),
    Route("/api/admin/yt/save", admin_save, methods=["POST"]),
    Route("/api/admin/yt/cookies", admin_cookies, methods=["GET", "POST", "DELETE"]),
]
