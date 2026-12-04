"""Đăng nhập, đăng ký bằng lời mời, tạo admin lần đầu, đổi mật khẩu, 2FA."""
import re
import secrets

from starlette.routing import Route

from . import access, config, db, notify, security
from .web import COOKIE, ApiError, body, invalidate_user_cache, ip_of, ok, rate_limit, route, user_public

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")


def _check_password(pw):
    if not pw or len(pw) < 8:
        raise ApiError(400, "Mật khẩu cần ít nhất 8 ký tự")


def _start_session(request, user_id, resp_data):
    tok = secrets.token_urlsafe(32)
    now = db.now()
    exp = now + config.settings.session_days * 86400
    th = security.token_hash(tok)
    db.x("INSERT INTO sessions(token_hash,user_id,account_id,created_at,expires_at,last_seen_at,ip,user_agent) VALUES(?,?,?,?,?,?,?,?)",
         (th, user_id, user_id, now, exp, now, ip_of(request), (request.headers.get("user-agent") or "")[:300]))
    db.x("UPDATE users SET last_login_at=? WHERE id=?", (now, user_id))
    if "user" in resp_data:  # kèm thông tin hồ sơ (need_profile: tài khoản có nhiều hồ sơ -> hỏi "Ai đang xem?")
        resp_data["user"] = user_public(access.session_user(th)) or resp_data["user"]
    resp = ok(resp_data)
    resp.set_cookie(COOKIE, tok, max_age=config.settings.session_days * 86400, httponly=True,
                    secure=config.settings.cookie_secure, samesite="lax", path="/")
    return resp


def _user_by_id(uid):
    r = db.q1("SELECT * FROM users WHERE id=?", (uid,))
    u = dict(r)
    u["has_totp"] = bool(u.pop("totp_secret", None))
    return u


@route("public")
async def status(request):
    from .web import current_user
    has_users = db.q1("SELECT 1 FROM users LIMIT 1") is not None
    return ok({"setup_needed": not has_users, "user": user_public(current_user(request)),
               "site_name": config.settings.site_name, "lan": security.is_lan(ip_of(request))})


@route("public")
async def setup(request):
    """Tạo tài khoản admin đầu tiên – chỉ khi chưa có ai và chỉ từ mạng nhà."""
    if db.q1("SELECT 1 FROM users LIMIT 1"):
        raise ApiError(400, "Hệ thống đã được khởi tạo")
    if not security.is_admin_net(ip_of(request)):
        raise ApiError(403, "Chỉ tạo admin từ mạng nhà")
    d = await body(request)
    username, pw = (d.get("username") or "").strip(), d.get("password") or ""
    if not USERNAME_RE.match(username):
        raise ApiError(400, "Tên đăng nhập 3–32 ký tự: chữ, số, dấu . _ -")
    _check_password(pw)
    cur = db.x("INSERT INTO users(username,display_name,pw_hash,role,max_streams,created_at) VALUES(?,?,?,?,?,?)",
               (username, d.get("display_name") or username, security.hash_password(pw), "admin", 5, db.now()))
    db.audit("setup_admin", cur.lastrowid, {"username": username}, ip_of(request))
    return _start_session(request, cur.lastrowid, {"user": user_public(_user_by_id(cur.lastrowid))})


def _notify_failed(username, ip):
    try:
        n = db.q1("SELECT COUNT(*) FROM audit WHERE action='login_failed' AND ip=? AND ts>?", (ip, db.now() - 900))[0]
        if n >= 5:
            notify.send("login", f"🚫 {n} lần đăng nhập sai trong 15 phút từ IP {ip}"
                        f"{'' if security.is_lan(ip) else ' (Internet)'} – tên thử gần nhất: {username or '(trống)'}",
                        key=f"fail:{ip}", cooldown=3600)
    except Exception:  # noqa
        pass


def _notify_login(r, ip, ua):
    """Đăng nhập thành công từ IP chưa từng đăng nhập (90 ngày) hoặc từ Internet."""
    try:
        seen = db.q1("SELECT 1 FROM audit WHERE action='login' AND user_id=? AND ip=? AND ts>?",
                     (r["id"], ip, db.now() - 90 * 86400))
        remote = not security.is_lan(ip)
        if seen and not remote:
            return
        why = "từ Internet" if remote else "từ IP mới"
        notify.send("login", f"🔑 {r['display_name'] or r['username']} (@{r['username']}) vừa đăng nhập {why}: {ip}\n{ua[:150]}",
                    key=f"login:{r['id']}:{ip}", cooldown=6 * 3600)
    except Exception:  # noqa
        pass


