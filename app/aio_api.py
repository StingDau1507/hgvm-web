"""API AIOStreams: cấu hình (quản trị), danh sách nguồn cho phim/tập, phát (thẳng hoặc qua máy chủ), phụ đề, tiến độ."""
import json
import logging
import os
import time

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from . import access, aio, config, db, security
from .library import parse, probe
from .web import ApiError, body, ip_of, ok, route

log = logging.getLogger("hgvm.aio")


def _api_err(e: aio.AioError):
    return ApiError(e.status, e.message, e.state)


# ---------- quản trị ----------
def _admin_view(extra=None):
    c = aio.conf()
    return {"enabled": c["enabled"], "configured": bool(c["url"]), "url_masked": aio.mask(c["url"]), "mode": c["mode"],
            "from_env": c["from_env"], "timeout": config.settings.aio_timeout,
            "auto": db.get_setting("aio_auto") is None or bool(db.get_setting("aio_auto")), **(extra or {})}


@route("admin")
async def admin_get(request):
    return ok(_admin_view())


@route("admin")
async def admin_save(request):
    d = await body(request)
    if "url" in d and (d["url"] or "").strip():
        try:
            url = aio.check_url(d["url"])
        except aio.AioError as e:
            raise _api_err(e)
        db.set_setting("aio_manifest", url)
    if d.get("clear"):
        db.set_setting("aio_manifest", None)
    if "enabled" in d:
        db.set_setting("aio_enabled", bool(d["enabled"]))
    if "auto" in d:
        db.set_setting("aio_auto", bool(d["auto"]))
    if d.get("mode") in ("direct", "server"):
        db.set_setting("aio_mode", d["mode"])
    db.audit("aio_settings", request.state.user["id"],
             {"enabled": d.get("enabled"), "mode": d.get("mode"), "auto": d.get("auto"), "url": "***" if d.get("url") else None, "clear": bool(d.get("clear"))},
             ip_of(request))
    return ok(_admin_view())


@route("admin")
async def admin_test(request):
    """Kiểm tra kết nối: đọc manifest (URL mới nhập, hoặc URL đã lưu) -> resources/types/idPrefixes/catalogs."""
    d = await body(request)
    url = None
    try:
        if (d.get("url") or "").strip():
            url = aio.check_url(d["url"])
        t0 = time.time()
        # URL mới nhập (chưa lưu) hoặc URL đã lưu; chỉ gọi đúng host của URL đó
        m = await run_in_threadpool(aio.manifest, True, url)
        ms = int((time.time() - t0) * 1000)
    except aio.AioError as e:
        return JSONResponse({"ok": False, "state": e.state, "error": e.message}, status_code=200)
    info = aio.summary(m)
    warn = []
    if not info["stream"]:
        warn.append("Addon không công bố resource 'stream' – không lấy được nguồn phát")
    st = next((r for r in info["resources"] if r["name"] == "stream"), None)
    if st and st["types"] and not {"movie", "series"} & set(st["types"]):
        warn.append("Resource 'stream' không hỗ trợ movie/series")
    if st and st["idPrefixes"] is not None and not any(p in ("tt", "tmdb:", "tmdb") for p in st["idPrefixes"]):
        warn.append("Addon không nhận mã IMDb (tt…) hay TMDB – phim trong thư viện sẽ không có nguồn")
    return ok({"ok": True, "ms": ms, "manifest": info, "warnings": warn})


# ---------- người xem ----------
@route()
async def status(request):
    # play: chỉ khi quản trị cho phép phát thẳng (mặc định KHÔNG – nguồn AIOStreams chỉ để tải về thư viện)
    return ok({"enabled": aio.conf()["enabled"], "play": bool(db.get_setting("aio_allow_play"))})


def _member_ok(user):
    from .explore import _restricted
    if _restricted(user):
        raise ApiError(403, "Tài khoản này không được tìm/tải phim mới")


