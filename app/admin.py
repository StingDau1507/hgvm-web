"""API quản trị (chỉ mở từ LAN/Tailscale): tổng quan, quét, phim, danh mục, người dùng, lời mời, yêu cầu, cài đặt, nhật ký."""
import json
import os
import re
import secrets
import shutil
import time

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import catalog, config, db, importer, security
from .catalog import CARD_SQL, card
from .library import cleanup, cloud, discover, images, thumbs, tmdb, translate, wishes
from .library.scanner import ScanBusy, scanner
from .stream import encoders
from .stream.api import active_plays
from .stream.manager import manager
from . import errors as errors_mod
from .web import ApiError, body, invalidate_user_cache, ip_of, ok, route


def _jl(s, d):
    try:
        return json.loads(s) if s else d
    except Exception:
        return d


def _dir_size(path, limit=200000):
    total, n = 0, 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            n += 1
            if n > limit:
                return total
    return total


# ---------- tổng quan ----------
@route("admin")
async def translate_kick(request):
    """Chạy ngay lượt dịch tóm tắt sang tiếng Việt (Ollama nội bộ)."""
    if not config.settings.translate_url:
        raise ApiError(400, "Chưa bật dịch tự động (HGVM_TRANSLATE_URL)")
    translate.kick()
    return ok({"translate": dict(translate.status)})


@route("editor")
def overview(request):   # luồng phụ (gói ổn định 3)
    def compute():
        c = {r["kind"]: r["n"] for r in db.q("SELECT kind, COUNT(*) n FROM titles WHERE status IN ('active','review') GROUP BY kind")}
        disks = []
        for key, path in config.settings.roots.items():
            try:
                u = shutil.disk_usage(path)
                mounted = bool(os.listdir(path))
                disks.append({"key": key, "total": u.total, "used": u.used, "free": u.free, "mounted": mounted})
            except OSError as e:
                disks.append({"key": key, "error": str(e.strerror or e), "mounted": False})
        lib = db.q1("SELECT COUNT(*) n, SUM(size) s FROM files WHERE status='active'")
        return {
            "counts": {"movies": c.get("movie", 0), "tv": c.get("tv", 0),
                       "episodes": db.q1("SELECT COUNT(*) FROM episodes WHERE season>0")[0],
                       "files": lib["n"], "size": lib["s"] or 0,
                       "review": db.q1("SELECT COUNT(*) FROM titles WHERE status='review'")[0],
                       "missing": db.q1("SELECT COUNT(*) FROM titles WHERE status='missing'")[0],
                       "hidden": db.q1("SELECT COUNT(*) FROM titles WHERE status='hidden'")[0],
                       "incomplete": db.q1(f"SELECT COUNT(*) FROM titles t WHERE {incomplete_sql()}")[0],
                       "probe_errors": db.q1("SELECT COUNT(*) FROM files WHERE probe_error IS NOT NULL AND status='active'")[0],
                       "users": db.q1("SELECT COUNT(*) FROM users")[0],
                       "requests": db.q1("SELECT COUNT(*) FROM requests WHERE status='pending'")[0]},
            "disks": disks,
            "cache_size": _dir_size(config.settings.cache_dir),
            "translate": dict(translate.status),
            "thumbs": dict(thumbs.status),
            "errors_new": errors_mod.new_count(),
            "plays_24h": db.q1("SELECT COUNT(*), COALESCE(SUM(bytes),0) FROM plays WHERE started_at>?", (db.now() - 86400,))[:],
            "plays_by_day": [dict(r) for r in db.q("""SELECT date(started_at,'unixepoch','localtime') d, COUNT(*) n,
                    COALESCE(SUM(bytes),0) b, SUM(remote) remote FROM plays WHERE started_at>? GROUP BY d ORDER BY d""", (db.now() - 30 * 86400,))],
            "top_titles": [dict(r) for r in db.q("""SELECT t.id, t.title_vi, COUNT(*) n FROM plays p JOIN titles t ON t.id=p.title_id
                    WHERE p.started_at>? GROUP BY t.id ORDER BY n DESC LIMIT 10""", (db.now() - 30 * 86400,))],
        }

    data = compute()
    data["sessions"] = _sessions()
    data["encoder"] = encoders.info()
    data["scan"] = {**scanner.progress, "queued": scanner.queued}
    data["last_scans"] = [dict(r) for r in db.q("SELECT * FROM scans ORDER BY id DESC LIMIT 10")]
    data["tmdb"] = tmdb.enabled()
    return ok(data)


def _sessions():
    out = []
    for s in list(manager.sessions.values()):
        p = s.public()
        u = db.q1("SELECT username, display_name FROM users WHERE id=?", (s.user_id,))
        t = db.q1("SELECT title_vi FROM titles WHERE id=?", (s.title_id,))
        e = db.q1("SELECT season, episode FROM episodes WHERE id=?", (s.episode_id,)) if s.episode_id else None
        p.update({"user": (u["display_name"] or u["username"]) if u else "?", "title": t["title_vi"] if t else "?",
                  "episode": f"S{e['season']}E{e['episode']}" if e else None, "duration": s.file.get("duration")})
        out.append(p)
    return out


@route("editor")
async def sessions(request):
    return ok({"sessions": _sessions()})


@route("admin")
async def kill_session(request):
    manager.close(request.path_params["sid"], "Quản trị đã dừng luồng xem này.")
    db.audit("kill_stream", request.state.user["id"], {"sid": request.path_params["sid"]}, ip_of(request))
    return ok()


# ---------- thiết bị mới xin vào đường hầm từ Internet (tvsvc tạo yêu cầu, quản trị duyệt) ----------
def _tun_rows():
    try:
        return [dict(r) for r in db.q("""SELECT t.id,t.client,t.name,t.model,t.ip,t.code,t.created_at,t.status,t.decided_at,t.decided_by,
                   u.username,u.display_name FROM tunnel_requests t LEFT JOIN users u ON u.id=t.user_id
                   WHERE t.created_at>? ORDER BY t.created_at DESC LIMIT 30""", (db.now() - 7 * 86400,))]
    except Exception:  # bảng chưa có (tvsvc chưa chạy bản mới)
        return []


@route("admin")
def tunnel_requests(request):   # luồng phụ (gói ổn định 3)
    now = db.now()
    rows = _tun_rows()
    for r in rows:
        if r["status"] == "pending" and r["created_at"] < now - 900:
            r["status"] = "expired"
    return ok({"requests": rows})


@route("admin")
async def tunnel_decide(request):
    d = await body(request)
    rid = request.path_params["rid"]
    approve = bool(d.get("approve"))
    r = db.q1("SELECT * FROM tunnel_requests WHERE id=?", (rid,))
    if not r:
        raise ApiError(404, "Không tìm thấy yêu cầu")
    if r["status"] != "pending" or r["created_at"] < db.now() - 900:
        raise ApiError(409, "Yêu cầu đã xử lý hoặc hết hạn")
    by = "Web · " + (request.state.user.get("display_name") or request.state.user.get("username") or "admin")
    db.x("UPDATE tunnel_requests SET status=?, decided_at=?, decided_by=? WHERE id=? AND status='pending'",
         ("approved" if approve else "denied", db.now(), by[:60], rid))
    db.audit("tv_tunnel_" + ("approve" if approve else "deny"), r["user_id"], {"device": r["name"], "ip": r["ip"], "by": by}, ip_of(request))
    return ok()


# ---------- quét ----------
def _resolve_path(path):
    """Đường dẫn host (/mnt/xpen240/...) hoặc container (/media/xpen240/...) -> (root_key, rel)."""
    path = os.path.normpath(path)
    for key, base in list(config.settings.roots.items()) + list(config.settings.host_roots.items()):
        base = os.path.normpath(base)
        if path == base or path.startswith(base + os.sep):
            rel = os.path.relpath(path, base)
            return key, rel
    if ":" in path:
        k, _, rel = path.partition(":")
        if k in config.settings.roots:
            return k, rel
    raise ApiError(400, "Đường dẫn không thuộc thư viện")


@route("editor")
async def scan_start(request):
    d = await body(request)
    mode = d.get("mode") if d.get("mode") in ("quick", "full") else "quick"
    only = _resolve_path(d["path"]) if d.get("path") else None
    try:
        scanner.start(mode, only)
    except ScanBusy as e:
        if mode == "full" and not only:
            # đang có lượt quét (vd. quét nhanh tự động): xếp hàng, chạy ngay khi lượt hiện tại xong
            scanner.queued = "full"
            db.audit("scan", request.state.user["id"], {"mode": mode, "queued": True}, ip_of(request))
            return ok({"started": False, "queued": True})
        raise ApiError(409, str(e))
    db.audit("scan", request.state.user["id"], {"mode": mode, "path": d.get("path")}, ip_of(request))
    return ok({"started": True})