@route("public")
async def login(request):
    ip = ip_of(request)
    d = await body(request)
    username = (d.get("username") or "").strip()
    rate_limit("login-ip:" + ip, 10, 900)
    rate_limit("login-user:" + username.lower(), 10, 900)
    r = db.q1("SELECT * FROM users WHERE username=? AND parent_id IS NULL", (username,))
    # tài khoản không tồn tại vẫn băm mật khẩu như thường: thời gian trả lời không lộ tên nào có thật
    if not security.verify_password(d.get("password") or "", r["pw_hash"] if r else security.DUMMY_HASH) or not r:
        db.audit("login_failed", r["id"] if r else None, {"username": username}, ip)
        _notify_failed(username, ip)
        raise ApiError(401, "Sai tên đăng nhập hoặc mật khẩu")
    if not r["is_active"]:
        raise ApiError(403, "Tài khoản đã bị khoá")
    if r["expires_at"] and r["expires_at"] < db.now():
        raise ApiError(403, "Tài khoản đã hết hạn")
    if r["totp_secret"]:
        code = d.get("totp")
        if not code:
            return ok({"need_totp": True})
        if not security.totp_verify(r["totp_secret"], code):
            db.audit("login_failed_totp", r["id"], None, ip)
            raise ApiError(401, "Mã xác thực 2 lớp không đúng")
    _notify_login(r, ip, request.headers.get("user-agent") or "")
    db.audit("login", r["id"], None, ip)
    return _start_session(request, r["id"], {"user": user_public(_user_by_id(r["id"]))})


@route()
async def logout(request):
    u = request.state.user
    db.x("DELETE FROM sessions WHERE token_hash=?", (u["session_hash"],))
    invalidate_user_cache(u["id"])
    resp = ok()
    resp.delete_cookie(COOKIE, path="/")
    return resp


@route()
async def me(request):
    return ok({"user": user_public(request.state.user)})


@route("public")
async def register(request):
    ip = ip_of(request)
    rate_limit("register:" + ip, 10, 3600)
    d = await body(request)
    code = (d.get("code") or "").strip()
    inv = db.q1("SELECT * FROM invites WHERE code=?", (code,))
    if not inv or inv["used_by"] or inv["expires_at"] < db.now():
        raise ApiError(400, "Mã mời không hợp lệ hoặc đã hết hạn")
    username, pw = (d.get("username") or "").strip(), d.get("password") or ""
    if not USERNAME_RE.match(username):
        raise ApiError(400, "Tên đăng nhập 3–32 ký tự: chữ, số, dấu . _ -")
    _check_password(pw)
    if db.q1("SELECT 1 FROM users WHERE username=?", (username,)):
        raise ApiError(400, "Tên đăng nhập đã có người dùng")
    with db.tx():
        cur = db.x("INSERT INTO users(username,display_name,pw_hash,role,created_at,max_streams) VALUES(?,?,?,?,?,?)",
                   (username, (d.get("display_name") or username)[:60], security.hash_password(pw), inv["role"], db.now(),
                    int(db.get_setting("default_max_streams", 2) or 2)))
        db.x("UPDATE invites SET used_by=?, used_at=? WHERE code=?", (cur.lastrowid, db.now(), code))
    db.audit("register", cur.lastrowid, {"invite": code}, ip)
    return _start_session(request, cur.lastrowid, {"user": user_public(_user_by_id(cur.lastrowid))})


@route("public")
async def invite_info(request):
    code = request.path_params["code"]
    inv = db.q1("SELECT code, expires_at, used_by FROM invites WHERE code=?", (code,))
    valid = bool(inv and not inv["used_by"] and inv["expires_at"] > db.now())
    return ok({"valid": valid, "site_name": config.settings.site_name})


