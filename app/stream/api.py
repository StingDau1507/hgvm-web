"""API phát phim: tạo phiên, lấy segment mã hoá, tua, ping tiến độ, phụ đề."""
import asyncio
import base64
import json
import logging
import os
import re
import time

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from .. import access, config, db, notify, security
from ..library import parse, probe
from ..web import ApiError, body, ip_of, ok, route
from . import subs as subs_mod
from .manager import StreamError, decide, manager


def _jl(s, d):
    try:
        return json.loads(s) if s else d
    except Exception:
        return d


def _err(e: StreamError):
    return JSONResponse({"error": e.message, **(e.data or {})}, status_code=e.status)


def _soft(state, **headers):
    """Trạng thái bình thường của luồng (hết phim, epoch cũ, chờ...) -> 204 + X-State, không dùng mã lỗi
    để trình duyệt không ghi "Failed to load resource" vào console."""
    h = {"X-State": state, "Cache-Control": "no-store"}
    h.update({k.replace("_", "-"): str(v) for k, v in headers.items()})
    return Response(status_code=204, headers=h)


def seg_token(sid, uid):
    return security.sign("seg", f"{sid}:{uid}", config.settings.seg_token_ttl)


def _abuse(request, s, why):
    try:
        u = db.q1("SELECT username FROM users WHERE id=?", (s.user_id,))
        ip = ip_of(request)
        notify.send("abuse", f"🛑 Nghi tải lậu: @{u['username'] if u else s.user_id} – {why}. IP {ip}, "
                    f"trình duyệt: {(request.headers.get('user-agent') or '')[:120]}",
                    key=f"abuse:{s.user_id}:{ip}", cooldown=1800)
    except Exception:  # noqa
        pass


def guard_fetch(request, s):
    """Chỉ chấp nhận request fetch() từ chính trang web (không phải trình tải/điều hướng trực tiếp)."""
    h = request.headers
    if h.get("sec-fetch-mode") == "navigate" or h.get("sec-fetch-dest") not in (None, "empty"):
        _abuse(request, s, "mở link segment trực tiếp (trình tải/IDM)")
        raise ApiError(403, "Không hỗ trợ tải trực tiếp")
    if h.get("sec-fetch-site") not in (None, "same-origin"):
        _abuse(request, s, f"gọi từ trang khác ({h.get('sec-fetch-site')})")
        raise ApiError(403, "Nguồn yêu cầu không hợp lệ")
    if not security.verify("seg", f"{s.sid}:{s.user_id}", h.get("x-tok") or ""):
        raise ApiError(403, "Token xem đã hết hạn")
    pos = h.get("x-pos")
    if pos:
        try:
            s.client_pos = max(0.0, float(pos))
        except ValueError:
            pass


def _pick_file(user, title_id, episode_id, file_id, caps):
    if file_id:
        f = db.q1("SELECT * FROM files WHERE id=? AND title_id=? AND status='active'", (file_id, title_id))
    else:
        rows = db.q("SELECT * FROM files WHERE title_id=? AND (episode_id IS ? OR episode_id=?) AND status='active'",
                    (title_id, episode_id, episode_id))
        if not rows:
            f = None
        else:
            def score(r):
                direct = decide(dict(r), caps, False, user, "auto")["vcopy"]
                return (direct, min(r["height"] or 0, 2160), r["size"] or 0)
            f = max(rows, key=score)
    if not f:
        raise ApiError(404, "Không tìm thấy file phim (có thể ổ NAS đang tắt)")
    return dict(f)


def _clean_track_title(t):
    """Bỏ quảng cáo trong tên track ("Lồng Tiếng Việt Chuẩn | @JenkaStudioVN - NetHD.ORG" -> "Lồng Tiếng Việt Chuẩn")."""
    from . import subs as _subs
    parts = [p.strip() for p in re.split(r"\s*(?:\||\s-\s|\s–\s)\s*", t) if p.strip()]
    keep = [p for p in parts if "@" not in p and not _subs._AD.search(p)]
    return " - ".join(keep)


def _audio_label(a):
    base = parse.lang_label(a.get("lang"))
    t = _clean_track_title(a.get("title") or "")
    ch = a.get("channels")
    extra = f" · {t}" if t and t.lower() not in base.lower() else ""
    return f"{base}{extra}" + (f" ({ch}.0)" if ch and ch > 2 else "")