@route("editor")
async def scan_status(request):
    return ok({"scan": {**scanner.progress, "queued": scanner.queued}, "last_scans": [dict(r) for r in db.q("SELECT * FROM scans ORDER BY id DESC LIMIT 20")]})


@route("public", csrf=False)
async def hook_scan(request):
    """Webhook cho script nhập phim: POST /api/hooks/scan  header X-Hook-Secret, body {"path": "/mnt/xpen240/Movies/..."}"""
    secret = config.settings.webhook_secret or db.get_setting("webhook_secret")
    if not secret or not secrets.compare_digest(request.headers.get("x-hook-secret", ""), secret):
        raise ApiError(403, "Sai webhook secret")
    d = await body(request)
    only = _resolve_path(d["path"]) if d.get("path") else None
    mode = "full" if d.get("mode") == "full" and not only else "quick"
    for _ in range(60):  # chờ lượt quét đang chạy xong
        try:
            scanner.start(mode, only)
            return ok({"started": True})
        except ScanBusy:
            import asyncio
            await asyncio.sleep(2)
    raise ApiError(409, "Đang bận quét")


# ---------- nhập phim (auto_import.py chạy trên host) ----------
@route("admin")
def import_status(request):   # luồng phụ (gói ổn định 3)
    p = request.query_params
    name, text = importer.log_tail(p.get("log") or None)
    data = {"status": importer.status(), "log_name": name, "log": text, "logs": importer.logs()}
    if p.get("pending"):
        data["pending"] = importer.pending(p.get("pending") == "refresh")
    return ok(data)


@route("admin")
async def import_run(request):
    try:
        importer.request_run(request.state.user["username"])
    except RuntimeError as e:
        raise ApiError(409, str(e))
    db.audit("import_run", request.state.user["id"], {}, ip_of(request))
    return ok({"requested": True})


@route("admin")
async def import_stop(request):
    importer.request_stop()
    db.audit("import_stop", request.state.user["id"], {}, ip_of(request))
    return ok({"requested": True})


# ---------- phim ----------
# Phim thiếu thông tin mà không còn nguồn tự động nào (TMDB đã lấy xong hoặc không có mã TMDB):
# không poster thật (chỉ có ảnh tự cắt từ video) hoặc không có tóm tắt. Ảnh nền không tính: TMDB thường không có
# cho phim ít người biết, ảnh cắt từ video là đủ dùng.
def incomplete_sql():
    wait_tmdb = "AND (t.tmdb_id IS NULL OR t.tmdb_fetched_at IS NOT NULL)" if tmdb.enabled() else ""
    return f"""(t.status IN ('active','review') AND t.meta_locked=0 {wait_tmdb}
    AND (t.poster IS NULL OR t.poster LIKE 'frame:%' OR t.overview IS NULL OR trim(t.overview)=''))"""
@route("editor")
async def titles(request):
    p = request.query_params
    status = p.get("status") or "all"
    where, args = [], []
    if status == "incomplete":
        where.append(incomplete_sql())
    elif status != "all":
        where.append("t.status=?")
        args.append(status)
    if p.get("q"):
        where.append("t.rowid IN (SELECT rowid FROM titles_fts WHERE titles_fts MATCH ?)")
        from .catalog import _fts_query
        args.append(_fts_query(p["q"]) or '""')
    if p.get("kind") in ("movie", "tv"):
        where.append("t.kind=?")
        args.append(p["kind"])
    w = ("WHERE " + " AND ".join(where)) if where else ""
    page = max(1, int(p.get("page") or 1))
    total = db.q1(f"SELECT COUNT(*) FROM titles t {w}", args)[0]
    rs = db.q(CARD_SQL + f" {w} ORDER BY t.updated_at DESC LIMIT 50 OFFSET ?", (*args, (page - 1) * 50))
    items = []
    for r in rs:
        c = card(r)
        full = db.q1("SELECT ext_id, tmdb_id, root_key, rel_dir, status, meta_source, meta_locked, featured, category_id, missing_since FROM titles WHERE id=?", (r["id"],))
        c.update(dict(full))
        c["files"] = db.q1("SELECT COUNT(*) FROM files WHERE title_id=? AND status='active'", (r["id"],))[0]
        items.append(c)
    return ok({"items": items, "total": total, "page": page})


@route("editor")
async def title_admin_detail(request):
    tid = request.path_params["id"]
    t = db.q1("SELECT * FROM titles WHERE id=?", (tid,))
    if not t:
        raise ApiError(404, "Không có phim")
    files = [dict(r) for r in db.q("""SELECT f.id, f.root_key, f.rel_path, f.size, f.duration, f.vcodec, f.pix_fmt, f.width, f.height,
             f.bitrate, f.color_transfer, f.audio, f.subs, f.status, f.probe_error, e.season, e.episode
             FROM files f LEFT JOIN episodes e ON e.id=f.episode_id WHERE f.title_id=? ORDER BY e.season, e.episode, f.rel_path""", (tid,))]
    for f in files:
        f["audio"], f["subs"] = _jl(f["audio"], []), _jl(f["subs"], [])
    out = dict(t)
    for k in ("genres", "countries", "directors", "cast"):
        out[k] = _jl(out[k], [])
    out["files"] = files
    out["images"] = {k: images.has(tid, k) for k in ("poster", "backdrop", "logo")}
    return ok(out)


@route("editor")
async def title_update(request):
    tid = request.path_params["id"]
    d = await body(request)
    allowed = {"title_vi", "title_en", "overview", "year", "featured", "status", "category_id", "meta_locked", "genres"}
    upd = {k: v for k, v in d.items() if k in allowed}
    if "status" in upd and upd["status"] not in ("active", "hidden", "review"):
        raise ApiError(400, "Trạng thái không hợp lệ")
    if "genres" in upd:
        from .library import genres
        upd["genres"] = json.dumps(genres.normalize([g for g in upd["genres"] if isinstance(g, str)]), ensure_ascii=False)
    if any(k in upd for k in ("title_vi", "title_en", "overview", "year", "genres")):
        upd["meta_locked"] = 1
    if not upd:
        raise ApiError(400, "Không có gì để sửa")
    upd["updated_at"] = db.now()
    sets = ",".join(f"{k}=?" for k in upd)
    db.x(f"UPDATE titles SET {sets} WHERE id=?", (*upd.values(), tid))
    from .library.scanner import search_text
    t = dict(db.q1("SELECT * FROM titles WHERE id=?", (tid,)))
    db.x("UPDATE titles SET search=? WHERE id=?", (search_text(t), tid))
    db.audit("title_update", request.state.user["id"], {"id": tid, **{k: v for k, v in d.items() if k in allowed}}, ip_of(request))
    return ok()


@route("editor")
async def title_match(request):
    """Gán TMDB ID (sửa nhận diện sai / xác nhận phim trong hàng chờ)."""
    tid = request.path_params["id"]
    d = await body(request)
    try:
        tmdb_id = int(d.get("tmdb_id"))
    except (TypeError, ValueError):
        raise ApiError(400, "TMDB ID phải là số")
    t = db.q1("SELECT kind FROM titles WHERE id=?", (tid,))
    if not t:
        raise ApiError(404, "Không có phim")
    kind = d.get("kind") if d.get("kind") in ("movie", "tv") else t["kind"]
    try:
        db.x("UPDATE titles SET tmdb_id=?, meta_locked=0, status='active' WHERE id=?", (tmdb_id, tid))
        await run_in_threadpool(scanner.apply_tmdb, tid, kind, tmdb_id)
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))
    db.audit("title_match", request.state.user["id"], {"id": tid, "tmdb_id": tmdb_id}, ip_of(request))
    return ok()


@route("editor")
async def title_refresh(request):
    tid = request.path_params["id"]
    t = db.q1("SELECT kind, tmdb_id FROM titles WHERE id=?", (tid,))
    if not t or not t["tmdb_id"]:
        raise ApiError(400, "Phim chưa có TMDB ID")
    try:
        db.x("UPDATE titles SET meta_locked=0 WHERE id=?", (tid,))
        await run_in_threadpool(scanner.apply_tmdb, tid, t["kind"], t["tmdb_id"])
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))
    return ok()