@route()
async def change_password(request):
    u = request.state.user
    aid = u.get("account_id") or u["id"]
    d = await body(request)
    r = db.q1("SELECT pw_hash FROM users WHERE id=?", (aid,))
    if not security.verify_password(d.get("old_password") or "", r["pw_hash"]):
        raise ApiError(400, "Mật khẩu cũ không đúng")
    _check_password(d.get("new_password"))
    db.x("UPDATE users SET pw_hash=? WHERE id=?", (security.hash_password(d["new_password"]), aid))
    # đăng xuất mọi thiết bị khác
    db.x("DELETE FROM sessions WHERE COALESCE(account_id,user_id)=? AND token_hash<>?", (aid, u["session_hash"]))
    invalidate_user_cache(aid)
    db.audit("change_password", aid, None, ip_of(request))
    return ok()


@route()
async def my_sessions(request):
    u = request.state.user
    aid = u.get("account_id") or u["id"]
    rs = db.q("SELECT token_hash, created_at, last_seen_at, ip, user_agent FROM sessions WHERE COALESCE(account_id,user_id)=? ORDER BY last_seen_at DESC", (aid,))
    return ok({"sessions": [{"id": r["token_hash"][:16], "current": r["token_hash"] == u["session_hash"],
                             "created_at": r["created_at"], "last_seen_at": r["last_seen_at"], "ip": r["ip"],
                             "user_agent": r["user_agent"]} for r in rs]})


@route()
async def revoke_session(request):
    u = request.state.user
    aid = u.get("account_id") or u["id"]
    sid = request.path_params["sid"]
    db.x("DELETE FROM sessions WHERE COALESCE(account_id,user_id)=? AND substr(token_hash,1,16)=? AND token_hash<>?", (aid, sid, u["session_hash"]))
    invalidate_user_cache(aid)
    return ok()


@route()
async def totp_begin(request):
    u = request.state.user
    aid = u.get("account_id") or u["id"]
    secret = security.totp_new_secret()
    tok = security.sign("totp-setup", f"{aid}:{secret}", 600)
    uri = f"otpauth://totp/{config.settings.site_name}:{u.get('account_username') or u['username']}?secret={secret}&issuer={config.settings.site_name}"
    return ok({"secret": secret, "uri": uri, "token": tok})


@route()
async def totp_enable(request):
    u = request.state.user
    aid = u.get("account_id") or u["id"]
    d = await body(request)
    secret, tok, code = d.get("secret", ""), d.get("token", ""), d.get("code", "")
    if not security.verify("totp-setup", f"{aid}:{secret}", tok):
        raise ApiError(400, "Phiên cài đặt đã hết hạn, thử lại")
    if not security.totp_verify(secret, code):
        raise ApiError(400, "Mã không đúng, kiểm tra giờ trên điện thoại")
    db.x("UPDATE users SET totp_secret=? WHERE id=?", (secret, aid))
    invalidate_user_cache(aid)
    db.audit("totp_enable", aid, None, ip_of(request))
    return ok()


@route()
async def totp_disable(request):
    u = request.state.user
    aid = u.get("account_id") or u["id"]
    d = await body(request)
    r = db.q1("SELECT pw_hash FROM users WHERE id=?", (aid,))
    if not security.verify_password(d.get("password") or "", r["pw_hash"]):
        raise ApiError(400, "Mật khẩu không đúng")
    db.x("UPDATE users SET totp_secret=NULL WHERE id=?", (aid,))
    invalidate_user_cache(aid)
    db.audit("totp_disable", aid, None, ip_of(request))
    return ok()


routes = [
    Route("/api/auth/status", status),
    Route("/api/auth/setup", setup, methods=["POST"]),
    Route("/api/auth/login", login, methods=["POST"]),
    Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/auth/me", me),
    Route("/api/auth/register", register, methods=["POST"]),
    Route("/api/auth/invite/{code}", invite_info),
    Route("/api/auth/password", change_password, methods=["POST"]),
    Route("/api/auth/sessions", my_sessions),
    Route("/api/auth/sessions/{sid}", revoke_session, methods=["DELETE"]),
    Route("/api/auth/totp/begin", totp_begin, methods=["POST"]),
    Route("/api/auth/totp/enable", totp_enable, methods=["POST"]),
    Route("/api/auth/totp/disable", totp_disable, methods=["POST"]),
]