def _kind_id(d):
    kind = d.get("kind")
    try:
        tid = int(d.get("tmdb_id") or 0)
    except (TypeError, ValueError):
        tid = 0
    if kind not in ("movie", "tv") or not tid:
        raise ApiError(400, "Thiếu mã phim")
    return kind, tid


@route()
async def lookup(request):
    """Khám phá: phim chưa có trong thư viện -> danh sách bản tải được từ AIOStreams (đã chấm điểm, không có URL)."""
    from .library import aio_fetch, tmdb
    user = request.state.user
    _member_ok(user)
    kind, tid = _kind_id(request.query_params)
    if not aio.conf()["enabled"]:
        raise ApiError(404, "AIOStreams chưa được bật", "disabled")
    if kind == "movie" and db.q1("SELECT 1 FROM titles WHERE kind='movie' AND tmdb_id=? AND status='active'", (tid,)):
        raise ApiError(409, "Phim đã có trong thư viện")
    try:
        res = await run_in_threadpool(aio_fetch.lookup, user["id"], kind, tid, request.query_params.get("season"))
    except tmdb.TmdbError as e:
        raise ApiError(502, str(e))
    except aio.AioError as e:
        raise _api_err(e)
    return ok(res)


@route()
async def fetch(request):
    """Thành viên chọn "Tải bản này": tạo yêu cầu (nếu chưa có) + việc tải về thư viện. Không phát thẳng."""
    from .explore import _source_state
    from .library import aio_fetch, tmdb, wishes
    from . import notify
    user = request.state.user
    _member_ok(user)
    d = await body(request)
    kind, tid = _kind_id(d)
    is_admin = user.get("role") == "admin"
    try:
        e = aio.get_stream(str(d.get("id") or ""), user["id"])
    except aio.AioError as ex:
        raise _api_err(ex)
    if e.get("title_id") != f"x-{kind}-{tid}":
        raise ApiError(400, "Nguồn không thuộc phim này")
    if not is_admin:
        if _source_state(kind, tid, db.q1("SELECT * FROM discover WHERE kind=? AND tmdb_id=?", (kind, tid))):
            raise ApiError(409, "Phim có nguồn trên cloud – bấm Yêu cầu phim, hệ thống tự tải bản phù hợp")
        if aio_fetch._active_for(user["username"]) >= aio_fetch.MEMBER_MAX_ACTIVE:
            raise ApiError(429, f"Bạn đang có {aio_fetch.MEMBER_MAX_ACTIVE} phim đang tải – đợi xong rồi yêu cầu tiếp")
    try:
        info = await run_in_threadpool(aio_fetch.cloud.tmdb_info, kind, tid)
    except tmdb.TmdbError as ex:
        raise ApiError(502, str(ex))
    if not db.q1("SELECT 1 FROM requests WHERE user_id=? AND kind=? AND tmdb_id=? AND backlog=0 AND status IN ('pending','approved')",
                 (user["id"], kind, tid)):
        db.x("""INSERT INTO requests(user_id,kind,tmdb_id,title,year,poster_url,note,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
             (user["id"], kind, tid, (d.get("title") or info.get("title_en") or "?")[:200], info.get("year"), d.get("poster_url"),
              "Chọn nguồn AIOStreams", db.now(), db.now()))
    try:
        jid = await run_in_threadpool(aio_fetch.create_job, kind, tid, str(d["id"]), user["username"], False, d.get("season"))
    except ValueError as ex:
        raise ApiError(409, str(ex))
    db.audit("aio_fetch", user["id"], {"job": jid, "kind": kind, "tmdb_id": tid, "source": e["name"][:80]}, ip_of(request))
    notify.send("requests", f"⬇️ {user.get('display_name') or user['username']} tải từ AIOStreams: {d.get('title') or info.get('title_en')}")
    wishes.fulfill()
    return ok({"job": jid})


def _title_ep(user, title_id, episode_id):
    if not title_id or not access.can_see(user, title_id):
        raise ApiError(404, "Không tìm thấy phim")
    t = dict(db.q1("SELECT id, kind, tmdb_id, imdb_id, title_vi, title_en FROM titles WHERE id=?", (title_id,)))
    ep = None
    if t["kind"] == "tv":
        if not episode_id:
            raise ApiError(400, "Chọn tập cần xem")
        r = db.q1("SELECT id, season, episode, name FROM episodes WHERE id=? AND title_id=?", (episode_id, title_id))
        if not r:
            raise ApiError(404, "Không tìm thấy tập phim")
        ep = dict(r)
    return t, ep


@route()
async def streams(request):
    user = request.state.user
    qp = request.query_params
    t, ep = _title_ep(user, qp.get("title_id"), qp.get("episode_id") or None)
    try:
        res = await run_in_threadpool(aio.find_streams, user["id"], t, ep)
    except aio.AioError as e:
        raise _api_err(e)
    res["mode"] = aio.conf()["mode"]
    return ok(res)


def _lang(code):
    return parse.lang_label(code) if code else "Không rõ ngôn ngữ"


def sub_list(e):
    """Phụ đề của nguồn: kèm trong stream trước, rồi phụ đề từ resource subtitles của addon (tải một lần)."""
    if e.get("sub_list") is None:
        extra = aio.addon_subtitles(e)
        seen, items = set(), []
        for src, lst in (("nguồn", e.get("subs") or []), ("addon", extra)):
            for x in lst:
                if x["url"] in seen:
                    continue
                seen.add(x["url"])
                items.append({**x, "from": src})
        e["sub_list"] = items[:60]
    out = []
    for i, x in enumerate(e["sub_list"]):
        lang = (x.get("lang") or "").lower()
        label = _lang(lang) + (" · kèm nguồn" if x["from"] == "nguồn" else " · AIOStreams")
        out.append({"idx": i, "label": label, "lang": lang, "default": lang in ("vi", "vie")})
    seen = {}
    for x in out:
        n = seen[x["label"]] = seen.get(x["label"], 0) + 1
        if n > 1:
            x["label"] += f" ({n})"
    return out


async def sub_response(e, idx):
    lst = e.get("sub_list") or []
    if idx < 0 or idx >= len(lst):
        return JSONResponse({"error": "Không có phụ đề này"}, status_code=404)
    try:
        path = await run_in_threadpool(aio.sub_vtt, lst[idx]["url"])
    except aio.AioError as ex:
        return JSONResponse({"error": ex.message}, status_code=502)
    except Exception as ex:  # noqa: BLE001 – phụ đề hỏng không được làm hỏng phim
        log.info("phụ đề AIOStreams lỗi: %s", aio._scrub(ex))
        return JSONResponse({"error": "Không đọc được phụ đề này"}, status_code=502)
    with open(path, encoding="utf-8", errors="replace") as fh:
        return PlainTextResponse(fh.read(), media_type="text/vtt", headers={"Cache-Control": "no-store"})


async def direct_sub(request):
    """Phụ đề cho chế độ phát thẳng (không có phiên máy chủ): chỉ nhận fetch() từ chính trang."""
    from .web import require_user
    try:
        user = require_user(request)
        h = request.headers
        if h.get("sec-fetch-mode") == "navigate" or h.get("sec-fetch-site") not in (None, "same-origin"):
            raise ApiError(403, "Yêu cầu không hợp lệ")
        e = aio.get_stream(request.path_params["tok"], user["id"])
    except ApiError as ex:
        return JSONResponse({"error": ex.message}, status_code=ex.status)
    except aio.AioError as ex:
        return JSONResponse({"error": ex.message}, status_code=ex.status)
    return await sub_response(e, int(request.path_params["idx"]))


async def play(request, d, user, caps):
    """Mở một nguồn AIOStreams. Mặc định phát thẳng URL nguồn khi trình duyệt tự phát được (Direct Play);
    nguồn cần header riêng / định dạng trình duyệt không phát được -> qua máy chủ (ffmpeg, như phim trong thư viện)."""
    from .stream.api import _err, _neighbors, active_plays, device_name, limit_message, seg_token
    from .stream.manager import StreamError, decide, manager
    try:
        e = aio.get_stream(str(d["aio"]), user["id"])
    except aio.AioError as ex:
        raise _api_err(ex)
    t, ep = _title_ep(user, e["title_id"], e["episode_id"])
    if not e.get("url"):
        raise ApiError(415, "Nguồn này không phát được trong app (không phải liên kết HTTP)", "unsupported")
    subs = await run_in_threadpool(sub_list, e)
    ip = ip_of(request)
    remote = not security.is_lan(ip)
    secure = caps.get("secure", True)
    start = float(d.get("start") or 0)
    name = t["title_vi"] or t["title_en"]
    base = {"aio": d["aio"], "source": e["name"], "subs": subs, "title": {"id": t["id"], "kind": t["kind"], "name": name},
            "episode": ep, "next": None, "remote": remote, "files": [], "audio": [], "qualities": ["auto"]}
    mode = aio.conf()["mode"]
    direct_ok = (mode == "direct" and not d.get("server") and not e["headers"] and e["web_ready"]
                 and not (secure and e["url"].lower().startswith("http://")))  # trang HTTPS không phát được nguồn http (mixed content)
    dev = device_name(request.headers.get("user-agent"), caps)
    if direct_ok:
        limit = int(user.get("max_streams") or 2)
        plays = active_plays(user["id"])
        if len(plays) >= limit:
            return _err(StreamError(429, limit_message(limit, plays), {"code": "stream_limit", "limit": limit, "streams": plays}))
        pid = db.x("""INSERT INTO plays(user_id,title_id,episode_id,file_id,started_at,ip,remote,mode,client,device,pos_start,watch_sec,last_seen)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)""",
                   (user["id"], t["id"], e["episode_id"], None, db.now(), ip, int(remote), "aio-direct", "web", dev, start,
                    db.now())).lastrowid
        db.audit("play", user["id"], {"title": t["title_vi"], "episode": e["episode_id"], "mode": "aio-direct", "source": e["name"][:80]}, ip)
        return ok({**base, "direct": True, "url": e["url"], "play_id": pid, "start": start, "duration": None,
                   "mode": "direct", "reason": "Phát thẳng từ nguồn AIOStreams"})
    # qua máy chủ: đọc thông số nguồn (kèm header riêng) rồi remux/chuyển mã như phim trong thư viện
    try:
        p = await run_in_threadpool(probe.probe, e["url"], 45, e["headers"])
    except Exception as ex:  # noqa: BLE001
        log.info("aio probe lỗi: %s", aio._scrub(ex))
        raise ApiError(502, "Máy chủ không đọc được nguồn này (nguồn hết hạn, chặn hoặc sai định dạng) – thử nguồn khác", "upstream")
    if not p.get("vcodec"):
        raise ApiError(415, "Nguồn không có hình (video) – thử nguồn khác", "unsupported")
    f = {"id": None, "url": e["url"], "headers": e["headers"], "aio": d["aio"], "duration": p["duration"], "container": p["container"],
         "vcodec": p["vcodec"], "vprofile": p["vprofile"], "pix_fmt": p["pix_fmt"], "color_transfer": p["color_transfer"],
         "width": p["width"], "height": p["height"], "bitrate": p["bitrate"], "audio": json.dumps(p["audio"]), "subs": "[]"}
    audio = p["audio"]
    audio_idx = d.get("audio")
    if audio_idx is None or not any(a["i"] == audio_idx for a in audio):
        from .stream.api import _default_audio
        audio_idx = _default_audio(audio)
    plain = not secure
    if plain and remote:
        raise ApiError(400, "Cần mở trang bằng HTTPS để xem từ Internet")
    plan = decide(f, caps, remote, user, d.get("quality") or "auto")
    if f.get("duration") and start > f["duration"] - 5:
        start = 0
    try:
        s = manager.create(user, f, t["id"], e["episode_id"], plan, audio_idx, plain, ip, remote, start)
        await manager.wait_ready(s, 0, timeout=60)
        for _ in range(20):
            if s.codecs():
                break
            import asyncio
            await asyncio.sleep(0.1)
    except StreamError as ex:
        if "s" in locals():
            manager.close(s.sid)
        return _err(ex)
    db.x("UPDATE plays SET client='web', device=?, pos_start=?, height=?, watch_sec=0, mode=? WHERE id=?",
         (dev, start, plan.get("height"), "aio-remux" if plan["vcopy"] else "aio-transcode", s.play_id))
    db.audit("play", user["id"], {"title": t["title_vi"], "episode": e["episode_id"],
                                  "mode": "aio-" + ("remux" if plan["vcopy"] else "transcode"), "source": e["name"][:80]}, ip)
    from .stream.api import _audio_label
    import base64
    src_h = f.get("height") or 0
    return ok({**base, "direct": False, "sid": s.sid, "epoch": s.epoch, "start": s.start_pos, "codecs": s.codecs(),
               "duration": f.get("duration"), "key": None if s.plain else base64.b64encode(s.key).decode(),
               "token": seg_token(s.sid, user["id"]), "token_ttl": config.settings.seg_token_ttl,
               "mode": "remux" if plan["vcopy"] else "transcode",
               "reason": ("Nguồn cần header riêng – phát qua máy chủ. " if e["headers"] else "") + plan["reason"],
               "height": plan["height"], "quality": d.get("quality") or "auto",
               "qualities": ["auto"] + [str(h) for h in (2160, 1080, 720, 480) if h <= max(src_h, 480)],
               "audio": [{"idx": a["i"], "label": _audio_label(a)} for a in audio], "audio_idx": audio_idx})


_last_ping = {}


@route()
async def progress(request):
    """Nhịp của chế độ phát thẳng: lưu vị trí xem (resume), thời gian xem, giữ chỗ trong giới hạn thiết bị."""
    from .stream.api import ALIVE_SEC, save_progress
    user = request.state.user
    d = await body(request)
    try:
        pid = int(d.get("play_id"))
        pos = max(0.0, float(d.get("pos") or 0))
        dur = float(d["duration"]) if d.get("duration") else None
    except (TypeError, ValueError):
        raise ApiError(400, "Dữ liệu không hợp lệ")
    r = db.q1("SELECT * FROM plays WHERE id=? AND user_id=? AND mode='aio-direct'", (pid, user["id"]))
    if not r:
        raise ApiError(404, "Không tìm thấy lượt xem")
    if r["stop_req"]:
        db.x("UPDATE plays SET ended_at=? WHERE id=? AND ended_at IS NULL", (db.now(), pid))
        return ok({"stop": r["stop_req"]})
    now = time.time()
    last, was_paused = _last_ping.get(pid, (None, False))
    add = min(now - last, 30) if last and not was_paused else 0
    paused = bool(d.get("paused"))
    _last_ping[pid] = (now, paused)
    ended = bool(d.get("ended"))
    db.x(f"""UPDATE plays SET watch_sec=COALESCE(watch_sec,0)+?, pos_end=?, last_seen=?{", ended_at=" + str(db.now()) if ended else ""}
             WHERE id=?""", (int(add), round(pos, 1), db.now(), pid))
    if ended:
        _last_ping.pop(pid, None)
    save_progress(user["id"], r["title_id"], r["episode_id"], pos, dur)
    return ok({"alive": ALIVE_SEC})


routes = [
    Route("/api/admin/aio", admin_get),
    Route("/api/admin/aio", admin_save, methods=["POST"]),
    Route("/api/admin/aio/test", admin_test, methods=["POST"]),
    Route("/api/aio/status", status),
    Route("/api/aio/lookup", lookup),
    Route("/api/aio/fetch", fetch, methods=["POST"]),
    Route("/api/aio/streams", streams),
    Route("/api/aio/progress", progress, methods=["POST"]),
    Route("/api/aio/{tok}/subs/{idx:int}", direct_sub),
]