@route("editor")
async def title_tmdb_search(request):
    tid = request.path_params["id"]
    t = db.q1("SELECT kind, title_vi, title_en, year, rel_dir FROM titles WHERE id=?", (tid,))
    q = request.query_params.get("q") or t["title_en"] or t["title_vi"]
    kind = request.query_params.get("kind") or t["kind"]
    try:
        items = await run_in_threadpool(tmdb.search, kind, q, None)
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))
    return ok({"items": items, "query": q})


# ---------- danh mục ----------
@route("editor")
async def categories(request):
    rs = db.q("""SELECT c.*, (SELECT COUNT(*) FROM titles t WHERE t.category_id=c.id AND t.status IN ('active','review')) n
                 FROM categories c ORDER BY kind, sort""")
    out = [dict(r) for r in rs]
    for c in out:
        c["folders"] = _jl(c["folders"], [])
    return ok({"categories": out, "unmapped": scanner.progress.get("stats", {}).get("unmapped_folders", [])})


@route("admin")
async def category_save(request):
    d = await body(request)
    name = (d.get("name") or "").strip()
    if not name:
        raise ApiError(400, "Nhập tên danh mục")
    folders = json.dumps([f.strip() for f in d.get("folders", []) if f.strip()], ensure_ascii=False)
    if d.get("id"):
        db.x("UPDATE categories SET name=?, folders=?, sort=?, kid_safe=? WHERE id=?",
             (name, folders, int(d.get("sort") or 100), int(bool(d.get("kid_safe"))), int(d["id"])))
    else:
        kind = d.get("kind") if d.get("kind") in ("movie", "tv") else "movie"
        slug = security.fold(name).replace(" ", "-")[:40]
        db.x("INSERT INTO categories(kind,slug,name,folders,sort,kid_safe) VALUES(?,?,?,?,?,?)",
             (kind, slug, name, folders, int(d.get("sort") or 100), int(bool(d.get("kid_safe")))))
    db.audit("category_save", request.state.user["id"], d, ip_of(request))
    return ok()


# ---------- người dùng ----------
# thời gian xem của 1 lượt: số giây phát thực (bản ghi mới) hoặc ước lượng từ lúc mở tới lúc đóng (bản ghi cũ, tối đa 4 giờ)
WS = "COALESCE(p.watch_sec, MIN(MAX(0, COALESCE(p.ended_at, p.started_at) - p.started_at), 14400))"
WEEKDAY = ["CN", "T2", "T3", "T4", "T5", "T6", "T7"]


@route("admin")
def user_stats(request):   # luồng phụ (gói ổn định 3)
    """Thống kê chi tiết 1 thành viên: tổng quan, theo ngày/giờ, thể loại, phim, lịch sử, thiết bị, đăng nhập."""
    uid = int(request.path_params["id"])
    u = db.q1("""SELECT id, username, display_name, role, is_active, created_at, last_login_at, expires_at, is_kid
                 FROM users WHERE id=?""", (uid,))
    if not u:
        raise ApiError(404, "Không có tài khoản này")
    try:
        days = min(365, max(7, int(request.query_params.get("days") or 30)))
        page = max(1, int(request.query_params.get("page") or 1))
    except ValueError:
        raise ApiError(400, "Tham số không hợp lệ")
    since = db.now() - days * 86400
    W = f"p.user_id=? AND p.started_at>=?"
    a = (uid, since)
    tot = db.q1(f"""SELECT COUNT(*) n, COALESCE(SUM({WS}),0) sec, COUNT(DISTINCT p.title_id) titles, COALESCE(SUM(p.bytes),0) b,
                    COALESCE(SUM(CASE WHEN p.remote=1 THEN {WS} END),0) remote_sec,
                    COUNT(DISTINCT date(p.started_at,'unixepoch','localtime')) active_days
                    FROM plays p WHERE {W}""", a)
    alltime = db.q1(f"SELECT COUNT(*) n, COALESCE(SUM({WS}),0) sec, MIN(p.started_at) first FROM plays p WHERE p.user_id=?", (uid,))
    finished = db.q1("SELECT COUNT(*) FROM progress WHERE user_id=? AND finished=1 AND updated_at>=?", (uid, since))[0]
    by_day = [dict(r) for r in db.q(f"""SELECT date(p.started_at,'unixepoch','localtime') d, COUNT(*) n, SUM({WS}) sec
                                        FROM plays p WHERE {W} GROUP BY d ORDER BY d""", a)]
    heat = [[0] * 24 for _ in range(7)]
    for r in db.q(f"""SELECT CAST(strftime('%w',p.started_at,'unixepoch','localtime') AS INT) wd,
                      CAST(strftime('%H',p.started_at,'unixepoch','localtime') AS INT) h, SUM({WS}) sec
                      FROM plays p WHERE {W} GROUP BY wd, h""", a):
        heat[r["wd"]][r["h"]] = r["sec"] or 0
    genres = [dict(r) for r in db.q(f"""SELECT j.value g, SUM({WS}) sec, COUNT(DISTINCT p.title_id) titles
                                        FROM plays p JOIN titles t ON t.id=p.title_id, json_each(t.genres) j
                                        WHERE {W} GROUP BY j.value ORDER BY sec DESC LIMIT 12""", a)]
    cats = [dict(r) for r in db.q(f"""SELECT COALESCE(c.name,'Khác') name, SUM({WS}) sec FROM plays p JOIN titles t ON t.id=p.title_id
                                      LEFT JOIN categories c ON c.id=t.category_id WHERE {W} GROUP BY c.id ORDER BY sec DESC LIMIT 12""", a)]
    devices = [dict(r) for r in db.q(f"""SELECT COALESCE(p.device, CASE WHEN p.mode LIKE 'tv-%' THEN 'TV' ELSE 'Không rõ (bản ghi cũ)' END) device,
                                         COUNT(*) n, SUM({WS}) sec, MAX(p.started_at) last FROM plays p WHERE {W}
                                         GROUP BY 1 ORDER BY sec DESC""", a)]
    top = []
    for r in db.q(f"""SELECT t.id, t.kind, t.title_vi, t.year, t.poster, COUNT(*) n, SUM({WS}) sec, MAX(p.started_at) last,
                      COUNT(DISTINCT p.episode_id) eps FROM plays p JOIN titles t ON t.id=p.title_id
                      WHERE {W} GROUP BY t.id ORDER BY sec DESC LIMIT 15""", a):
        it = dict(r)
        it["poster_url"] = catalog.img(it["id"], "poster", it.pop("poster"), 185)
        if it["kind"] == "tv":
            it["eps_total"] = db.q1("SELECT COUNT(*) FROM episodes WHERE title_id=?", (it["id"],))[0]
            it["eps_done"] = db.q1("SELECT COUNT(*) FROM progress WHERE user_id=? AND title_id=? AND finished=1", (uid, it["id"]))[0]
        else:
            pr = db.q1("SELECT position, duration, finished FROM progress WHERE user_id=? AND title_id=?", (uid, it["id"]))
            it["pct"] = 100 if pr and pr["finished"] else round(100 * pr["position"] / pr["duration"]) if pr and pr["duration"] else 0
        top.append(it)
    size = 50
    hist_total = db.q1(f"SELECT COUNT(*) FROM plays p WHERE {W}", a)[0]
    hist = []
    for r in db.q(f"""SELECT p.id, p.started_at, p.ended_at, {WS} sec, p.watch_sec IS NULL approx, p.pos_start, p.pos_end, p.device,
                      p.client, p.ip, p.remote, p.mode, p.height, p.bytes, t.id title_id, t.title_vi, t.kind, f.duration,
                      e.season, e.episode, e.name ep_name
                      FROM plays p LEFT JOIN titles t ON t.id=p.title_id LEFT JOIN episodes e ON e.id=p.episode_id
                      LEFT JOIN files f ON f.id=p.file_id WHERE {W} ORDER BY p.started_at DESC LIMIT ? OFFSET ?""",
                  (*a, size, (page - 1) * size)):
        hist.append(dict(r))
    logins = [dict(r) for r in db.q("""SELECT ts, action, ip FROM audit WHERE user_id=? AND action IN
                                       ('login','login_failed','login_failed_totp','tv_pair','register') ORDER BY ts DESC LIMIT 30""", (uid,))]
    sessions = [{"id": r["token_hash"][:16], "device": web_stream_device(r["user_agent"]), "ip": r["ip"], "created_at": r["created_at"],
                 "last_seen_at": r["last_seen_at"], "kind": _sess_kind(r["user_agent"])}
                for r in db.q("SELECT token_hash, user_agent, ip, created_at, last_seen_at FROM sessions WHERE user_id=? ORDER BY last_seen_at DESC", (uid,))]
    reqs = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM requests WHERE user_id=? AND backlog=0 GROUP BY status", (uid,))}
    return ok({"user": dict(u), "days": days, "total": dict(tot), "alltime": dict(alltime), "finished": finished,
               "by_day": by_day, "heat": heat, "weekday": WEEKDAY, "genres": genres, "categories": cats, "devices": devices,
               "top": top, "history": hist, "history_total": hist_total, "page": page, "size": size,
               "logins": logins, "sessions": sessions, "requests": reqs,
               "streaming": _live(uid)})