def _default_audio(audio):
    for a in audio:
        if a.get("lang") in ("vie", "vi"):
            return a["i"]
    for a in audio:
        if a.get("default"):
            return a["i"]
    return audio[0]["i"] if audio else None


def _sub_list(subs):
    out = []
    for i, s in enumerate(subs):
        label = parse.lang_label(s.get("lang"))
        t = _clean_track_title(s.get("title") or "")
        if t and t.lower() not in label.lower() and label.lower() not in t.lower():
            label += f" · {t}"
        if s.get("forced"):
            label += " (bắt buộc)"
        if s["kind"] == "emb":
            label += " · nhúng"
        if s["kind"] == "gen" or s.get("machine"):
            label = "Tiếng Việt · dịch máy"
        if s["kind"] == "comm":
            label = "Tiếng Việt · cộng đồng"
        out.append({"idx": i, "label": label, "lang": s.get("lang"), "default": s.get("lang") in ("vi", "vie") and not s.get("forced")})
    seen = {}
    for x in out:  # nhãn trùng (vd. 2 bản English nhúng) -> đánh số để phân biệt
        n = seen[x["label"]] = seen.get(x["label"], 0) + 1
        if n > 1:
            x["label"] += f" ({n})"
    return out


def _neighbors(title_id, episode_id):
    if not episode_id:
        return None, None
    e = db.q1("SELECT season, episode FROM episodes WHERE id=?", (episode_id,))
    if not e:
        return None, None
    nxt = db.q1("""SELECT e.id, e.season, e.episode, e.name FROM episodes e WHERE e.title_id=? AND
                  (e.season > ? OR (e.season=? AND e.episode > ?)) AND e.season > 0 AND
                  EXISTS(SELECT 1 FROM files f WHERE f.episode_id=e.id AND f.status='active')
                  ORDER BY e.season, e.episode LIMIT 1""", (title_id, e["season"], e["season"], e["episode"]))
    return dict(e), (dict(nxt) if nxt else None)


@route()
async def play(request):
    """Mở phim. Lỗi (vượt giới hạn thiết bị, NAS tắt, chuyển mã lỗi...) được ghi vào nhật ký lỗi cho quản trị."""
    from .. import errors
    user = request.state.user
    try:
        resp = await _play(request)
        status, msg, code = resp.status_code, None, None
        if status >= 400:
            data = json.loads(resp.body)
            msg = data.get("error")
            if data.get("code") == "stream_limit":  # đánh dấu luồng đang chạy ngay trên thiết bị này (vd. tab khác)
                me_dev, me_ip = device_name(request.headers.get("user-agent")), ip_of(request)
                for x in data["streams"]:
                    x["here"] = x["ip"] == me_ip and (x["device"] or "").split(" · ")[0] == me_dev.split(" · ")[0]
                resp = JSONResponse(data, status_code=status)
    except ApiError as e:
        resp, status, msg, code = None, e.status, e.message, e.code
    except Exception as e:  # noqa
        resp, status, msg, code = None, 500, f"{type(e).__name__}: {str(e)[:300]}"
        log.exception("mở phim")
    if status >= 400 and status not in (400, 401, 403, 404):
        try:
            d = json.loads(await request.body() or b"{}")
            det = {"status": status, "caps": d.get("caps")}
            if status == 429:  # nội dung ngắn gọn, danh sách thiết bị để trong chi tiết
                lim = json.loads(resp.body) if resp is not None else {}
                det["streams"] = [f"{x.get('device')} – {x.get('title_vi')} ({x.get('ip')})" for x in lim.get("streams", [])]
                msg = f"Vượt giới hạn {len(lim.get('streams', []))}/{lim.get('limit', '?')} thiết bị xem cùng lúc"
            errors.record(user["id"], "web", "limit" if status == 429 else "play", msg, det,
                          d.get("title_id"), d.get("episode_id"), device_name(request.headers.get("user-agent"), d.get("caps")),
                          ip_of(request))
        except Exception:  # noqa
            log.exception("ghi lỗi")
    if resp is None:
        raise ApiError(status, msg if status != 500 else "Lỗi máy chủ khi mở phim, quản trị đã được báo", code)
    return resp


