"""Nhật ký lỗi của thành viên: trình phát/ứng dụng tự gửi về + thành viên tự bấm "Báo lỗi". Quản trị xem và đánh dấu đã xử lý.

Lỗi giống nhau (cùng người, cùng nguồn, cùng nội dung) đang chưa xử lý thì gộp vào 1 dòng và tăng số lần.
"""
import hashlib
import json
import re
import time

from . import db

KINDS = {"play": "Lỗi phát phim", "js": "Lỗi giao diện", "api": "Lỗi máy chủ", "limit": "Vượt giới hạn thiết bị", "report": "Thành viên báo lỗi"}
STATUSES = ("new", "fixing", "fixed", "ignored")
_rate = {}


def _fp(user_id, source, kind, message, title_id):
    norm = re.sub(r"\d+", "#", (message or "").lower())[:200]
    return hashlib.sha1(f"{user_id}|{source}|{kind}|{norm}|{title_id or ''}".encode()).hexdigest()[:20]


def record(user_id, source, kind, message, detail=None, title_id=None, episode_id=None, device=None, ip=None, url=None, note=None):
    """Ghi 1 lỗi. Trả về id dòng (mới hoặc gộp)."""
    now = time.time()
    key = (user_id, ip)
    hits = [t for t in _rate.get(key, []) if now - t < 3600]
    if len(hits) >= 120:  # chặn thiết bị lỗi liên tục làm đầy DB
        return None
    _rate[key] = hits + [now]
    kind = kind if kind in KINDS else "js"
    message = (message or "").strip()[:500] or "(không có nội dung)"
    det = json.dumps(detail, ensure_ascii=False)[:4000] if detail is not None else None
    if kind != "report":
        fp = _fp(user_id, source, kind, message, title_id)
        r = db.q1("SELECT id FROM app_errors WHERE fp=? AND status IN ('new','fixing')", (fp,))
        if r:
            db.x("""UPDATE app_errors SET count=count+1, last_at=?, detail=COALESCE(?,detail), device=COALESCE(?,device),
                    ip=COALESCE(?,ip), episode_id=COALESCE(?,episode_id) WHERE id=?""", (db.now(), det, device, ip, episode_id, r["id"]))
            return r["id"]
    else:
        fp = None
    cur = db.x("""INSERT INTO app_errors(first_at,last_at,user_id,source,kind,message,detail,title_id,episode_id,device,ip,url,note,fp)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (db.now(), db.now(), user_id, source, kind, message, det, title_id, episode_id, device, ip, (url or "")[:300] or None,
                (note or "").strip()[:1000] or None, fp))
    return cur.lastrowid


def new_count():
    return db.q1("SELECT COUNT(*) FROM app_errors WHERE status='new'")[0]


# ---------- API cho thành viên ----------
from starlette.routing import Route  # noqa: E402

from .web import ApiError, body, ip_of, ok, route  # noqa: E402


@route()
async def report(request):
    """Trình duyệt/app gửi lỗi tự động (kind=play|js|api) hoặc thành viên bấm "Báo lỗi" (kind=report, kèm note)."""
    from .stream.api import device_name
    d = await body(request)
    kind = d.get("kind")
    if kind not in ("play", "js", "api", "report"):
        raise ApiError(400, "Loại lỗi không hợp lệ")
    if kind == "report" and not (d.get("note") or d.get("message")):
        raise ApiError(400, "Hãy mô tả lỗi")
    user = request.state.user
    detail = d.get("detail") if isinstance(d.get("detail"), (dict, list, str)) else None
    tid = d.get("title_id") if isinstance(d.get("title_id"), str) and len(d.get("title_id")) < 40 else None
    eid = d.get("episode_id") if isinstance(d.get("episode_id"), str) and len(d.get("episode_id")) < 40 else None
    src = "tv" if d.get("source") == "tv" else "web"
    rid = record(user["id"], src, kind, str(d.get("message") or d.get("note") or "")[:500], detail, tid, eid,
                 device_name(request.headers.get("user-agent"), d.get("caps")), ip_of(request), d.get("url"), d.get("note"))
    return ok({"id": rid})


routes = [Route("/api/errors", report, methods=["POST"])]