def _live(uid):
    """Luồng đang xem của 1 tài khoản (web + TV). Luồng web có sid để quản trị dừng được."""
    web = {x.play_id: x for x in manager.user_sessions(uid)}
    out = []
    for r in db.q("""SELECT p.id, p.client, p.device, p.ip, p.remote, p.mode, p.height, p.pos_end, p.title_id, t.title_vi
                     FROM plays p LEFT JOIN titles t ON t.id=p.title_id WHERE p.user_id=? AND p.ended_at IS NULL
                     AND p.stop_req IS NULL AND COALESCE(p.last_seen, p.started_at) > ?""", (uid, db.now() - 75)):
        x = web.get(r["id"])
        out.append({"id": r["id"], "sid": x.sid if x else None, "title": r["title_vi"], "device": r["device"], "ip": r["ip"], "remote": r["remote"],
                    "mode": (r["mode"] or "").replace("tv-", ""), "height": r["height"], "encoder": x.encoder if x and not x.plan["vcopy"] else None,
                    "position": x.client_pos if x else (r["pos_end"] or 0), "paused": x.paused if x else False})
    return out


def _sess_kind(ua):
    ua = ua or ""
    return "phone" if ua.startswith("HGVM App") else "tv" if ua.startswith("HGVM TV") else "pc" if ua.startswith("HGVM Windows") else "web"


@route("admin")
async def kill_user_session(request):
    """Gỡ 1 thiết bị đang đăng nhập của thành viên (phiên web, TV hoặc app điện thoại) – thiết bị phải đăng nhập lại."""
    uid, sid = request.path_params["id"], request.path_params["sid"]
    r = db.q1("SELECT token_hash, user_agent FROM sessions WHERE user_id=? AND substr(token_hash,1,16)=?", (uid, sid))
    if not r:
        raise ApiError(404, "Không tìm thấy phiên")
    db.x("DELETE FROM sessions WHERE token_hash=?", (r["token_hash"],))
    invalidate_user_cache(uid)
    db.audit("admin_revoke_session", request.state.user["id"], {"user": uid, "device": web_stream_device(r["user_agent"])}, ip_of(request))
    return ok()


def web_stream_device(ua):
    from .stream.api import device_name
    return device_name(ua)


@route("admin")
async def users(request):
    fam = "(SELECT f.id FROM users f WHERE f.id=users.id OR f.parent_id=users.id)"  # tài khoản + các hồ sơ của nó
    rs = db.q("""SELECT id, username, display_name, role, is_active, max_streams, max_remote_height, allowed_categories, is_kid,
                 expires_at, created_at, last_login_at, totp_secret IS NOT NULL AS has_totp,
                 (SELECT MAX(last_seen_at) FROM sessions s WHERE COALESCE(s.account_id, s.user_id)=users.id) AS last_seen,
                 (SELECT COUNT(*) FROM plays p WHERE p.user_id IN {FAM}) AS plays,
                 (SELECT COALESCE(SUM({WS}),0) FROM plays p WHERE p.user_id IN {FAM} AND p.started_at>?) AS watch_30d,
                 (SELECT t.title_vi FROM plays p JOIN titles t ON t.id=p.title_id WHERE p.user_id IN {FAM}
                  ORDER BY p.started_at DESC LIMIT 1) AS last_title
                 FROM users WHERE parent_id IS NULL ORDER BY id""".replace("{WS}", WS).replace("{FAM}", fam), (db.now() - 30 * 86400,))
    out = []
    for r in rs:
        u = dict(r)
        u["allowed_categories"] = _jl(u["allowed_categories"], None)
        u["streaming"] = len(active_plays(u["id"]))
        u["profiles"] = [{"id": p["id"], "name": p["display_name"], "is_kid": bool(p["is_kid"]), "has_pin": bool(p["pin_hash"])}
                         for p in db.q("SELECT id, display_name, is_kid, pin_hash FROM users WHERE parent_id=? ORDER BY profile_sort, id", (u["id"],))]
        out.append(u)
    return ok({"users": out, "default_max_streams": int(db.get_setting("default_max_streams", 2) or 2)})


@route("admin")
async def users_defaults(request):
    d = await body(request)
    try:
        n = int(d.get("default_max_streams"))
    except (TypeError, ValueError):
        raise ApiError(400, "Số thiết bị không hợp lệ")
    if not 1 <= n <= 20:
        raise ApiError(400, "Số thiết bị xem cùng lúc: 1–20")
    db.set_setting("default_max_streams", n)
    if d.get("apply_all"):
        db.x("UPDATE users SET max_streams=? WHERE role<>'admin'", (n,))
    db.audit("users_defaults", request.state.user["id"], d, ip_of(request))
    return ok()


# ---------- nhật ký lỗi ----------
@route("admin")
def errors_list(request):   # luồng phụ (gói ổn định 3)
    p = request.query_params
    st = p.get("status") or "open"
    where, args = [], []
    if st == "open":
        where.append("e.status IN ('new','fixing')")
    elif st in errors_mod.STATUSES:
        where.append("e.status=?")
        args.append(st)
    if p.get("user"):
        where.append("e.user_id=?")
        args.append(int(p["user"]))
    if p.get("kind") in errors_mod.KINDS:
        where.append("e.kind=?")
        args.append(p["kind"])
    w = ("WHERE " + " AND ".join(where)) if where else ""
    rs = db.q(f"""SELECT e.*, u.display_name user_name, u.username, t.title_vi, ep.season, ep.episode
                  FROM app_errors e LEFT JOIN users u ON u.id=e.user_id LEFT JOIN titles t ON t.id=e.title_id
                  LEFT JOIN episodes ep ON ep.id=e.episode_id {w} ORDER BY e.last_at DESC LIMIT 300""", args)
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM app_errors GROUP BY status")}
    return ok({"errors": [dict(r) for r in rs], "counts": counts, "kinds": errors_mod.KINDS})


@route("admin")
async def play_stop(request):
    from .stream.api import stop_play
    pid = int(request.path_params["id"])
    if not stop_play(pid, "Quản trị đã dừng luồng xem này."):
        raise ApiError(404, "Luồng đã kết thúc")
    db.audit("kill_stream", request.state.user["id"], {"play": pid}, ip_of(request))
    return ok()


@route("admin")
async def errors_count(request):
    return ok({"new": errors_mod.new_count()})


@route("admin")
async def error_update(request):
    eid = int(request.path_params["id"])
    d = await body(request)
    if d.get("status") not in errors_mod.STATUSES:
        raise ApiError(400, "Trạng thái không hợp lệ")
    done = d["status"] in ("fixed", "ignored")
    db.x("UPDATE app_errors SET status=?, admin_note=COALESCE(?, admin_note), resolved_at=?, resolved_by=? WHERE id=?",
         (d["status"], (d.get("admin_note") or "").strip()[:1000] or None, db.now() if done else None,
          request.state.user["id"] if done else None, eid))
    return ok()


@route("admin")
async def errors_bulk(request):
    d = await body(request)
    if d.get("status") not in errors_mod.STATUSES:
        raise ApiError(400, "Trạng thái không hợp lệ")
    ids = [int(x) for x in (d.get("ids") or [])][:500]
    if ids:
        done = d["status"] in ("fixed", "ignored")
        db.x(f"UPDATE app_errors SET status=?, resolved_at=?, resolved_by=? WHERE id IN ({','.join('?' * len(ids))})",
             (d["status"], db.now() if done else None, request.state.user["id"] if done else None, *ids))
    return ok()