async def _play(request):
    user = request.state.user
    d = await body(request)
    if d.get("yt"):  # phát tạm từ YouTube (chưa lưu vào thư viện)
        from .. import yt_play
        return await yt_play.play(request, d, user, d.get("caps") or {})
    if d.get("aio"):  # nguồn AIOStreams: theo nguyên tắc web chỉ tải về thư viện, không phát trực tiếp
        if not db.get_setting("aio_allow_play"):
            raise ApiError(403, "Nguồn AIOStreams chỉ dùng để tải phim về thư viện – không phát trực tiếp", "aio_download_only")
        from .. import aio_api
        return await aio_api.play(request, d, user, d.get("caps") or {})
    title_id, episode_id = d.get("title_id"), d.get("episode_id") or None
    if not title_id or not access.can_see(user, title_id):
        raise ApiError(404, "Không tìm thấy phim")
    t = db.q1("SELECT id, kind, title_vi, title_en FROM titles WHERE id=?", (title_id,))
    if t["kind"] == "tv" and not episode_id:
        raise ApiError(400, "Chọn tập cần xem")
    caps = d.get("caps") or {}
    f = _pick_file(user, title_id, episode_id, d.get("file_id"), caps)
    if not f.get("probed_at") or f.get("vcodec") is None:
        try:
            p = await run_in_threadpool(probe.probe, os.path.join(config.settings.roots[f["root_key"]], f["rel_path"]))
            db.x("UPDATE files SET duration=?, vcodec=?, vprofile=?, pix_fmt=?, color_transfer=?, width=?, height=?, bitrate=?, audio=?, probed_at=? WHERE id=?",
                 (p["duration"], p["vcodec"], p["vprofile"], p["pix_fmt"], p["color_transfer"], p["width"], p["height"], p["bitrate"],
                  json.dumps(p["audio"]), db.now(), f["id"]))
            f = dict(db.q1("SELECT * FROM files WHERE id=?", (f["id"],)))
        except Exception as e:  # noqa
            raise ApiError(500, f"Không đọc được file phim: {str(e)[:150]}")
    audio = _jl(f["audio"], [])
    audio_idx = d.get("audio")
    if audio_idx is None or not any(a["i"] == audio_idx for a in audio):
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
        s = manager.create(user, f, title_id, episode_id, plan, audio_idx, plain, ip, remote, start)
        await manager.wait_ready(s, 0, timeout=40)
        for _ in range(20):
            if s.codecs():
                break
            await asyncio.sleep(0.1)
    except StreamError as e:
        if "s" in locals():
            manager.close(s.sid)
        return _err(e)
    db.x("UPDATE plays SET client='web', device=?, pos_start=?, height=?, watch_sec=0 WHERE id=?",
         (device_name(request.headers.get("user-agent"), caps), start, plan.get("height"), s.play_id))
    cur, nxt = _neighbors(title_id, episode_id)
    src_h = f.get("height") or 0
    qualities = ["auto"] + [str(h) for h in (2160, 1080, 720, 480) if h <= max(src_h, 480)]
    files = [{"id": r["id"], "label": " ".join(x for x in (r["quality"], r["source"], (r["vcodec"] or "").upper()) if x) or "Bản phim",
              "current": r["id"] == f["id"]}
             for r in db.q("SELECT id, quality, source, vcodec FROM files WHERE title_id=? AND (episode_id IS ? OR episode_id=?) AND status='active'",
                           (title_id, episode_id, episode_id))]
    db.audit("play", user["id"], {"title": t["title_vi"], "episode": episode_id, "mode": "remux" if plan["vcopy"] else "transcode"}, ip)
    return ok({
        "sid": s.sid, "epoch": s.epoch, "start": s.start_pos, "codecs": s.codecs(), "duration": f.get("duration"),
        "key": None if s.plain else base64.b64encode(s.key).decode(), "token": seg_token(s.sid, user["id"]),
        "token_ttl": config.settings.seg_token_ttl, "mode": "remux" if plan["vcopy"] else "transcode",
        "reason": plan["reason"], "height": plan["height"], "quality": d.get("quality") or "auto", "qualities": qualities,
        "audio": [{"idx": a["i"], "label": _audio_label(a)} for a in audio], "audio_idx": audio_idx,
        "subs": _sub_list(subs_mod.all_subs(f)), "files": files,
        "title": {"id": t["id"], "kind": t["kind"], "name": t["title_vi"] or t["title_en"]},
        "episode": cur, "next": nxt, "remote": remote,
    })


