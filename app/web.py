"""Tiện ích chung cho các route: lỗi, xác thực, phân quyền, giới hạn tần suất."""
import functools
import inspect
import json
import time
from collections import defaultdict, deque

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import access, config, db, security

COOKIE = "hgvm_s"


class ApiError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def ok(data=None, status=200, headers=None):
    return JSONResponse(data if data is not None else {"ok": True}, status_code=status, headers=headers)


async def body(request: Request) -> dict:
    try:
        raw = await request.body()
        return json.loads(raw or b"{}")
    except Exception:
        raise ApiError(400, "Dữ liệu gửi lên không hợp lệ")


def ip_of(request: Request) -> str:
    cached = request.scope.get("hgvm_ip")
    if cached:
        return cached
    ip = security.client_ip(request.client.host if request.client else "", request.headers)
    request.scope["hgvm_ip"] = ip
    return ip


# ---------- phiên đăng nhập ----------
_session_cache = {}  # token_hash -> (expires_cache, user_dict)


def _load_user(request: Request):
    if "hgvm_user" in request.scope:
        return request.scope["hgvm_user"]
    tok = request.cookies.get(COOKIE)
    user = None
    if tok:
        th = security.token_hash(tok)
        hit = _session_cache.get(th)
        now = time.time()
        if hit and hit[0] > now:
            user = hit[1]
        else:
            user = access.session_user(th)
            if user:
                if now - user["s_seen"] > 300:
                    db.x("UPDATE sessions SET last_seen_at=?, ip=? WHERE token_hash=?", (int(now), ip_of(request), th))
                _session_cache[th] = (now + 30, user)
            else:
                _session_cache.pop(th, None)
    request.scope["hgvm_user"] = user
    return user


def invalidate_user_cache(user_id=None, token_hash=None):
    """Xoá cache phiên: của một người dùng/tài khoản (mọi hồ sơ trong tài khoản), một phiên, hoặc tất cả."""
    if token_hash:
        _session_cache.pop(token_hash, None)
        return
    if user_id is None:
        _session_cache.clear()
        return
    for k in [k for k, v in _session_cache.items() if v[1] and user_id in (v[1]["id"], v[1].get("account_id"))]:
        _session_cache.pop(k, None)


def current_user(request: Request):
    return _load_user(request)


def require_user(request: Request):
    u = _load_user(request)
    if not u:
        raise ApiError(401, "Bạn cần đăng nhập", "auth")
    return u


ROLE_RANK = {"user": 1, "editor": 2, "admin": 3}


def require_role(request: Request, role: str):
    u = require_user(request)
    if ROLE_RANK.get(u["role"], 0) < ROLE_RANK[role]:
        raise ApiError(403, "Bạn không có quyền này")
    if not security.is_admin_net(ip_of(request)):
        raise ApiError(403, "Trang quản trị chỉ mở trong mạng nhà hoặc Tailscale")
    return u


def route(role=None, csrf=True):
    """Bọc handler: bắt ApiError, kiểm tra CSRF header cho request ghi, phân quyền.

    Handler là hàm THƯỜNG (def, không async) -> cả phần kiểm quyền lẫn handler chạy trên LUỒNG PHỤ (run_in_threadpool),
    vòng sự kiện không phải chờ DB/tệp (gói ổn định 3, 06/12/2026). Chỉ dùng cho handler không cần đọc body (GET):
    handler cần `await body(request)` thì giữ async và tự đưa phần nặng ra luồng phụ.
    """

    def deco(fn):
        sync = not inspect.iscoroutinefunction(fn)

        def checks(request):
            if csrf and request.method not in ("GET", "HEAD", "OPTIONS"):
                if request.headers.get("x-hgvm") != "1":
                    raise ApiError(403, "Thiếu header bảo vệ CSRF")
            if role == "public":
                pass
            elif role in ("editor", "admin"):
                request.state.user = require_role(request, role)
            else:
                request.state.user = require_user(request)

        def run_sync(request):
            checks(request)
            return fn(request)

        @functools.wraps(fn)
        async def wrapper(request: Request):
            try:
                if sync:
                    return await run_in_threadpool(run_sync, request)
                checks(request)
                return await fn(request)
            except ApiError as e:
                return JSONResponse({"error": e.message, "code": e.code}, status_code=e.status)

        wrapper.offloaded = sync
        return wrapper

    return deco


# ---------- giới hạn tần suất (bộ nhớ) ----------
_hits = defaultdict(deque)


def rate_limit(key: str, limit: int, window: int):
    now = time.time()
    dq = _hits[key]
    while dq and dq[0] < now - window:
        dq.popleft()
    if len(dq) >= limit:
        raise ApiError(429, "Thử quá nhiều lần, vui lòng đợi ít phút")
    dq.append(now)


def no_store(resp: Response):
    resp.headers["Cache-Control"] = "no-store"
    return resp


def user_public(u):
    if not u:
        return None
    return {"id": u["id"], "username": u.get("account_username") or u["username"],
            "display_name": u["display_name"] or u["username"],
            "role": u["role"], "is_kid": bool(u["is_kid"]), "has_totp": bool(u.get("has_totp")),
            "avatar": u.get("avatar"), "account_id": u.get("account_id") or u["id"],
            "is_main_profile": u.get("is_main_profile", True), "profiles_count": u.get("profiles_count", 1),
            "need_profile": u.get("profiles_count", 1) > 1 and not u.get("profile_picked", True),
            "site_name": config.settings.site_name}