@route("admin")
async def user_create(request):
    d = await body(request)
    from .auth import USERNAME_RE
    username = (d.get("username") or "").strip()
    if not USERNAME_RE.match(username):
        raise ApiError(400, "Tên đăng nhập 3–32 ký tự: chữ, số, dấu . _ -")
    if len(d.get("password") or "") < 8:
        raise ApiError(400, "Mật khẩu cần ít nhất 8 ký tự")
    if db.q1("SELECT 1 FROM users WHERE username=?", (username,)):
        raise ApiError(400, "Tên đăng nhập đã tồn tại")
    role = d.get("role") if d.get("role") in ("user", "editor", "admin") else "user"
    db.x("INSERT INTO users(username,display_name,pw_hash,role,is_kid,created_at,max_streams) VALUES(?,?,?,?,?,?,?)",
         (username, d.get("display_name") or username, security.hash_password(d["password"]), role, int(bool(d.get("is_kid"))), db.now(),
          int(db.get_setting("default_max_streams", 2) or 2)))
    db.audit("user_create", request.state.user["id"], {"username": username, "role": role}, ip_of(request))
    return ok()


@route("admin")
async def user_update(request):
    uid = int(request.path_params["id"])
    me = request.state.user
    d = await body(request)
    upd = {}
    for k in ("display_name", "role", "is_active", "max_streams", "max_remote_height", "is_kid", "expires_at"):
        if k in d:
            upd[k] = d[k]
    if "max_streams" in upd:
        try:
            upd["max_streams"] = int(upd["max_streams"])
        except (TypeError, ValueError):
            raise ApiError(400, "Số thiết bị không hợp lệ")
        if not 1 <= upd["max_streams"] <= 20:
            raise ApiError(400, "Số thiết bị xem cùng lúc: 1–20")
    if "role" in upd and upd["role"] not in ("user", "editor", "admin"):
        raise ApiError(400, "Vai trò không hợp lệ")
    if uid == me["id"] and (upd.get("role", "admin") != "admin" or upd.get("is_active", 1) in (0, False)):
        raise ApiError(400, "Không thể tự hạ quyền hoặc tự khoá chính mình")
    if "allowed_categories" in d:
        ac = d["allowed_categories"]
        upd["allowed_categories"] = json.dumps([int(x) for x in ac]) if isinstance(ac, list) else None
    if d.get("password"):
        if len(d["password"]) < 8:
            raise ApiError(400, "Mật khẩu cần ít nhất 8 ký tự")
        upd["pw_hash"] = security.hash_password(d["password"])
    if d.get("reset_totp"):
        upd["totp_secret"] = None
    if upd:
        sets = ",".join(f"{k}=?" for k in upd)
        db.x(f"UPDATE users SET {sets} WHERE id=?", (*upd.values(), uid))
    if d.get("password") or d.get("is_active") in (0, False) or d.get("logout_all"):
        db.x("DELETE FROM sessions WHERE user_id=?", (uid,))
        manager.close_user(uid)
    invalidate_user_cache(uid)
    db.audit("user_update", me["id"], {"id": uid, **{k: v for k, v in d.items() if k != "password"}}, ip_of(request))
    return ok()


@route("admin")
async def user_delete(request):
    uid = int(request.path_params["id"])
    if uid == request.state.user["id"]:
        raise ApiError(400, "Không thể xoá chính mình")
    manager.close_user(uid)
    db.x("DELETE FROM users WHERE id=?", (uid,))
    invalidate_user_cache(uid)
    db.audit("user_delete", request.state.user["id"], {"id": uid}, ip_of(request))
    return ok()


@route("admin")
async def invites(request):
    rs = db.q("""SELECT i.*, u.username AS used_by_name FROM invites i LEFT JOIN users u ON u.id=i.used_by
                 ORDER BY i.created_at DESC LIMIT 100""")
    return ok({"invites": [dict(r) for r in rs]})


@route("admin")
async def invite_create(request):
    d = await body(request)
    code = secrets.token_urlsafe(12)
    days = max(1, min(30, int(d.get("days") or 7)))
    role = d.get("role") if d.get("role") in ("user", "editor") else "user"
    db.x("INSERT INTO invites(code,role,note,created_by,created_at,expires_at) VALUES(?,?,?,?,?,?)",
         (code, role, (d.get("note") or "")[:100], request.state.user["id"], db.now(), db.now() + days * 86400))
    db.audit("invite_create", request.state.user["id"], {"role": role, "note": d.get("note")}, ip_of(request))
    return ok({"code": code, "path": f"/invite/{code}"})


@route("admin")
async def invite_delete(request):
    db.x("DELETE FROM invites WHERE code=? AND used_by IS NULL", (request.path_params["code"],))
    return ok()


# ---------- yêu cầu phim ----------
@route("editor")
def requests_all(request):   # luồng phụ (gói ổn định 3)
    """Yêu cầu gộp theo phim (loại + mã TMDB, hoặc tên nếu không có mã), kèm các nguồn cloud tìm được và việc tải."""
    backlog = int(request.query_params.get("scope") == "backlog")
    st = request.query_params.get("status") or ""
    where, params = "r.backlog=?", [backlog]
    if st in ("pending", "approved", "available", "rejected"):
        where += " AND r.status=?"
        params.append(st)
    if st == "pending":
        where += " AND r.hold=0"
    elif st == "hold":
        where += " AND r.status='pending' AND r.hold=1"
    if backlog and st == "pending":  # đã tìm nguồn nhưng chưa khớp chính xác (chờ chọn) lên trước
        order = "(r.candidates IS NULL), r.id"
    else:
        order = "r.created_at DESC, r.id"
    rs = db.q(f"""SELECT r.*, COALESCE(u.display_name, u.username) AS user FROM requests r JOIN users u ON u.id=r.user_id
                  WHERE {where} ORDER BY {order} LIMIT {300 if backlog else 1000}""", params)
    counts = {f"{'backlog' if r['backlog'] else 'member'}:{r['status']}": r["n"]
              for r in db.q("""SELECT backlog, CASE WHEN status='pending' AND hold=1 THEN 'hold' ELSE status END AS status,
                               COUNT(DISTINCT kind || ':' || COALESCE(tmdb_id, title)) n FROM requests GROUP BY 1, 2""")}
    jobs = {}
    for j in db.q("SELECT * FROM fetch_jobs ORDER BY id"):
        jobs[j["req_key"]] = j  # việc mới nhất của mỗi phim
    groups = {}
    for r in rs:
        key = f"{r['kind']}:{r['tmdb_id']}" if r["tmdb_id"] else f"name:{r['kind']}:{security.fold(r['title'])}"
        g = groups.get(key)
        if not g:
            g = groups[key] = {"key": key, "kind": r["kind"], "tmdb_id": r["tmdb_id"], "title": r["title"], "year": r["year"],
                               "poster_url": r["poster_url"], "ids": [], "users": [], "notes": [], "statuses": [],
                               "first_at": r["created_at"], "last_at": r["created_at"], "title_id": None,
                               "candidates": None, "resolved_at": None, "job": _job(jobs.get(key)), "hold": 0, "hold_note": None}
        g["ids"].append(r["id"])
        g["statuses"].append(r["status"])
        if r["user"] not in g["users"]:
            g["users"].append(r["user"])
        if r["note"]:
            g["notes"].append(f"{r['user']}: {r['note']}")
        g["first_at"] = min(g["first_at"], r["created_at"])
        g["title_id"] = g["title_id"] or r["title_id"]
        if r["status"] == "pending" and r["hold"]:
            g["hold"], g["hold_note"] = 1, r["hold_note"]
        if r["candidates"] and g["candidates"] is None:
            g["candidates"] = _jl(r["candidates"], [])
            g["resolved_at"] = r["resolved_at"]
    items = []
    for g in groups.values():
        st = g.pop("statuses")
        g["status"] = next((s for s in ("pending", "approved", "available", "rejected") if s in st), st[0])
        g["count"] = len(g["users"])
        items.append(g)
    order = {"pending": 0, "approved": 1, "available": 2, "rejected": 3}
    if not backlog:
        items.sort(key=lambda g: (order.get(g["status"], 9), -g["count"], -g["last_at"]))
    return ok({"items": items, "counts": counts, "cloud": cloud.index_status(), "auto": config.settings.cloud_auto,
               "backlog": {"active": config.settings.backlog_active, "gb_day": config.settings.backlog_gb_day},
               "categories": {"movie": cloud.MOVIE_CATS, "tv": cloud.TV_CATS}})


def _job(j):
    if not j:
        return None
    d = {k: j[k] for k in ("id", "kind", "tmdb_id", "title", "year", "source", "rel", "category", "dest_name", "quality",
                           "auto", "by_user", "backlog", "upgrade", "status", "files_done", "bytes_done", "bytes_total", "error",
                           "created_at", "updated_at", "finished_at")}
    files = _jl(j["files"], [])
    d["files_total"] = len(files)
    d["episodes"] = len({f["ep"] for f in files if f.get("ep")})
    return d


