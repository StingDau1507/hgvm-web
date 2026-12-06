"""Khởi động ứng dụng HGVM Movie."""
import asyncio
import contextlib
import datetime
import json
import logging
import os
import re
import threading

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from . import loopwatch, worker_api, worker_channels
from . import admin, aio_api, auth, backup, catalog, config, db, errors, explore, importer, notify, profiles, security, subfind, subnas, subtr, web, youtube, yt_play, yt_move, yt_series, yt_trash
from .library import aio_fetch, charts, cleanup, cloud, discover, theatrical, thumbs, translate, viet, wishes
from .library.scanner import ScanBusy, scanner
from .stream import api as stream_api
from .stream import encoders
from .stream.manager import manager

logging.basicConfig(level=os.environ.get("HGVM_LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("hgvm")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob: https://image.tmdb.org https://i.ytimg.com https://*.fbcdn.net; media-src 'self' blob:; "
       "connect-src 'self'; frame-src https://www.youtube-nocookie.com; worker-src 'self' blob:; "
       "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")


# Chế độ dự phòng (HGVM_STANDBY=1): chỉ cho đăng nhập + xem. Ghi khác (quản trị, đăng ký, đổi mật khẩu,
# yêu cầu/duyệt tải, hồ sơ…) trả 503. Không bật -> middleware không làm gì.
STANDBY_BLOCK = re.compile(r"^/api/(admin|hooks)(/|$)")
STANDBY_ALLOW_WRITE = re.compile(
    r"^/api/(auth/(login|logout)|profiles/switch|play|stream/[^/]+/(seek|ping|stop)|streams/\d+/stop"
    r"|aio/progress|watched|watchlist/[^/]+|errors|(notifications|requests)/seen)$")
STANDBY_MSG = "Hệ thống đang chạy máy dự phòng (máy chính tạm tắt): chức năng này tạm khoá, chỉ đăng nhập và xem được."


class StandbyGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and config.settings.standby:
            path, method = scope.get("path") or "", scope.get("method") or "GET"
            if STANDBY_BLOCK.match(path) or (
                    method not in ("GET", "HEAD", "OPTIONS") and not STANDBY_ALLOW_WRITE.match(path)):
                resp = JSONResponse({"error": STANDBY_MSG, "code": "standby"}, status_code=503)
                return await resp(scope, receive, send)
        return await self.app(scope, receive, send)


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        https = scope.get("scheme") == "https" or any(
            k == b"x-forwarded-proto" and v == b"https" for k, v in scope.get("headers") or [])

        async def send2(msg):
            if msg["type"] == "http.response.start":
                h = msg.setdefault("headers", [])
                h += [(b"content-security-policy", CSP.encode()), (b"x-frame-options", b"DENY"),
                      (b"referrer-policy", b"same-origin"), (b"x-content-type-options", b"nosniff"),
                      (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                      (b"cross-origin-opener-policy", b"same-origin")]
                if https:  # chỉ khi qua HTTPS (Caddy): trình duyệt luôn dùng HTTPS cho tên miền này
                    h.append((b"strict-transport-security", b"max-age=31536000"))
            await send(msg)

        return await self.app(scope, receive, send2)


async def health(request):
    if not security.is_lan(web.ip_of(request)):  # ngoài mạng nhà: không lộ số phiên/trạng thái quét
        return JSONResponse({"ok": True})
    # KHÔNG đụng DB/đĩa/mạng ở đây (keepalived chk_web gọi mỗi 3 s, hạn 3 s) – test_stability kiểm
    d = {"ok": True, "sessions": len(manager.sessions), "scan": scanner.progress.get("running", False), **loopwatch.lag_ms()}
    if config.settings.standby:
        d["standby"] = True
    return JSONResponse(d)


_protected = {"mtime": None, "files": set()}


def protected_files():
    """Chunk giao diện quản trị (web/dist/protected.json do build.mjs ghi)."""
    p = os.path.join(config.settings.web_dir, "protected.json")
    try:
        mt = os.path.getmtime(p)
        if mt != _protected["mtime"]:
            with open(p, encoding="utf-8") as fh:
                _protected.update(mtime=mt, files=set(json.load(fh)))
    except (OSError, ValueError):
        pass
    return _protected["files"]


def spa(request):
    """Mọi đường dẫn không phải API -> index.html (định tuyến phía client)."""
    path = request.path_params.get("path", "")
    if path.startswith(("api/", "img/")):
        return JSONResponse({"error": "Không tìm thấy"}, status_code=404)
    if path == "protected.json":
        return JSONResponse({"error": "Không tìm thấy"}, status_code=404)
    if path.startswith(".well-known/"):
        # Google kiểm tra khi cài app (WebAPK): trả JSON hợp lệ thay vì trang HTML của web
        if path == ".well-known/assetlinks.json":
            return JSONResponse([], headers={"Cache-Control": "public, max-age=3600"})
        return JSONResponse({"error": "Không tìm thấy"}, status_code=404)
    d = config.settings.web_dir
    f = os.path.normpath(os.path.join(d, path))
    if path and f.startswith(os.path.normpath(d) + os.sep) and os.path.isfile(f):
        if os.path.relpath(f, d).replace(os.sep, "/") in protected_files():
            # code trang quản trị: chỉ quản trị viên/biên tập viên đăng nhập từ mạng nhà/Tailscale
            try:
                web.require_role(request, "editor")
            except web.ApiError:
                return JSONResponse({"error": "Không tìm thấy"}, status_code=404)
            return FileResponse(f, headers={"Cache-Control": "private, no-store"})
        return FileResponse(f)
    index = os.path.join(d, "index.html")
    if not os.path.exists(index):
        return Response("Chưa build giao diện (web/dist)", status_code=500)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


def minute_tasks():
    """Tác vụ đồng bộ mỗi phút của scheduler – chạy trên luồng phụ (asyncio.to_thread), KHÔNG trên vòng sự kiện.
    Điều kiện để một tác vụ nằm ở đây (kiểm 06/12/2026, docs/c6-runbook.md "Gói ổn định 2"): không dùng asyncio/vòng sự kiện,
    DB qua db.* (kết nối riêng mỗi luồng – db._local), trạng thái trong bộ nhớ chỉ là cờ/khoá đã dùng chung với luồng nền.
    Các tác vụ chạy TUẦN TỰ như cũ (một luồng, chờ xong mới ngủ 60 s) -> không bao giờ hai lượt chồng nhau."""
    try:
        backup.maybe_run()  # sao lưu DB hằng ngày (HGVM_BACKUP_HOUR, mặc định 4 giờ sáng)
        notify.check_nas()  # Telegram khi ổ Xpen mất kết nối / có lại
    except Exception:  # noqa
        log.exception("backup/notify")
    try:
        charts.maybe_refresh()  # bảng xếp hạng nền tảng (12 giờ/lần, luồng nền)
        theatrical.maybe_refresh()  # phim chiếu rạp 12 tháng (12 giờ/lần)
        viet.maybe_audit()  # kiểm tra tiếng Việt các file mới/chưa kiểm tra
        discover.maybe_refresh()  # kho phim TMDB cho mục Khám phá (7 ngày/lần) + khớp nguồn cloud
        cloud.maybe_refresh()  # chỉ mục nguồn cloud (12 giờ/lần) + tìm nguồn cho yêu cầu mới (luồng nền)
        if cloud.sync_state():  # việc tải từ cloud vừa xong -> yêu cầu chuyển "Đã có"
            wishes.fulfill()
        aio_fetch.mark_burned()  # Vietsub dính trên hình / thuyết minh không nhãn của phim tải từ AIOStreams
        viet.ingest_detect()  # kết quả nghe thử/OCR tiếng Việt (tools/videtect)
        subnas.tick()  # phụ đề Việt xử lý xong -> runner chép ra NAS cạnh video, quét lại
        aio_fetch.requeue_failed()  # yêu cầu kẹt vì việc tải AIOStreams lỗi -> tìm nguồn lại
        yt_play.cookie_tick()  # cookie YouTube: 6 giờ/lần giữ phiên + báo Telegram khi hỏng
        youtube.tick()  # YouTube: trạng thái tải của runner -> quét -> "Đã có"
        cleanup.tick()  # dọn phim đã xem (phim tải theo yêu cầu, nhiều nguồn) – tính lại mỗi giờ
    except Exception:  # noqa
        log.exception("charts")


async def scheduler():
    """Quét nhanh theo chu kỳ, quét đầy đủ mỗi đêm."""
    await asyncio.sleep(8)
    first = db.q1("SELECT 1 FROM titles LIMIT 1") is None
    last_full_day = db.get_setting("last_full_scan_day")
    last_quick = 0.0
    while True:
        try:
            now = datetime.datetime.now()
            today = now.strftime("%Y-%m-%d")
            mode = None
            if first:
                mode, first = "full", False
            elif now.hour == config.settings.full_scan_hour and last_full_day != today:
                mode = "full"
            elif config.settings.scan_interval_min > 0 and asyncio.get_event_loop().time() - last_quick > config.settings.scan_interval_min * 60:
                mode = "quick"
            if mode and not scanner.progress.get("running"):
                try:
                    scanner.start(mode)
                    last_quick = asyncio.get_event_loop().time()
                    if mode == "full":
                        last_full_day = today
                        db.set_setting("last_full_scan_day", today)
                    log.info("scheduled %s scan", mode)
                except ScanBusy:
                    pass
        except Exception:  # noqa
            log.exception("scheduler")
        try:
            # gói ổn định 2 (06/12/2026): các tác vụ đồng bộ mỗi phút chạy trên LUỒNG PHỤ – trước đây chạy thẳng trên vòng
            # sự kiện, chặn MỌI request (kể cả /healthz) 1–4,5 s mỗi phút (loopwatch đo 06/12 07:21–07:38).
            await asyncio.to_thread(minute_tasks)
        except Exception:  # noqa
            log.exception("minute_tasks")
        await asyncio.sleep(60)


@contextlib.asynccontextmanager
async def lifespan(app):
    lw = loopwatch.start(asyncio.get_running_loop())   # canh vòng sự kiện đứng (log ngăn xếp) – gói ổn định
    os.makedirs(config.settings.cache_dir, exist_ok=True)
    db.migrate()
    # dọn phiên cũ còn sót từ lần chạy trước
    import shutil
    shutil.rmtree(os.path.join(config.settings.cache_dir, "streams"), ignore_errors=True)
    db.x("""UPDATE plays SET ended_at=? WHERE ended_at IS NULL
            AND COALESCE(client, CASE WHEN mode LIKE 'tv-%' THEN 'tv' ELSE 'web' END)='web'""", (db.now(),))
    db.x("UPDATE scans SET status='aborted', finished_at=? WHERE status='running'", (db.now(),))
    youtube.ensure_schema()
    yt_play.ensure_schema()
    worker_api.ensure_schema()
    worker_api.CLAIM_HOOKS[:] = [worker_channels.ensure_channels]
    standby = config.settings.standby
    if standby:
        log.warning("CHẾ ĐỘ DỰ PHÒNG (HGVM_STANDBY=1): không chạy tác vụ nền, Telegram, quản trị/đăng ký/duyệt tải")
    else:
        youtube.queue_dirty()
        aio_fetch.recover()  # việc tải phim bộ AIOStreams đang chọn nguồn từng tập khi tắt máy chủ
    db.x("DELETE FROM sessions WHERE expires_at < ?", (db.now(),))
    threading.Thread(target=encoders.detect, daemon=True, name="encoder-detect").start()
    from .library import genres
    log.info("chuẩn hoá thể loại: %d phim", genres.normalize_all())
    subnas.ensure_schema()
    if not standby:
        importer.start()
        translate.start()
        subfind.start()
        subtr.start()
        thumbs.start()
    manager.start_background()
    sched = None
    if os.environ.get("HGVM_SCHEDULER", "1") == "1" and not standby:
        sched = asyncio.get_event_loop().create_task(scheduler())
    log.info("HGVM Movie sẵn sàng. Thư viện: %s", config.settings.roots)
    yield
    if sched:
        sched.cancel()
    lw.set()
    manager.shutdown()
    subtr.stop()
    subfind.stop()


routes = [Route("/healthz", health)] + auth.routes + profiles.routes + catalog.routes + explore.routes + errors.routes + stream_api.routes + aio_api.routes + youtube.routes + yt_play.routes + yt_trash.routes + yt_move.routes + yt_series.routes + subtr.routes + subfind.routes + admin.routes + worker_api.routes + worker_channels.routes + [
    Route("/{path:path}", spa),
]

app = Starlette(routes=routes, lifespan=lifespan,
                middleware=[Middleware(SecurityHeaders), Middleware(StandbyGuard)])