async def segment(request):
    try:
        from ..web import require_user
        user = require_user(request)
        s = manager.get(request.path_params["sid"], user["id"])
        guard_fetch(request, s)
        epoch = int(request.path_params["epoch"])
        if epoch != s.epoch:
            return _soft("epoch", X_Epoch=s.epoch)
        which = request.path_params["n"]
        if which == "init":
            await manager.wait_ready(s, 0)
            path = os.path.join(s.ep_dir(epoch), "init.mp4")
            headers = {}
        else:
            n = int(which)
            durs, ended = await manager.wait_ready(s, n)
            if n >= len(durs):
                return _soft("end") if ended else _soft("retry")
            seg_start = s.start_pos + sum(durs[:n])
            if seg_start > s.client_pos + config.settings.max_ahead_seconds:
                return _soft("wait", Retry_After=3)
            path = os.path.join(s.ep_dir(epoch), f"s{n:05d}.m4s")
            last = ended and n == len(durs) - 1
            headers = {"X-Dur": f"{durs[n]:.3f}", "X-Start": f"{seg_start:.3f}", "X-Last": "1" if last else "0"}
            s.served.add((epoch, n))

        def read_seal():
            with open(path, "rb") as fh:
                return s.seal(fh.read())

        try:
            data = await run_in_threadpool(read_seal)
        except FileNotFoundError:
            return _soft("retry")
        s.bytes += len(data)
        headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        return Response(data, media_type="application/octet-stream", headers=headers)
    except StreamError as e:
        if e.status == 409:  # đã tua sang epoch khác trong lúc chờ
            return _soft("epoch", X_Epoch=s.epoch)
        if e.status == 504:  # ffmpeg chậm, client thử lại
            return _soft("retry")
        return _err(e)
    except ApiError as e:
        return JSONResponse({"error": e.message}, status_code=e.status)


@route()
async def seek(request):
    user = request.state.user
    try:
        s = manager.get(request.path_params["sid"], user["id"])
        d = await body(request)
        pos = max(0.0, float(d.get("pos") or 0))
        if s.file.get("duration"):
            pos = min(pos, max(0.0, s.file["duration"] - 2))
        await run_in_threadpool(s.start, pos)
        await manager.wait_ready(s, 0, timeout=40)
        return ok({"epoch": s.epoch, "start": s.start_pos, "codecs": s.codecs()})
    except StreamError as e:
        return _err(e)


def device_name(ua, caps=None):
    """Tên thiết bị dễ đọc từ User-Agent (+ " · App" khi mở từ ứng dụng cài trên máy)."""
    base = _device_name(ua or "")
    if isinstance(caps, dict) and caps.get("app"):
        return base.split(" · ")[0] + " · App"
    return base