@route("editor")
async def request_resolve(request):
    """Tìm lại nguồn cloud cho một phim ngay (đọc chất lượng từng nguồn – có thể mất vài chục giây)."""
    d = await body(request)
    kind, tid = d.get("kind"), int(d.get("tmdb_id") or 0)
    if kind not in ("movie", "tv") or not tid:
        raise ApiError(400, "Thiếu mã TMDB")
    if not cloud.mounted():
        raise ApiError(503, "Máy đầu não hiện tại chưa mount nguồn cloud – chưa tìm nguồn được (kết quả cũ giữ nguyên)")
    try:
        cands, _ = await run_in_threadpool(cloud.resolve, kind, tid)
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))
    db.x("UPDATE requests SET candidates=?, resolved_at=? WHERE kind=? AND tmdb_id=?",
         (json.dumps(cands, ensure_ascii=False), db.now(), kind, tid))
    return ok({"candidates": cands})


@route("admin")
async def request_reject_source(request):
    """Xác nhận một nguồn cloud KHÔNG đúng phim (undo=true để bỏ). Không bao giờ tự tải nguồn đó cho phim này."""
    d = await body(request)
    kind, tid = d.get("kind"), int(d.get("tmdb_id") or 0)
    if kind not in ("movie", "tv") or not tid or not d.get("source") or not d.get("rel"):
        raise ApiError(400, "Thiếu thông tin nguồn")
    cands = cloud.reject_source(kind, tid, str(d["source"]), str(d["rel"]), request.state.user["username"], bool(d.get("undo")))
    db.audit("cloud_reject" if not d.get("undo") else "cloud_unreject", request.state.user["id"],
             {"kind": kind, "tmdb_id": tid, "source": d["source"], "rel": d["rel"]}, ip_of(request))
    return ok({"candidates": cands})


@route("admin")
async def request_hold(request):
    """Chuyển yêu cầu sang "Xử lý sau" (hoặc đưa lại hàng chờ)."""
    d = await body(request)
    kind, tid = d.get("kind"), int(d.get("tmdb_id") or 0)
    if kind not in ("movie", "tv") or not tid:
        raise ApiError(400, "Thiếu mã TMDB")
    hold = bool(d.get("hold"))
    cloud.set_hold(kind, tid, hold, (str(d.get("note") or "").strip()[:200] or "Quản trị chuyển sang xử lý sau") if hold else None)
    if not hold:  # đưa lại hàng chờ -> tìm nguồn lại ngay lượt sau
        db.x("UPDATE requests SET resolved_at=NULL WHERE kind=? AND tmdb_id=? AND status='pending'", (kind, tid))
    db.audit("request_hold", request.state.user["id"], {"kind": kind, "tmdb_id": tid, "hold": hold}, ip_of(request))
    return ok()


# ---------- dọn phim đã xem ----------
@route("admin")
async def cleanup_get(request):
    return ok(await run_in_threadpool(cleanup.overview))


@route("admin")
async def cleanup_post(request):
    """{settings:{…}} | {keep: title_id, value} | {restore: id} | {cancel: id} | {run: true}"""
    d = await body(request)
    uid = request.state.user["id"]
    try:
        if isinstance(d.get("settings"), dict):
            cleanup.save_settings(d["settings"])
            db.audit("cleanup_settings", uid, d["settings"], ip_of(request))
        if d.get("keep"):
            cleanup.set_keep(str(d["keep"]), bool(d.get("value", True)))
            db.audit("cleanup_keep", uid, {"title": d["keep"], "keep": bool(d.get("value", True))}, ip_of(request))
        if d.get("restore"):
            cleanup.restore(int(d["restore"]))
            db.audit("cleanup_restore", uid, {"id": int(d["restore"])}, ip_of(request))
        if d.get("cancel"):
            cleanup.cancel(int(d["cancel"]))
            db.audit("cleanup_cancel", uid, {"id": int(d["cancel"])}, ip_of(request))
        if d.get("decide"):
            from .library import libclean
            only = [int(x) for x in d["only"]] if isinstance(d.get("only"), list) else None
            await run_in_threadpool(libclean.decide, int(d["decide"]), bool(d.get("ok")),
                                    "web:" + (request.state.user.get("username") or str(uid)), only)
        if d.get("run"):
            await run_in_threadpool(cleanup.tick, True)
    except ValueError as e:
        raise ApiError(400, str(e))
    return ok(await run_in_threadpool(cleanup.overview))


@route("editor")
async def novi_list(request):
    """Phim trong thư viện thiếu tiếng Việt (không thuyết minh, không phụ đề Việt) – chờ quản trị xác nhận."""
    from .library import viet
    confirmed = request.query_params.get("confirmed") == "1"
    items = await run_in_threadpool(viet.missing, confirmed)
    for it in items:
        it["poster_url"] = catalog.img(it["title_id"], "poster", it.pop("poster"), 185)
    left = db.q1("SELECT COUNT(*) FROM files WHERE status='active' AND vi_checked_at IS NULL")[0]
    return ok({"items": items, "unchecked": left, "categories": {"movie": cloud.MOVIE_CATS, "tv": cloud.TV_CATS},
               "upgrade": cloud.upgrade_stats()})


@route("admin")
async def novi_confirm(request):
    """Quản trị xác nhận giữ nguyên phim thiếu tiếng Việt (ok=true) hoặc đưa lại danh sách cần xử lý."""
    tid = request.path_params["id"]
    d = await body(request)
    keep = bool(d.get("ok"))
    note = (str(d.get("note") or "").strip()[:200] or "Quản trị xác nhận giữ nguyên") if keep else None
    db.x("UPDATE titles SET vi_ok=?, vi_note=? WHERE id=?", (int(keep), note, tid))
    db.audit("novi_confirm", request.state.user["id"], {"title": tid, "ok": keep, "note": note}, ip_of(request))
    return ok()


@route("editor")
def fetch_jobs(request):   # luồng phụ (gói ổn định 3)
    rs = db.q("SELECT * FROM fetch_jobs ORDER BY CASE WHEN status IN ('preparing','queued','copying','importing') THEN 0 ELSE 1 END, id DESC LIMIT 50")
    q = cloud.backlog_quota()
    return ok({"jobs": [_job(j) for j in rs], "runner": cloud.runner_state(),
               "quota": [{"source": k, "until": v["until"], "why": v["why"]} for k, v in cloud.quota_paused().items()],
               "backlog_quota": {"used_gb": round(q["used"] / 1e9), "cap_gb": round(q["cap"] / 1e9), "resume_at": q["resume_at"]}})


@route("admin")
async def fetch_create(request):
    """Quản trị chọn một nguồn -> tạo việc tải (chép về Download-new rồi chạy nhập phim)."""
    d = await body(request)
    kind, tid = d.get("kind"), int(d.get("tmdb_id") or 0)
    if kind not in ("movie", "tv") or not tid:
        raise ApiError(400, "Thiếu mã TMDB")
    try:
        jid = await run_in_threadpool(cloud.create_job, kind, tid, str(d.get("source") or ""), str(d.get("rel") or ""),
                                      d.get("category") or None, False, request.state.user["username"], None,
                                      bool(d.get("replace")))
    except (ValueError, OSError, tmdb.TmdbError) as e:
        raise ApiError(400, str(e))
    db.audit("fetch_create", request.state.user["id"], {"job": jid, "source": d.get("source"), "rel": d.get("rel")},
             ip_of(request))
    return ok({"id": jid})


@route("admin")
async def fetch_action(request):
    jid, action = request.path_params["id"], request.path_params["action"]
    j = db.q1("SELECT * FROM fetch_jobs WHERE id=?", (jid,))
    if not j:
        raise ApiError(404, "Không có việc tải này")
    if action == "cancel":
        if j["status"] not in ("queued", "copying", "importing", "error"):
            raise ApiError(409, "Việc này đã xong")
        db.x("UPDATE fetch_jobs SET status='cancelled', updated_at=?, finished_at=? WHERE id=?", (db.now(), db.now(), jid))
    elif action == "retry":
        if j["status"] != "error":
            raise ApiError(409, "Chỉ thử lại được việc bị lỗi")
        if cloud.active_job(j["req_key"]):
            raise ApiError(409, "Phim này đang có việc tải khác")
        db.x("UPDATE fetch_jobs SET status='queued', error=NULL, updated_at=?, finished_at=NULL WHERE id=?", (db.now(), jid))
    else:
        raise ApiError(404, "Không rõ thao tác")
    cloud.export_queue()
    db.audit("fetch_" + action, request.state.user["id"], {"job": jid}, ip_of(request))
    return ok()


