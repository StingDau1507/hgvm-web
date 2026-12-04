"""Hồ sơ trong một tài khoản (Ba, Mẹ, Bé…): mỗi hồ sơ có xem tiếp/danh sách/yêu cầu/lịch sử riêng, mã PIN tuỳ chọn,
hồ sơ trẻ em chỉ thấy danh mục an toàn cho trẻ.

Hồ sơ phụ là một dòng users (parent_id = tài khoản chính, không có mật khẩu nên không đăng nhập được). Hồ sơ chính
chính là tài khoản. Chuyển hồ sơ = đổi sessions.user_id của phiên hiện tại (web và TV dùng chung API này).
"""
import re
import secrets

from starlette.routing import Route

from . import db, security
from .web import ApiError, body, invalidate_user_cache, ip_of, ok, rate_limit, route

MAX_PROFILES = 6
AVATARS = ["red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "gray"]
PIN_RE = re.compile(r"^\d{4}$")


def _acct(u):
    return u.get("account_id") or u["id"]


def _profiles(aid):
    return db.q("""SELECT id, display_name, username, avatar, is_kid, pin_hash, parent_id, profile_sort FROM users
                   WHERE id=? OR parent_id=? ORDER BY parent_id IS NOT NULL, profile_sort, id""", (aid, aid))


def _pub(r, cur_id):
    return {"id": r["id"], "name": r["display_name"] or r["username"], "avatar": r["avatar"] or AVATARS[r["id"] % len(AVATARS)],
            "is_kid": bool(r["is_kid"]), "has_pin": bool(r["pin_hash"]), "is_main": r["parent_id"] is None,
            "current": r["id"] == cur_id}


def _get(aid, pid):
    r = db.q1("SELECT * FROM users WHERE id=? AND (id=? OR parent_id=?)", (pid, aid, aid))
    if not r:
        raise ApiError(404, "Không có hồ sơ này")
    return r


def _check_pin(request, r, pin):
    if not r["pin_hash"]:
        return
    rate_limit(f"pin:{r['id']}:{ip_of(request)}", 8, 900)
    if not pin or not security.verify_password(str(pin), r["pin_hash"]):
        raise ApiError(403, "Mã PIN không đúng", "pin")


def _can_manage(u, target_id=None):
    """Hồ sơ trẻ em không quản lý hồ sơ. Hồ sơ phụ chỉ sửa chính nó; hồ sơ chính sửa được tất cả."""
    if u.get("is_kid"):
        raise ApiError(403, "Hồ sơ trẻ em không đổi được cài đặt hồ sơ")
    if target_id is not None and not u.get("is_main_profile", True) and target_id != u["id"]:
        raise ApiError(403, "Chỉ hồ sơ chính mới sửa được hồ sơ khác")


@route()
async def list_profiles(request):
    u = request.state.user
    return ok({"profiles": [_pub(r, u["id"]) for r in _profiles(_acct(u))], "avatars": AVATARS, "max": MAX_PROFILES,
               "need_pick": u.get("profiles_count", 1) > 1 and not u.get("profile_picked", True),
               "can_manage": not u.get("is_kid")})


@route()
async def switch_profile(request):
    u = request.state.user
    d = await body(request)
    r = _get(_acct(u), int(d.get("id") or 0))
    if r["id"] != u["id"]:
        _check_pin(request, r, d.get("pin"))
    db.x("UPDATE sessions SET user_id=?, profile_picked=1 WHERE token_hash=?", (r["id"], u["session_hash"]))
    invalidate_user_cache(token_hash=u["session_hash"])
    db.audit("profile_switch", r["id"], {"from": u["id"]}, ip_of(request))
    return ok({"id": r["id"]})


def _fields(d, upd):
    if "name" in d:
        name = (d.get("name") or "").strip()[:30]
        if not name:
            raise ApiError(400, "Nhập tên hồ sơ")
        upd["display_name"] = name
    if "avatar" in d:
        if d["avatar"] not in AVATARS:
            raise ApiError(400, "Màu không hợp lệ")
        upd["avatar"] = d["avatar"]
    if "is_kid" in d:
        upd["is_kid"] = 1 if d["is_kid"] else 0
    if "pin" in d:
        pin = str(d.get("pin") or "")
        if pin and not PIN_RE.match(pin):
            raise ApiError(400, "Mã PIN gồm 4 chữ số")
        upd["pin_hash"] = security.hash_password(pin) if pin else None
    return upd


@route()
async def create_profile(request):
    u = request.state.user
    _can_manage(u)
    if not u.get("is_main_profile", True):
        raise ApiError(403, "Chỉ hồ sơ chính mới thêm được hồ sơ")
    aid = _acct(u)
    if len(_profiles(aid)) >= MAX_PROFILES:
        raise ApiError(400, f"Tối đa {MAX_PROFILES} hồ sơ mỗi tài khoản")
    d = await body(request)
    upd = _fields({"name": d.get("name"), "avatar": d.get("avatar") or AVATARS[secrets.randbelow(len(AVATARS))],
                   "is_kid": d.get("is_kid"), **({"pin": d["pin"]} if d.get("pin") else {})}, {})
    acct = db.q1("SELECT username, role FROM users WHERE id=?", (aid,))
    uname = f"{acct['username']}~{secrets.token_hex(3)}"
    sort = (db.q1("SELECT MAX(profile_sort) FROM users WHERE parent_id=?", (aid,))[0] or 0) + 1
    cur = db.x("""INSERT INTO users(username,display_name,pw_hash,role,is_kid,created_at,parent_id,avatar,pin_hash,profile_sort)
                  VALUES(?,?,?,?,?,?,?,?,?,?)""",
               (uname, upd["display_name"], "!", "user", upd.get("is_kid", 0), db.now(), aid, upd["avatar"], upd.get("pin_hash"), sort))
    invalidate_user_cache(aid)
    db.audit("profile_create", u["id"], {"profile": cur.lastrowid, "name": upd["display_name"], "kid": upd.get("is_kid", 0)}, ip_of(request))
    return ok({"id": cur.lastrowid})


@route()
async def update_profile(request):
    u = request.state.user
    pid = int(request.path_params["id"])
    _can_manage(u, pid)
    r = _get(_acct(u), pid)
    d = await body(request)
    if r["parent_id"] is None and d.get("is_kid"):
        raise ApiError(400, "Hồ sơ chính không đặt làm hồ sơ trẻ em được")
    if "pin" in d and r["pin_hash"] and r["id"] != u["id"]:
        _check_pin(request, r, d.get("old_pin"))  # đổi PIN hồ sơ khác: cần PIN cũ của hồ sơ đó
    upd = _fields(d, {})
    if r["parent_id"] is None:
        upd.pop("is_kid", None)
    if upd:
        db.x(f"UPDATE users SET {', '.join(k + '=?' for k in upd)} WHERE id=?", (*upd.values(), pid))
        invalidate_user_cache(_acct(u))
        db.audit("profile_update", u["id"], {"profile": pid, "fields": [k for k in upd if k != "pin_hash"] + (["pin"] if "pin_hash" in upd else [])},
                 ip_of(request))
    return ok()


@route()
async def delete_profile(request):
    u = request.state.user
    pid = int(request.path_params["id"])
    _can_manage(u)
    if not u.get("is_main_profile", True):
        raise ApiError(403, "Chỉ hồ sơ chính mới xoá được hồ sơ")
    aid = _acct(u)
    r = _get(aid, pid)
    if r["parent_id"] is None:
        raise ApiError(400, "Không xoá được hồ sơ chính")
    # phiên đang dùng hồ sơ này -> về hồ sơ chính (chọn lại)
    db.x("UPDATE sessions SET user_id=?, profile_picked=0 WHERE user_id=?", (aid, pid))
    db.x("DELETE FROM users WHERE id=?", (pid,))
    invalidate_user_cache(aid)
    db.audit("profile_delete", u["id"], {"profile": pid, "name": r["display_name"]}, ip_of(request))
    return ok()


routes = [
    Route("/api/profiles", list_profiles),
    Route("/api/profiles", create_profile, methods=["POST"]),
    Route("/api/profiles/switch", switch_profile, methods=["POST"]),
    Route("/api/profiles/{id:int}", update_profile, methods=["PATCH"]),
    Route("/api/profiles/{id:int}", delete_profile, methods=["DELETE"]),
]