def _device_name(ua):
    if ua.startswith("HGVM App"):  # app điện thoại: "HGVM App điện thoại · Tên máy"
        return "Điện thoại " + ua.split("·", 1)[1].split("·")[0].strip() if "·" in ua else "Điện thoại (app)"
    if ua.startswith("HGVM TV"):
        return "TV " + ua.split("·", 1)[-1].strip() if "·" in ua else "TV"
    if "iPhone" in ua:
        dev = "iPhone"
    elif "iPad" in ua:
        dev = "iPad"
    elif "Android" in ua:
        dev = "Điện thoại Android" if "Mobile" in ua else "Máy tính bảng/TV Android"
    elif "Windows" in ua:
        dev = "Máy tính Windows"
    elif "Macintosh" in ua:
        dev = "Máy Mac"
    elif "Linux" in ua or "X11" in ua:
        dev = "Máy tính Linux"
    else:
        dev = "Thiết bị khác"
    for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("SamsungBrowser", "Samsung Internet"), ("Firefox/", "Firefox"),
                 ("CriOS", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari")):
        if k in ua:
            return f"{dev} · {n}"
    return dev


def track_watch(s, paused):
    """Gọi mỗi lần trình phát báo vị trí (~10 giây/lần): cộng thời gian thực sự phát, lưu định kỳ vào plays."""
    now = time.time()
    last = getattr(s, "_wt_at", None)
    s._wt_at = now
    if last is not None and not getattr(s, "_wt_paused", False):
        s.watch_sec = getattr(s, "watch_sec", 0) + min(now - last, 30)
    s._wt_paused = bool(paused)
    if getattr(s, "play_id", None) and now - getattr(s, "_wt_saved", 0) > 30:
        s._wt_saved = now
        play_flush(s)


def play_flush(s, ended=False):
    """Ghi thời gian xem / vị trí cuối / dung lượng của phiên vào bảng plays."""
    if not getattr(s, "play_id", None):
        return
    db.x(f"""UPDATE plays SET watch_sec=?, pos_end=?, bytes=?, pos_start=COALESCE(pos_start, ?), last_seen=?
             {", ended_at=" + str(db.now()) if ended else ""} WHERE id=?""",
         (int(getattr(s, "watch_sec", 0)), round(s.client_pos or 0, 1), int(s.bytes or 0), round(s.client_pos or 0, 1), db.now(),
          s.play_id))


ALIVE_SEC = 75  # lượt xem không báo về quá chừng này giây thì coi như đã dừng


def active_plays(user_id, client=None):
    """Các lượt đang xem của 1 tài khoản (cả web lẫn TV, đọc từ DB để 2 dịch vụ thấy nhau)."""
    sql = f"""SELECT p.id, COALESCE(p.client, CASE WHEN p.mode LIKE 'tv-%' THEN 'tv' ELSE 'web' END) client, p.device, p.ip, p.remote,
              p.started_at, p.pos_end, t.title_vi, e.season, e.episode
              FROM plays p LEFT JOIN titles t ON t.id=p.title_id LEFT JOIN episodes e ON e.id=p.episode_id
              WHERE p.user_id IN (SELECT f.id FROM users f, users me WHERE me.id=?
                                  AND COALESCE(me.parent_id, me.id) IN (f.id, f.parent_id))
              AND p.ended_at IS NULL AND p.stop_req IS NULL AND COALESCE(p.last_seen, p.started_at) > ?"""
    args = [user_id, db.now() - ALIVE_SEC]  # mọi hồ sơ trong cùng tài khoản tính chung giới hạn
    if client:
        sql += " AND COALESCE(p.client, CASE WHEN p.mode LIKE 'tv-%' THEN 'tv' ELSE 'web' END)=?"
        args.append(client)
    return [dict(r) for r in db.q(sql, args)]


KICK_MSG = "Phim đã dừng vì tài khoản của bạn vừa mở phim trên thiết bị khác (vượt số thiết bị xem cùng lúc)."


def stop_play(play_id, reason=KICK_MSG):
    """Dừng 1 lượt đang xem: luồng web đóng ngay; luồng TV (dịch vụ khác) được đánh dấu để hgvm-tv tự đóng trong vài giây."""
    for s in list(manager.sessions.values()):
        if s.play_id == play_id:
            manager.close(s.sid, reason)
            return True
    return db.x("UPDATE plays SET stop_req=? WHERE id=? AND ended_at IS NULL", (reason, play_id)).rowcount > 0


@route()
async def my_streams(request):
    return ok({"streams": active_plays(request.state.user["id"]), "limit": int(request.state.user.get("max_streams") or 2)})


@route()
async def my_stream_stop(request):
    """Thành viên chọn thiết bị cần thoát khi vượt số luồng xem cùng lúc."""
    user = request.state.user
    pid = int(request.path_params["id"])
    if not db.q1("SELECT 1 FROM plays WHERE id=? AND user_id IN (SELECT id FROM users WHERE id=? OR parent_id=?) AND ended_at IS NULL",
                 (pid, user.get("account_id") or user["id"], user.get("account_id") or user["id"])):
        raise ApiError(404, "Thiết bị này đã dừng xem")
    stop_play(pid)
    db.audit("stream_stop_self", user["id"], {"play": pid}, ip_of(request))
    return ok()


def limit_message(limit, plays):
    devs = "; ".join(f"{p['device'] or 'thiết bị khác'}{' – ' + p['title_vi'] if p.get('title_vi') else ''}" for p in plays)
    return (f"Tài khoản đang xem trên {len(plays)}/{limit} thiết bị cùng lúc ({devs}). "
            "Hãy dừng xem ở một thiết bị rồi thử lại, hoặc nhờ quản trị tăng giới hạn.")


def save_progress(user_id, title_id, episode_id, pos, duration):
    if not title_id or not duration or pos is None:  # phát tạm YouTube: không có phim trong thư viện
        return
    finished = int(pos >= duration * 0.95 or (duration >= 600 and duration - pos < 90))
    if pos < 15 and not finished:
        return
    db.x("""INSERT INTO progress(user_id,title_id,episode_id,position,duration,finished,updated_at) VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(user_id,title_id,episode_id) DO UPDATE SET position=excluded.position, duration=excluded.duration,
            finished=excluded.finished, updated_at=excluded.updated_at""",
         (user_id, title_id, episode_id or "", float(pos), float(duration), finished, db.now()))


@route()
async def ping(request):
    user = request.state.user
    try:
        s = manager.get(request.path_params["sid"], user["id"])
    except StreamError as e:
        return _err(e)
    d = await body(request)
    try:
        s.client_pos = max(0.0, float(d.get("pos") or 0))
    except (TypeError, ValueError):
        pass
    s.paused = bool(d.get("paused"))
    track_watch(s, s.paused)
    st = d.get("seek_stat")
    if isinstance(st, dict):  # thời gian từng bước khi tua, đo ở trình duyệt (để tìm chỗ chậm theo thiết bị)
        clean = {k: round(float(v)) for k, v in list(st.items())[:12]
                 if isinstance(k, str) and len(k) < 16 and isinstance(v, (int, float))}
        ua = (request.headers.get("user-agent") or "")[:80]
        log.info("tua %s [%s] %s ms | %s", s.sid, s.file.get("height"), clean, ua)
    save_progress(user["id"], s.title_id, s.episode_id, s.client_pos, s.file.get("duration"))
    return ok({"token": seg_token(s.sid, user["id"])})


@route()
async def stop(request):
    user = request.state.user
    sid = request.path_params["sid"]
    s = manager.sessions.get(sid)
    if s and s.user_id == user["id"]:
        d = await body(request)
        if d.get("pos") is not None:
            save_progress(user["id"], s.title_id, s.episode_id, float(d["pos"]), s.file.get("duration"))
        manager.close(sid)
    return ok()


async def subtitle(request):
    from ..web import require_user
    try:
        user = require_user(request)
        s = manager.get(request.path_params["sid"], user["id"])
        guard_fetch(request, s)
    except StreamError as e:
        return _err(e)
    except ApiError as e:
        return JSONResponse({"error": e.message}, status_code=e.status)
    if s.file.get("aio"):  # nguồn AIOStreams: phụ đề kèm nguồn / từ addon
        from .. import aio, aio_api
        try:
            e = aio.get_stream(s.file["aio"], user["id"])
        except aio.AioError as ex:
            return JSONResponse({"error": ex.message}, status_code=ex.status)
        return await aio_api.sub_response(e, int(request.path_params["idx"]))
    f = dict(db.q1("SELECT * FROM files WHERE id=?", (s.file["id"],)))
    status, val = await run_in_threadpool(subs_mod.get_vtt, f, subs_mod.all_subs(f), int(request.path_params["idx"]))
    if status == "pending":
        return JSONResponse({"pending": True}, status_code=202)
    if status == "error":
        return JSONResponse({"error": val}, status_code=404)
    with open(val, encoding="utf-8", errors="replace") as fh:
        return PlainTextResponse(fh.read(), media_type="text/vtt", headers={"Cache-Control": "no-store"})


async def trick(request):
    """Ảnh xem trước khi tua: meta (JSON) hoặc ảnh ghép (…/trick.jpg). 202 = đang tạo."""
    from ..web import require_user
    from . import trickplay
    try:
        user = require_user(request)
        s = manager.get(request.path_params["sid"], user["id"])
        guard_fetch(request, s)
    except StreamError as e:
        return _err(e)
    except ApiError as e:
        return JSONResponse({"error": e.message}, status_code=e.status)
    if s.file.get("url"):  # nguồn từ xa (AIOStreams): không tạo ảnh xem trước
        return JSONResponse({"none": True, "error": "Nguồn từ xa không có ảnh xem trước"})
    st, val = await run_in_threadpool(trickplay.status, s.file)
    if st == "pending":
        return JSONResponse({"pending": True}, status_code=202, headers={"Retry-After": "10"})
    if st == "error":
        return JSONResponse({"error": val, "none": True})
    if request.url.path.endswith(".jpg"):
        return FileResponse(trickplay.sprite_path(s.file), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    return JSONResponse(val, headers={"Cache-Control": "no-store"})


log = logging.getLogger("hgvm.stream")

routes = [
    Route("/api/stream/{sid}/trick", trick),
    Route("/api/stream/{sid}/trick.jpg", trick),
    Route("/api/streams", my_streams),
    Route("/api/streams/{id:int}/stop", my_stream_stop, methods=["POST"]),
    Route("/api/play", play, methods=["POST"]),
    Route("/api/stream/{sid}/seek", seek, methods=["POST"]),
    Route("/api/stream/{sid}/ping", ping, methods=["POST"]),
    Route("/api/stream/{sid}/stop", stop, methods=["POST"]),
    Route("/api/stream/{sid}/subs/{idx:int}", subtitle),
    Route("/api/stream/{sid}/{epoch:int}/{n}", segment),
]