@route("editor")
async def request_update(request):
    d = await body(request)
    if d.get("status") not in ("pending", "approved", "rejected", "available"):
        raise ApiError(400, "Trạng thái không hợp lệ")
    ids = [int(i) for i in (d.get("ids") or [request.path_params["id"]])]
    for i in ids:
        db.x("UPDATE requests SET status=?, updated_at=?, seen_at=NULL WHERE id=?", (d["status"], db.now(), i))
    if d["status"] == "available":
        wishes.fulfill()  # gắn phim nếu đã có trong thư viện
    db.audit("request_update", request.state.user["id"], {"ids": ids, "status": d["status"]}, ip_of(request))
    return ok()


@route("editor")
async def cloud_reindex(request):
    import threading
    threading.Thread(target=cloud.index_refresh, daemon=True, name="cloud-index").start()
    return ok()


# ---------- kho phim TMDB (mục Khám phá) ----------
@route("editor")
async def discover_status(request):
    return ok(discover.status())


@route("admin")
async def discover_run(request):
    if not tmdb.enabled():
        raise ApiError(400, "Chưa cấu hình TMDB")
    return ok({"started": discover.start()})


@route("editor")
async def discover_hide(request):
    """Ẩn/hiện một phim trong mục Khám phá (phim không phù hợp gia đình…)."""
    d = await body(request)
    n = db.x("UPDATE discover SET hidden=? WHERE kind=? AND tmdb_id=?",
             (1 if d.get("hidden", True) else 0, d.get("kind"), int(d.get("tmdb_id") or 0))).rowcount
    if not n:
        raise ApiError(404, "Phim không có trong kho Khám phá")
    db.audit("discover_hide", request.state.user["id"], d, ip_of(request))
    return ok()


# ---------- cài đặt ----------
@route("admin")
async def settings_get(request):
    key, tok = tmdb.credentials()
    s = config.settings
    return ok({
        "tmdb_configured": bool(key or tok), "tmdb_from_env": bool(s.tmdb_api_key or s.tmdb_token),
        "webhook_secret": bool(s.webhook_secret or db.get_setting("webhook_secret")),
        "env": {"roots": s.roots, "movie_dirs": s.movie_dirs, "tv_dirs": s.tv_dirs, "hwaccel": s.hwaccel,
                "remote_max_kbps": s.remote_max_bitrate, "max_transcodes": s.max_transcodes, "max_ahead": s.max_ahead_seconds,
                "seg_token_ttl": s.seg_token_ttl, "scan_interval_min": s.scan_interval_min, "full_scan_hour": s.full_scan_hour,
                "lan_cidrs": [str(n) for n in s.lan_nets], "admin_cidrs": [str(n) for n in s.admin_nets]},
        "encoder": encoders.info(),
    })


@route("admin")
async def settings_save(request):
    d = await body(request)
    if "tmdb_api_key" in d:
        db.set_setting("tmdb_api_key", (d["tmdb_api_key"] or "").strip() or None)
    if "tmdb_token" in d:
        db.set_setting("tmdb_token", (d["tmdb_token"] or "").strip() or None)
    out = {}
    if d.get("new_webhook_secret"):
        sec = secrets.token_urlsafe(24)
        db.set_setting("webhook_secret", sec)
        out["webhook_secret"] = sec
    db.audit("settings_save", request.state.user["id"], {k: ("***" if "tmdb" in k else v) for k, v in d.items()}, ip_of(request))
    return ok(out or None)


# ---------- trang chủ: thứ tự hàng, ẩn hàng, bộ sưu tập, phim ghim banner ----------
STATIC_ROWS = [("continue", "Xem tiếp (riêng từng hồ sơ)"), ("watchlist", "Danh sách của tôi"), ("hot", "Đang hot trên các nền tảng"),
               ("new-movies", "Phim lẻ mới thêm"), ("new-tv", "Phim bộ mới cập nhật"),
               ("youtube", "YouTube (video & nhạc đã lưu)"), ("explore", "Khám phá thêm (phim chưa có)")]


def _home_rows():
    rows = list(STATIC_ROWS)
    rows += [(f"col-{c['id']}", f"Bộ sưu tập: {c['title']}") for c in db.get_setting("home_collections") or []]
    rows += [("cat-" + c["slug"], f"Danh mục: {c['name']}") for c in db.q("SELECT slug, name FROM categories ORDER BY kind, sort")
             if c["slug"] not in ("am-nhac", "karaoke", "youtube-video")]   # gộp vào hàng "youtube"
    lay = db.get_setting("home_layout") or {}
    order = {k: i for i, k in enumerate(lay.get("order") or [])}
    rows = [r for _, r in sorted(enumerate(rows), key=lambda x: order.get(x[1][0], len(order) + x[0]))]
    hidden = set(lay.get("hidden") or [])
    return [{"key": k, "title": t, "hidden": k in hidden} for k, t in rows]


@route("admin")
async def home_config(request):
    cols = []
    for c in db.get_setting("home_collections") or []:
        ids = c.get("title_ids") or []
        rs = {r["id"]: card(r) for r in db.q(CARD_SQL + f" WHERE t.id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
        cols.append({**c, "items": [rs[i] for i in ids if i in rs]})
    featured = [card(r) for r in db.q(CARD_SQL + " WHERE t.featured=1 ORDER BY t.updated_at DESC")]
    return ok({"rows": _home_rows(), "collections": cols, "featured": featured})


@route("admin")
async def home_layout_save(request):
    d = await body(request)
    keys = {r["key"] for r in _home_rows()}
    order = [k for k in d.get("order") or [] if k in keys]
    hidden = [k for k in d.get("hidden") or [] if k in keys]
    db.set_setting("home_layout", {"order": order, "hidden": hidden})
    db.audit("home_layout", request.state.user["id"], {"hidden": hidden}, ip_of(request))
    return ok()


@route("admin")
async def home_collection_save(request):
    d = await body(request)
    title = (d.get("title") or "").strip()[:80]
    if not title:
        raise ApiError(400, "Nhập tên bộ sưu tập")
    ids = [i for i in (d.get("title_ids") or []) if isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9_-]{3,40}", i)][:60]
    ids = list(dict.fromkeys(ids))
    cols = db.get_setting("home_collections") or []
    cid = d.get("id")
    c = next((c for c in cols if c["id"] == cid), None) if cid else None
    if c is None:
        c = {"id": secrets.token_hex(4)}
        cols.append(c)
    c.update(title=title, subtitle=(d.get("subtitle") or "").strip()[:120] or None, title_ids=ids)
    db.set_setting("home_collections", cols)
    db.audit("home_collection", request.state.user["id"], {"title": title, "n": len(ids)}, ip_of(request))
    return ok({"id": c["id"]})


@route("admin")
async def home_collection_delete(request):
    cid = request.path_params["cid"]
    db.set_setting("home_collections", [c for c in db.get_setting("home_collections") or [] if c["id"] != cid])
    return ok()


# ---------- sao lưu database ----------
@route("admin")
async def backups_list(request):
    from . import backup
    return ok({"items": backup.list_backups(), "keep": backup.keep_count(), "hour": backup.backup_hour(),
               "running": backup.state["running"], "last_error": backup.state["last_error"],
               "dir": "data/backups"})


@route("admin")
async def backup_create(request):
    from . import backup
    if backup.state["running"]:
        raise ApiError(409, "Đang sao lưu, đợi chút")
    try:
        b = await run_in_threadpool(backup.create, "thu-cong")
    except Exception as e:
        raise ApiError(500, f"Sao lưu lỗi: {e}")
    db.audit("backup_create", request.state.user["id"], {"name": b["name"]}, ip_of(request))
    return ok(b)


@route("admin")
async def backup_restore(request):
    from . import backup
    d = await body(request)
    name = d.get("name") or ""
    if d.get("confirm") != "KHOI PHUC":
        raise ApiError(400, "Gõ KHOI PHUC để xác nhận")
    uid = request.state.user["id"]
    try:
        r = await run_in_threadpool(backup.restore, name)
    except FileNotFoundError as e:
        raise ApiError(404, str(e))
    except Exception as e:
        raise ApiError(500, f"Khôi phục lỗi: {e}")
    from .web import invalidate_user_cache
    invalidate_user_cache()
    db.audit("backup_restore", uid if db.q1("SELECT 1 FROM users WHERE id=?", (uid,)) else None, {"name": name}, ip_of(request))
    return ok(r)


@route("admin")
async def backup_download(request):
    from starlette.responses import FileResponse
    from . import backup
    name = request.path_params["name"]
    try:
        p = backup._path(name)
    except ValueError as e:
        raise ApiError(400, str(e))
    if not os.path.exists(p):
        raise ApiError(404, "Không thấy bản sao lưu")
    db.audit("backup_download", request.state.user["id"], {"name": name}, ip_of(request))
    return FileResponse(p, filename=name, media_type="application/gzip", headers={"Cache-Control": "no-store"})


# ---------- Telegram ----------
@route("admin")
async def telegram_get(request):
    from . import notify
    tok, chat = notify.creds()
    ev = db.get_setting("telegram_events") or {}
    return ok({"configured": bool(tok and chat), "has_token": bool(tok), "chat": chat or "",
               "from_env": bool(config.settings.telegram_token) and not db.get_setting("telegram_token"),
               "events": [{"key": k, "label": lbl, "on": bool(ev.get(k, dft))} for k, (lbl, dft) in notify.EVENTS.items()]})


@route("admin")
async def telegram_save(request):
    from . import notify
    d = await body(request)
    if "token" in d and (d["token"] or "").strip():
        tok = d["token"].strip()
        if not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{20,}", tok):
            raise ApiError(400, "Token bot không đúng dạng (vd. 123456789:AA…)")
        db.set_setting("telegram_token", tok)
    if d.get("clear"):
        db.set_setting("telegram_token", None)
        db.set_setting("telegram_chat", None)
    if "chat" in d:
        chat = str(d["chat"] or "").strip()
        if chat and not re.fullmatch(r"-?\d{3,20}|@[A-Za-z0-9_]{4,64}", chat):
            raise ApiError(400, "Chat ID không đúng dạng")
        db.set_setting("telegram_chat", chat or None)
    if isinstance(d.get("events"), dict):
        db.set_setting("telegram_events", {k: bool(v) for k, v in d["events"].items() if k in notify.EVENTS})
    db.audit("settings_save", request.state.user["id"], {"telegram": [k for k in d if k != "token"] + (["token"] if d.get("token") else [])},
             ip_of(request))
    return ok()


@route("admin")
async def telegram_test(request):
    from . import notify
    good, err = await run_in_threadpool(notify.send_now, f"{config.settings.site_name}: ✅ Thử thông báo từ trang quản trị – đã kết nối.")
    if not good:
        raise ApiError(502, f"Gửi không được: {err}")
    return ok()


@route("admin")
async def telegram_chats(request):
    from . import notify
    good, err, chats = await run_in_threadpool(notify.find_chats)
    if not good:
        raise ApiError(502, err)
    return ok({"chats": chats})


@route("admin")
async def tmdb_test(request):
    try:
        r = await run_in_threadpool(tmdb.get, "/configuration", None, 0, False)
        return ok({"ok": True, "images": bool(r.get("images"))})
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))


@route("admin")
async def encoder_detect(request):
    enc = await run_in_threadpool(encoders.detect, True)
    return ok({"encoder": enc, **encoders.info()})


@route("admin")
async def audit(request):
    page = max(1, int(request.query_params.get("page") or 1))
    action = request.query_params.get("action")
    where, args = "", []
    if action:
        where, args = "WHERE a.action=?", [action]
    rs = db.q(f"""SELECT a.*, u.username FROM audit a LEFT JOIN users u ON u.id=a.user_id {where}
                  ORDER BY a.id DESC LIMIT 100 OFFSET ?""", (*args, (page - 1) * 100))
    return ok({"items": [dict(r) for r in rs]})


@route("admin")
async def cache_clear(request):
    def clear():
        for sub in ("tmdb", "subs"):
            shutil.rmtree(os.path.join(config.settings.cache_dir, sub), ignore_errors=True)
    await run_in_threadpool(clear)
    return ok()


routes = [
    Route("/api/admin/overview", overview),
    Route("/api/admin/home", home_config),
    Route("/api/admin/home/layout", home_layout_save, methods=["POST"]),
    Route("/api/admin/home/collections", home_collection_save, methods=["POST"]),
    Route("/api/admin/home/collections/{cid}", home_collection_delete, methods=["DELETE"]),
    Route("/api/admin/backups", backups_list),
    Route("/api/admin/backups", backup_create, methods=["POST"]),
    Route("/api/admin/backups/restore", backup_restore, methods=["POST"]),
    Route("/api/admin/backups/{name}", backup_download),
    Route("/api/admin/telegram", telegram_get),
    Route("/api/admin/telegram", telegram_save, methods=["POST"]),
    Route("/api/admin/telegram/test", telegram_test, methods=["POST"]),
    Route("/api/admin/telegram/chats", telegram_chats),
    Route("/api/admin/sessions", sessions),
    Route("/api/admin/tunnel", tunnel_requests),
    Route("/api/admin/tunnel/{rid}", tunnel_decide, methods=["POST"]),
    Route("/api/admin/sessions/{sid}", kill_session, methods=["DELETE"]),
    Route("/api/admin/scan", scan_start, methods=["POST"]),
    Route("/api/admin/scan", scan_status),
    Route("/api/hooks/scan", hook_scan, methods=["POST"]),
    Route("/api/admin/titles", titles),
    Route("/api/admin/titles/{id}", title_admin_detail),
    Route("/api/admin/titles/{id}", title_update, methods=["PATCH"]),
    Route("/api/admin/titles/{id}/match", title_match, methods=["POST"]),
    Route("/api/admin/titles/{id}/refresh", title_refresh, methods=["POST"]),
    Route("/api/admin/titles/{id}/tmdb-search", title_tmdb_search),
    Route("/api/admin/categories", categories),
    Route("/api/admin/categories", category_save, methods=["POST"]),
    Route("/api/admin/users", users),
    Route("/api/admin/users", user_create, methods=["POST"]),
    Route("/api/admin/users/{id:int}", user_update, methods=["PATCH"]),
    Route("/api/admin/users/{id:int}/stats", user_stats),
    Route("/api/admin/users/{id:int}/sessions/{sid}", kill_user_session, methods=["DELETE"]),
    Route("/api/admin/users/defaults", users_defaults, methods=["POST"]),
    Route("/api/admin/errors", errors_list),
    Route("/api/admin/errors/bulk", errors_bulk, methods=["POST"]),
    Route("/api/admin/errors/count", errors_count),
    Route("/api/admin/plays/{id:int}/stop", play_stop, methods=["POST"]),
    Route("/api/admin/errors/{id:int}", error_update, methods=["PATCH"]),
    Route("/api/admin/users/{id:int}", user_delete, methods=["DELETE"]),
    Route("/api/admin/invites", invites),
    Route("/api/admin/invites", invite_create, methods=["POST"]),
    Route("/api/admin/invites/{code}", invite_delete, methods=["DELETE"]),
    Route("/api/admin/requests", requests_all),
    Route("/api/admin/requests/{id:int}", request_update, methods=["PATCH"]),
    Route("/api/admin/requests/cloud", cloud_reindex, methods=["POST"]),
    Route("/api/admin/requests/resolve", request_resolve, methods=["POST"]),
    Route("/api/admin/requests/reject-source", request_reject_source, methods=["POST"]),
    Route("/api/admin/requests/hold", request_hold, methods=["POST"]),
    Route("/api/admin/cleanup", cleanup_get),
    Route("/api/admin/cleanup", cleanup_post, methods=["POST"]),
    Route("/api/admin/novi", novi_list),
    Route("/api/admin/novi/{id}", novi_confirm, methods=["POST"]),
    Route("/api/admin/fetch", fetch_jobs),
    Route("/api/admin/fetch", fetch_create, methods=["POST"]),
    Route("/api/admin/fetch/{id:int}/{action}", fetch_action, methods=["POST"]),
    Route("/api/admin/discover", discover_status),
    Route("/api/admin/discover/run", discover_run, methods=["POST"]),
    Route("/api/admin/discover/hide", discover_hide, methods=["POST"]),
    Route("/api/admin/settings", settings_get),
    Route("/api/admin/settings", settings_save, methods=["POST"]),
    Route("/api/admin/tmdb-test", tmdb_test, methods=["POST"]),
    Route("/api/admin/encoders/detect", encoder_detect, methods=["POST"]),
    Route("/api/admin/translate", translate_kick, methods=["POST"]),
    Route("/api/admin/audit", audit),
    Route("/api/admin/import", import_status),
    Route("/api/admin/import/run", import_run, methods=["POST"]),
    Route("/api/admin/import/stop", import_stop, methods=["POST"]),
    Route("/api/admin/cache/clear", cache_clear, methods=["POST"]),
]
