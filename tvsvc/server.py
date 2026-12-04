"""Dịch vụ cho app Android TV (chạy riêng cạnh web hgvm-movie, dùng chung DB + thư viện).

- Ghép thiết bị: TV xin mã -> người dùng mở /tv trên điện thoại, đăng nhập tài khoản HGVM, xác nhận -> TV nhận token.
  Token là một phiên thật trong bảng `sessions` (hiện trong "Thiết bị đăng nhập" của web, xoá ở đó là TV đăng xuất).
- Danh mục/tìm kiếm/danh sách/ảnh: chuyển tiếp nguyên sang web (http://127.0.0.1:8090) kèm cookie phiên + IP thật,
  nên quyền xem, phim trẻ em, danh mục được phép... giống hệt web. Chỉ cho qua các API đọc + danh sách của tôi.
- Phát: HLS VOD + AES-128 (tvsvc/hls.py), tiến độ ghi vào bảng `progress` chung -> xem dở trên TV, web cũng thấy.

Không sửa app/ hay web/: chỉ import các hàm sẵn có của app (db, access, decide, subs...) từ image hgvm-movie.
"""
import asyncio
import contextlib
import datetime
import hashlib
import html
import json
import logging
import os
import re
import secrets
import time
from collections import defaultdict, deque

import requests
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from app import access, config, db, errors, notify, security  # type: ignore
from app.library import probe  # type: ignore
from app.stream import api as web_stream  # type: ignore
from app.stream import subs as subs_mod  # type: ignore
from app.stream.manager import decide  # type: ignore

from . import hls

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("hgvm.tv")

MAIN = os.environ.get("HGVM_TV_MAIN", "http://127.0.0.1:8090").rstrip("/")
PUBLIC_URL = os.environ.get("HGVM_TV_PUBLIC_URL", "http://192.168.88.243:8092").rstrip("/")
TOKEN_DAYS = int(os.environ.get("HGVM_TV_TOKEN_DAYS", "180"))
MAX_TRANSCODES = int(os.environ.get("HGVM_TV_MAX_TRANSCODES", "4"))
APP_DIR = os.path.join(config.settings.data_dir, "tv-app")  # hgvm-tv.apk + app.json (bản mới cho app tự cập nhật)
PREFIX = "hgvmtv_"

SESSIONS = {}  # sid -> hls.Session
PAIRS = {}     # user_code -> dict (trong bộ nhớ, sống 10 phút)
_hits = defaultdict(deque)
_ucache = {}
_http = requests.Session()


class Err(Exception):
    def __init__(self, status, msg, data=None):
        self.status, self.msg, self.data = status, msg, data


def jerr(status, msg, data=None):
    return JSONResponse({"error": msg, **(data or {})}, status_code=status)


def ip_of(request):
    return security.client_ip(request.client.host if request.client else "", request.headers)


def limit(key, n, window):
    now = time.time()
    dq = _hits[key]
    while dq and dq[0] < now - window:
        dq.popleft()
    if len(dq) >= n:
        raise Err(429, "Thử quá nhiều lần, vui lòng đợi ít phút")
    dq.append(now)


async def jbody(request):
    try:
        d = await request.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


# ---------- xác thực bằng token TV ----------
def bearer(request):
    h = request.headers.get("authorization") or ""
    return h[7:].strip() if h.lower().startswith("bearer ") else ""


def load_user(request):
    tok = bearer(request)
    if not tok.startswith(PREFIX):
        return None, None
    th = security.token_hash(tok)
    now = time.time()
    hit = _ucache.get(th)
    if hit and hit[0] > now:
        return hit[1], tok
    user = access.session_user(th)  # hồ sơ đang dùng + thiết lập của tài khoản chính (dùng chung với web)
    if not user:
        _ucache.pop(th, None)
        return None, None
    r = {"s_exp": user["s_exp"], "s_seen": user["s_seen"]}
    user["session_hash"] = th
    if now - r["s_seen"] > 300:
        exp = r["s_exp"]
        if exp - now < (TOKEN_DAYS - 30) * 86400:  # gia hạn trượt: TV dùng thường xuyên thì không phải ghép lại
            exp = int(now) + TOKEN_DAYS * 86400
        db.x("UPDATE sessions SET last_seen_at=?, ip=?, expires_at=? WHERE token_hash=?", (int(now), ip_of(request), exp, th))
    _ucache[th] = (now + 30, user)
    return user, tok


def _max_streams(user):
    """Đọc thẳng DB (không qua _ucache 30 giây): quản trị vừa đổi giới hạn là có hiệu lực ngay."""
    r = db.q1("SELECT max_streams FROM users WHERE id=?", (user.get("account_id") or user["id"],))
    return int((r["max_streams"] if r else None) or user.get("max_streams") or 2)


def authed(fn):
    async def w(request):
        try:
            user, tok = load_user(request)
            if not user:
                return jerr(401, "Chưa đăng nhập hoặc thiết bị đã bị đăng xuất")
            request.state.user, request.state.token = user, tok
            return await fn(request)
        except Err as e:
            return jerr(e.status, e.msg, e.data)
    return w


# ---------- ghép thiết bị ----------
CODE_ALPHA = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # bỏ 0/O/1/I/L


def _new_user_code():
    while True:
        c = "".join(secrets.choice(CODE_ALPHA) for _ in range(8))
        c = c[:4] + "-" + c[4:]
        if c not in PAIRS:
            return c


def _norm_code(c):
    c = re.sub(r"[^A-Z0-9]", "", (c or "").upper())
    return c[:4] + "-" + c[4:] if len(c) == 8 else ""


def _gc_pairs():
    now = time.time()
    for k, p in list(PAIRS.items()):
        if p["expires"] < now - 60:
            PAIRS.pop(k, None)


async def pair_start(request):
    try:
        ip = ip_of(request)
        if not security.is_lan(ip):
            raise Err(403, "Chỉ ghép TV trong mạng nhà")
        limit("pair:" + ip, 20, 3600)
        d = await jbody(request)
        _gc_pairs()
        code = _new_user_code()
        dev = secrets.token_urlsafe(32)
        PAIRS[code] = {"device_hash": security.token_hash(dev), "name": str(d.get("name") or "Android TV")[:60],
                       "model": str(d.get("model") or "")[:80], "app": str(d.get("app_version") or "")[:20], "ip": ip,
                       "expires": time.time() + 600, "token": None, "user": None, "denied": False, "last_poll": 0}
        return JSONResponse({"device_code": dev, "user_code": code, "verify_url": f"{PUBLIC_URL}/tv?code={code}",
                             "short_url": f"{PUBLIC_URL}/tv", "expires_in": 600, "interval": 3})
    except Err as e:
        return jerr(e.status, e.msg)


async def pair_poll(request):
    d = await jbody(request)
    dh = security.token_hash(str(d.get("device_code") or ""))
    p = next((p for p in PAIRS.values() if p["device_hash"] == dh), None)
    if not p or p["expires"] < time.time():
        return JSONResponse({"status": "expired"})
    if p["denied"]:
        return JSONResponse({"status": "denied"})
    if p["token"]:
        tok, user = p["token"], p["user"]
        PAIRS.pop(next(k for k, v in PAIRS.items() if v is p), None)  # dùng 1 lần
        return JSONResponse({"status": "ok", "token": tok, "user": user})
    return JSONResponse({"status": "pending"})


async def pair_lookup(request):
    try:
        limit("look:" + ip_of(request), 60, 900)
    except Err as e:
        return jerr(e.status, e.msg)
    code = _norm_code(request.query_params.get("code"))
    p = PAIRS.get(code)
    if not p or p["expires"] < time.time():
        return jerr(404, "Mã không đúng hoặc đã hết hạn – xem lại mã trên TV")
    return JSONResponse({"name": p["name"], "model": p["model"], "ip": p["ip"], "lan": security.is_lan(p["ip"])})


async def pair_approve(request):
    try:
        ip = ip_of(request)
        if not security.is_lan(ip):
            raise Err(403, "Chỉ xác nhận được trong mạng nhà")
        limit("approve:" + ip, 12, 900)
        d = await jbody(request)
        code = _norm_code(d.get("code"))
        p = PAIRS.get(code)
        if not p or p["expires"] < time.time():
            raise Err(404, "Mã không đúng hoặc đã hết hạn – xem lại mã trên TV")
        if d.get("deny"):
            p["denied"] = True
            return JSONResponse({"ok": True})
        u = None
        if not d.get("username"):
            # đã đăng nhập sẵn (cookie web khi chung tên miền, hoặc một TV đã ghép): duyệt không cần mật khẩu
            tok = request.cookies.get("hgvm_s") or bearer(request)
            if tok:
                r = db.q1("""SELECT a.* FROM sessions s JOIN users u ON u.id=s.user_id JOIN users a ON a.id=COALESCE(u.parent_id, u.id)
                             WHERE s.token_hash=? AND s.expires_at>?""",
                          (security.token_hash(tok), time.time()))
                u = r
            if not u:
                raise Err(403, "Nhập tên đăng nhập và mật khẩu")
        else:
            u = db.q1("SELECT * FROM users WHERE username=? AND parent_id IS NULL", (str(d.get("username") or "").strip(),))
            if not u or not security.verify_password(str(d.get("password") or ""), u["pw_hash"]):
                raise Err(403, "Sai tên đăng nhập hoặc mật khẩu")
        if not u["is_active"] or (u["expires_at"] and u["expires_at"] < time.time()):
            raise Err(403, "Tài khoản đã bị khoá hoặc hết hạn")
        if d.get("username") and u["totp_secret"] and not security.totp_verify(u["totp_secret"], str(d.get("totp") or "")):
            raise Err(403, "Tài khoản bật xác thực 2 bước: nhập mã 6 số" if not d.get("totp") else "Mã xác thực không đúng")
        tok = PREFIX + secrets.token_urlsafe(32)
        now = db.now()
        ua = f"HGVM TV · {p['name']}" + (f" ({p['model']})" if p["model"] and p["model"] not in p["name"] else "")
        db.x("INSERT INTO sessions(token_hash,user_id,account_id,created_at,expires_at,last_seen_at,ip,user_agent) VALUES(?,?,?,?,?,?,?,?)",
             (security.token_hash(tok), u["id"], u["id"], now, now + TOKEN_DAYS * 86400, now, p["ip"], ua[:300]))
        db.audit("tv_pair", u["id"], {"device": p["name"], "model": p["model"], "tv_ip": p["ip"]}, ip)
        p["token"] = tok
        p["user"] = {"id": u["id"], "username": u["username"], "display_name": u["display_name"] or u["username"],
                     "is_kid": bool(u["is_kid"])}
        return JSONResponse({"ok": True, "name": p["name"]})
    except Err as e:
        return jerr(e.status, e.msg)


# ---------- đường hầm riêng (NetBird): đăng nhập tài khoản HGVM -> cấp mã gia nhập + phiên TV ----------
NB_API = os.environ.get("HGVM_NB_API", "http://127.0.0.1:8081/api").rstrip("/")
NB_PAT = os.environ.get("HGVM_NB_PAT", "")
NB_GROUP = os.environ.get("HGVM_NB_GROUP", "")
NB_MGMT = os.environ.get("HGVM_NB_MGMT", "https://netbird.hgvm.io.vn")
NB_TARGET = os.environ.get("HGVM_TUNNEL_TARGET", "")  # ip:port của hgvm-gate trong đường hầm
# web (hgvm-movie) qua đường hầm: cùng IP với hgvm-gate, cổng 80
NB_PREFIX = os.environ.get("HGVM_TUNNEL_PREFIX", "10.77.")  # dải IP đường hầm (NetBird)
NB_WEB_TARGET = os.environ.get("HGVM_TUNNEL_WEB_TARGET", "") or (NB_TARGET.rsplit(":", 1)[0] + ":80" if NB_TARGET else "")


def _nb_setup_key(label):
    r = _http.post(NB_API + "/setup-keys", timeout=10, headers={"Authorization": "Token " + NB_PAT},
                   json={"name": label[:60], "type": "one-off", "expires_in": 86400, "auto_groups": [NB_GROUP],
                         "usage_limit": 1, "ephemeral": False})
    r.raise_for_status()
    return r.json()["key"]


TUN_WAIT = 900  # yêu cầu gia nhập từ ngoài chờ quản trị duyệt tối đa 15 phút


def _tun_table():
    db.x("""CREATE TABLE IF NOT EXISTS tunnel_requests(
        id TEXT PRIMARY KEY, secret_hash TEXT NOT NULL, user_id INTEGER NOT NULL, client TEXT, name TEXT, model TEXT,
        ip TEXT, code TEXT, created_at INTEGER NOT NULL, device_id TEXT, status TEXT NOT NULL DEFAULT 'pending',
        decided_at INTEGER, decided_by TEXT, tg_msg INTEGER)""")
    db.x("""CREATE TABLE IF NOT EXISTS tunnel_devices(
        token_hash TEXT PRIMARY KEY, device_id TEXT, user_id INTEGER, name TEXT, created_at INTEGER)""")


def _user_public(u):
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"] or u["username"],
            "is_kid": bool(u["is_kid"])}


def _nb(method, path, **kw):
    r = _http.request(method, NB_API + path, timeout=10, headers={"Authorization": "Token " + NB_PAT}, **kw)
    r.raise_for_status()
    return r.json() if r.content else None


def _tun_forget_old(device_id):
    """Máy này gia nhập lại (cài lại app / đăng nhập lại): xoá bản ghi NetBird + phiên cũ của chính nó.
    Nhận ra máy cũ qua device_id (ANDROID_ID, giữ nguyên khi cài lại) và IP đường hầm phiên cũ đã dùng."""
    if not device_id:
        return
    olds = db.q("""SELECT d.token_hash, d.name, d.created_at, s.ip FROM tunnel_devices d
                   LEFT JOIN sessions s ON s.token_hash=d.token_hash WHERE d.device_id=?""", (device_id,))
    ips = {r["ip"] for r in olds if r["ip"] and r["ip"].startswith(NB_PREFIX)}

    def _ts(v):
        try:
            return datetime.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except Exception:  # noqa: BLE001
            return 0

    def mine(p):  # IP đường hầm phiên cũ đã dùng, hoặc cùng tên + gia nhập ngay sau lần cấp mã cũ (<= 30 phút)
        return p["ip"] in ips or any(p["name"] == r["name"] and r["created_at"] - 60 <= _ts(p.get("created_at") or "") <= r["created_at"] + 1800
                                     for r in olds)
    if olds:
        try:
            for p in _nb("GET", "/peers"):
                if mine(p) and any(g["id"] == NB_GROUP for g in p.get("groups", [])):
                    _nb("DELETE", "/peers/" + p["id"])
                    log.info("đường hầm: xoá bản ghi cũ %s %s", p["name"], p["ip"])
        except Exception as e:  # noqa: BLE001
            log.warning("đường hầm: xoá bản ghi cũ lỗi: %s", e)
    for r in olds:
        db.x("DELETE FROM sessions WHERE token_hash=?", (r["token_hash"],))
        db.x("DELETE FROM tunnel_devices WHERE token_hash=?", (r["token_hash"],))


def tun_prune(days=60):
    """Dọn thiết bị thành viên không hoạt động lâu (mất máy, bỏ app...)."""
    lim = time.time() - days * 86400
    n = 0
    for p in _nb("GET", "/peers"):
        if p.get("connected") or not any(g["id"] == NB_GROUP for g in p.get("groups", [])):
            continue
        try:
            seen = datetime.datetime.fromisoformat(p["last_seen"].replace("Z", "+00:00")).timestamp()
        except Exception:  # noqa: BLE001
            continue
        if seen < lim:
            _nb("DELETE", "/peers/" + p["id"])
            log.info("đường hầm: dọn %s %s (không hoạt động từ %s)", p["name"], p["ip"], p["last_seen"])
            n += 1
    return n


async def tun_pruner():
    while True:
        await asyncio.sleep(3600)
        if NB_PAT and NB_GROUP:
            try:
                await run_in_threadpool(tun_prune)
            except Exception as e:  # noqa: BLE001
                log.warning("đường hầm: dọn lỗi: %s", e)
        await asyncio.sleep(6 * 3600)


async def _tun_issue(u, kind, name, model, ip, device_id=""):
    """Cấp mã gia nhập NetBird + phiên. kind: "phone" (app WebView -> phiên web), "app" (app điện thoại gốc ->
    phiên kiểu TV, gọi dịch vụ này qua :8092), "pc" (app Windows: web qua proxy localhost -> phiên web), "tv"."""
    phone = kind in ("phone", "pc")
    try:
        key = await run_in_threadpool(_nb_setup_key, f"{u['username']} · {name}")
    except Exception as e:  # noqa: BLE001
        log.warning("enroll: tạo mã NetBird lỗi: %s", e)
        raise Err(502, "Máy chủ đường hầm đang lỗi, thử lại sau")
    # điện thoại: phiên web (cookie hgvm_s trong WebView); TV: phiên TV như khi ghép mã
    tok = (secrets.token_urlsafe(32) if phone else PREFIX + secrets.token_urlsafe(32))
    now = db.now()
    ua = {"phone": "HGVM Điện thoại · ", "app": "HGVM App điện thoại · ", "pc": "HGVM Windows · "}.get(kind, "HGVM TV · ") + name + (f" ({model})" if model and model not in name else "") + " · đường hầm"
    await run_in_threadpool(_tun_forget_old, device_id)
    db.x("INSERT INTO sessions(token_hash,user_id,account_id,created_at,expires_at,last_seen_at,ip,user_agent) VALUES(?,?,?,?,?,?,?,?)",
         (security.token_hash(tok), u["id"], u["id"], now, now + TOKEN_DAYS * 86400, now, ip, ua[:300]))
    if device_id:
        db.x("INSERT OR REPLACE INTO tunnel_devices(token_hash,device_id,user_id,name,created_at) VALUES(?,?,?,?,?)",
             (security.token_hash(tok), device_id, u["id"], name, now))
    db.audit("tv_tunnel_enroll", u["id"], {"device": name, "model": model}, ip)
    log.info("enroll user=%s device=%s ip=%s", u["username"], name, ip)
    return JSONResponse({"mgmt": NB_MGMT, "setup_key": key, "target": NB_WEB_TARGET if phone else NB_TARGET, "token": tok,
                         "user": _user_public(u)})


def _tg_keyboard(rid):
    return json.dumps({"inline_keyboard": [[{"text": "✅ Duyệt", "callback_data": "tun:ok:" + rid},
                                            {"text": "⛔ Từ chối", "callback_data": "tun:no:" + rid}]]})


def _tg_request(rid, u, name, model, ip, code):
    """Báo quản trị qua Telegram kèm nút Duyệt/Từ chối (duyệt được cả khi đang ở ngoài)."""
    tok, chat = notify.creds()
    if not tok or not chat:
        return
    text = (f"{config.settings.site_name}: thiết bị MỚI xin vào từ Internet\n"
            f"Tài khoản: {u['display_name'] or u['username']} ({u['username']})\n"
            f"Thiết bị: {name}{(' · ' + model) if model else ''}\nIP: {ip}\nMã trên thiết bị: {code}\n"
            f"Không phải người nhà -> bấm Từ chối và đổi mật khẩu tài khoản này.")
    try:
        r = notify._api(tok, "sendMessage", {"chat_id": chat, "text": text, "reply_markup": _tg_keyboard(rid)})
        if r.get("ok"):
            db.x("UPDATE tunnel_requests SET tg_msg=? WHERE id=?", (r["result"]["message_id"], rid))
        else:
            log.warning("telegram: %s", r.get("description"))
    except Exception as e:  # noqa: BLE001
        log.warning("telegram: %s", e)


def tun_decide(rid, approve, by):
    """Duyệt/từ chối (Telegram hoặc trang quản trị). Trả về (ok, thông báo)."""
    r = db.q1("SELECT * FROM tunnel_requests WHERE id=?", (rid,))
    if not r:
        return False, "Không tìm thấy yêu cầu"
    if r["status"] != "pending":
        return False, "Yêu cầu đã được xử lý trước đó"
    if r["created_at"] < db.now() - TUN_WAIT:
        return False, "Yêu cầu đã hết hạn"
    db.x("UPDATE tunnel_requests SET status=?, decided_at=?, decided_by=? WHERE id=? AND status='pending'",
         ("approved" if approve else "denied", db.now(), by[:60], rid))
    db.audit("tv_tunnel_" + ("approve" if approve else "deny"), r["user_id"], {"device": r["name"], "ip": r["ip"], "by": by}, None)
    return True, ("Đã duyệt" if approve else "Đã từ chối")


def _tg_poll_once(offset):
    tok, chat = notify.creds()
    if not tok or not chat:
        return offset, False
    r = notify._api(tok, "getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": '["callback_query"]'}, timeout=35)
    for upd in r.get("result", []) if r.get("ok") else []:
        offset = max(offset, upd["update_id"] + 1)
        cq = upd.get("callback_query") or {}
        data = cq.get("data") or ""
        msg = cq.get("message") or {}
        if not data.startswith("tun:"):
            continue
        if str((msg.get("chat") or {}).get("id")) != str(chat):  # chỉ chấp nhận nút bấm trong nhóm/chat quản trị
            notify._api(tok, "answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": "Không có quyền"})
            continue
        _, act, rid = data.split(":", 2)
        who = (cq.get("from") or {}).get("first_name") or "Telegram"
        ok_, m = tun_decide(rid, act == "ok", "Telegram · " + who)
        notify._api(tok, "answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": m})
        if msg.get("message_id"):
            mark = ("\n\n✅ ĐÃ DUYỆT bởi " if act == "ok" else "\n\n⛔ ĐÃ TỪ CHỐI bởi ") + who if ok_ else "\n\n(" + m + ")"
            notify._api(tok, "editMessageText", {"chat_id": chat, "message_id": msg["message_id"], "text": (msg.get("text") or "") + mark})
    return offset, True


async def tg_poller():
    """Chỉ nghe Telegram khi đang có yêu cầu chờ duyệt (không giữ kết nối thường trực)."""
    offset = 0
    while True:
        try:
            pend = db.q1("SELECT COUNT(*) n FROM tunnel_requests WHERE status='pending' AND created_at>?", (db.now() - TUN_WAIT,))["n"]
            if not pend:
                await asyncio.sleep(5)
                continue
            offset, ok_ = await run_in_threadpool(_tg_poll_once, offset)
            if not ok_:
                await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("telegram poll")
            await asyncio.sleep(10)


async def tunnel_enroll(request):
    """Thiết bị ở xa (chưa có đường hầm) gọi qua https://netbird.hgvm.io.vn/hgvm/enroll – cổng công khai duy nhất.

    Trong mạng nhà: đúng tài khoản là cấp ngay. Từ Internet: tạo yêu cầu chờ quản trị duyệt (Telegram / trang quản trị);
    thiết bị gửi lại {request_id, secret} mỗi vài giây cho tới khi được duyệt.
    """
    try:
        if not (NB_PAT and NB_GROUP and NB_TARGET):
            raise Err(503, "Máy chủ chưa bật kết nối từ xa")
        ip = ip_of(request)
        d = await jbody(request)
        if d.get("request_id"):  # đang chờ duyệt
            limit("enrollwait:" + ip, 400, 900)
            r = db.q1("SELECT * FROM tunnel_requests WHERE id=?", (str(d["request_id"]),))
            if not r or not secrets.compare_digest(r["secret_hash"], security.token_hash(str(d.get("secret") or ""))):
                raise Err(404, "Yêu cầu không tồn tại – đăng nhập lại")
            if r["status"] == "denied":
                raise Err(403, "Quản trị đã từ chối thiết bị này")
            if r["status"] == "done":
                raise Err(409, "Yêu cầu đã dùng – đăng nhập lại")
            if r["status"] == "pending":
                if r["created_at"] < db.now() - TUN_WAIT:
                    raise Err(410, "Hết thời gian chờ duyệt – đăng nhập lại")
                return JSONResponse({"pending": True, "code": r["code"]}, status_code=202)
            u = db.q1("SELECT * FROM users WHERE id=?", (r["user_id"],))
            if not u or not u["is_active"]:
                raise Err(403, "Tài khoản đã bị khoá")
            db.x("UPDATE tunnel_requests SET status='done' WHERE id=?", (r["id"],))
            return await _tun_issue(u, r["client"] if r["client"] in ("phone", "app", "pc") else "tv", r["name"], r["model"] or "", ip, r["device_id"] or "")
        limit("enroll:" + ip, 8, 900)
        limit("enroll:*", 60, 3600)
        u = db.q1("SELECT * FROM users WHERE username=? AND parent_id IS NULL", (str(d.get("username") or "").strip(),))
        if not u or not security.verify_password(str(d.get("password") or ""), u["pw_hash"]):
            raise Err(403, "Sai tên đăng nhập hoặc mật khẩu")
        if not u["is_active"] or (u["expires_at"] and u["expires_at"] < time.time()):
            raise Err(403, "Tài khoản đã bị khoá hoặc hết hạn")
        if u["totp_secret"] and not security.totp_verify(u["totp_secret"], str(d.get("totp") or "")):
            raise _need_totp(d)
        kind = d.get("client") if d.get("client") in ("phone", "app", "pc") else "tv"
        name = str(d.get("name") or {"tv": "Android TV", "pc": "Máy tính"}.get(kind, "Điện thoại"))[:60]
        model = str(d.get("model") or "")[:80]
        device_id = re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("device_id") or ""))[:64]
        if security.is_lan(ip):
            return await _tun_issue(u, kind, name, model, ip, device_id)
        # từ Internet: chờ quản trị duyệt (tài khoản bị lộ cũng không tự thêm được thiết bị)
        limit("enrollreq:" + str(u["id"]), 5, 3600)
        rid, sec, code = secrets.token_urlsafe(12), secrets.token_urlsafe(24), f"{secrets.randbelow(1000000):06d}"
        db.x("INSERT INTO tunnel_requests(id,secret_hash,user_id,client,name,model,ip,code,created_at,device_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
             (rid, security.token_hash(sec), u["id"], kind, name, model, ip, code, db.now(), device_id))
        db.audit("tv_tunnel_request", u["id"], {"device": name, "model": model}, ip)
        log.info("enroll chờ duyệt user=%s device=%s ip=%s", u["username"], name, ip)
        await run_in_threadpool(_tg_request, rid, u, name, model, ip, code)
        return JSONResponse({"pending": True, "request_id": rid, "secret": sec, "code": code, "expires_in": TUN_WAIT,
                             "user": _user_public(u)}, status_code=202)
    except Err as e:
        return jerr(e.status, e.msg, {"need_totp": True} if e.msg.startswith("Tài khoản bật xác thực") else None)


def _need_totp(d):
    return Err(403, "Tài khoản bật xác thực 2 bước: nhập mã 6 số" if not d.get("totp") else "Mã xác thực không đúng")


PAIR_PAGE = """<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Đăng nhập TV – HGVM</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#141414;color:#eee;margin:0;padding:24px}
.box{max-width:380px;margin:0 auto}h1{font-size:22px;margin:0 0 4px}p{color:#aaa;line-height:1.45}
label{display:block;font-size:14px;color:#bbb;margin:14px 0 6px}
input{width:100%;box-sizing:border-box;padding:12px;font-size:17px;border-radius:8px;border:1px solid #444;background:#222;color:#fff}
#code{letter-spacing:3px;text-transform:uppercase;font-weight:600}
button{width:100%;padding:13px;margin-top:18px;font-size:17px;border:0;border-radius:8px;background:#e50914;color:#fff;font-weight:600}
button.ghost{background:#333}.dev{background:#1f1f1f;border-radius:8px;padding:12px;margin-top:14px;display:none}
.err{color:#ff6b6b;margin-top:12px;min-height:1.2em}.ok{font-size:18px;color:#7ee787}
</style></head><body><div class="box">
<h1>Đăng nhập TV</h1><p>Nhập mã đang hiện trên TV, rồi đăng nhập bằng tài khoản xem phim của bạn.</p>
<div id="form">
<label>Mã trên TV</label><input id="code" maxlength="9" autocomplete="off" value="__CODE__">
<div class="dev" id="dev"></div>
<label>Tên đăng nhập</label><input id="u" autocomplete="username" autocapitalize="none">
<label>Mật khẩu</label><input id="p" type="password" autocomplete="current-password">
<div id="tw" style="display:none"><label>Mã xác thực 2 bước</label><input id="t" inputmode="numeric" maxlength="6"></div>
<button id="go">Cho phép TV này</button><button class="ghost" id="no">Không phải tôi – từ chối</button>
<div class="err" id="err"></div></div>
<div id="done" style="display:none"><p class="ok">Xong! TV sẽ tự vào trang chủ sau vài giây.</p></div>
</div><script>
const $=id=>document.getElementById(id);
async function look(){const c=$('code').value.trim();if(c.replace(/[^A-Za-z0-9]/g,'').length<8){$('dev').style.display='none';return}
 const r=await fetch('/tv/pair/lookup?code='+encodeURIComponent(c));const d=await r.json();
 $('dev').style.display='block';$('dev').textContent=r.ok?('📺 '+d.name+(d.model?' · '+d.model:'')+' · IP '+d.ip+(d.lan?' (trong nhà)':' (ngoài Internet!)')):d.error}
async function send(deny){$('err').textContent='';
 const r=await fetch('/tv/pair/approve',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({code:$('code').value,username:$('u').value,password:$('p').value,totp:$('t').value,deny})});
 const d=await r.json();if(r.ok){$('form').style.display='none';$('done').style.display='block';
  if(deny)$('done').innerHTML='<p>Đã từ chối.</p>';return}
 if((d.error||'').includes('2 bước'))$('tw').style.display='block';$('err').textContent=d.error||'Lỗi'}
$('code').addEventListener('input',look);$('go').onclick=()=>send(false);$('no').onclick=()=>send(true);look();
</script></body></html>"""


async def pair_page(request):
    code = _norm_code(request.query_params.get("code")) or ""
    return HTMLResponse(PAIR_PAGE.replace("__CODE__", html.escape(code)), headers={"Cache-Control": "no-store"})


async def root(request):
    return RedirectResponse("/tv")


# ---------- điều khiển TV từ điện thoại ("Phát trên TV", điều khiển từ xa) ----------
# TV (app TV đang mở) giữ một request chờ lệnh (/tv/remote/poll, tối đa ~25 s) và báo trạng thái đang phát.
# Điện thoại cùng tài khoản thấy danh sách TV đang bật và gửi lệnh. Tất cả trong bộ nhớ (1 worker).
REMOTE = {}  # token_hash của TV -> {acct, name, seen, state, q: list, ev: asyncio.Event}
REMOTE_CMDS = {"play", "pause", "resume", "toggle", "seek", "seek_by", "stop", "next", "vol_up", "vol_down", "mute", "subs", "home"}


def _acct_of(user):
    return user.get("account_id") or user["id"]


def _tv_name(user):
    r = db.q1("SELECT user_agent FROM sessions WHERE token_hash=?", (user["session_hash"],))
    ua = (r["user_agent"] if r else "") or ""
    name = ua.split("·")[1].strip() if ua.startswith("HGVM TV") and "·" in ua else "Android TV"
    return re.sub(r"\s*\(.*\)\s*$", "", name)[:60] or "Android TV"


def _remote_entry(user):
    th = user["session_hash"]
    e = REMOTE.get(th)
    if not e:
        e = REMOTE[th] = {"acct": _acct_of(user), "name": _tv_name(user), "seen": 0, "state": {}, "q": [], "ev": asyncio.Event(),
                          "id": th[:12], "profile": user.get("display_name")}
    e["profile"] = user.get("display_name") or e.get("profile")
    return e


def _clean_state(d):
    st = d if isinstance(d, dict) else {}
    keep = {"title_id": str, "episode_id": str, "label": str, "pos": (int, float), "dur": (int, float), "paused": bool,
            "playing": bool, "subs": bool, "poster": str}
    return {k: st[k] for k, t in keep.items() if k in st and isinstance(st[k], t)}


@authed
async def remote_poll(request):
    """TV chờ lệnh. Gửi kèm trạng thái hiện tại; trả về ngay khi có lệnh, hoặc sau ~25 s nếu không có."""
    e = _remote_entry(request.state.user)
    d = await jbody(request)
    if "state" in d:
        e["state"] = _clean_state(d.get("state"))
    e["seen"] = time.time()
    if not e["q"]:
        e["ev"].clear()
        try:
            await asyncio.wait_for(e["ev"].wait(), timeout=float(d.get("wait") or 25))
        except asyncio.TimeoutError:
            pass
    cmds, e["q"] = e["q"], []
    e["seen"] = time.time()
    return JSONResponse({"cmds": cmds})


@authed
async def remote_state(request):
    """TV báo trạng thái ngay khi đổi (phát/tạm dừng/tua/hết phim) để điện thoại cập nhật nhanh."""
    e = _remote_entry(request.state.user)
    e["state"] = _clean_state((await jbody(request)).get("state"))
    e["seen"] = time.time()
    return JSONResponse({"ok": True})


def _remote_list(user):
    acct, now = _acct_of(user), time.time()
    for k in [k for k, v in REMOTE.items() if now - v["seen"] > 3600]:
        REMOTE.pop(k, None)
    return [{"id": v["id"], "name": v["name"], "profile": v.get("profile"), "state": v["state"], "age": round(now - v["seen"])}
            for k, v in REMOTE.items() if v["acct"] == acct and now - v["seen"] < 40 and k != user["session_hash"]]


@authed
async def remote_devices(request):
    return JSONResponse({"devices": _remote_list(request.state.user)})


@authed
async def remote_send(request):
    user = request.state.user
    d = await jbody(request)
    cmd = str(d.get("cmd") or "")
    if cmd not in REMOTE_CMDS:
        raise Err(400, "Lệnh không hợp lệ")
    acct = _acct_of(user)
    e = next((v for v in REMOTE.values() if v["id"] == d.get("device") and v["acct"] == acct), None)
    if not e or time.time() - e["seen"] > 40:
        raise Err(404, "TV không còn bật app HGVM (mở app trên TV rồi thử lại)")
    limit("remote:" + str(user["id"]), 120, 60)
    c = {"cmd": cmd, "at": time.time(), "from": (user.get("display_name") or "")[:30]}
    if cmd == "play":
        tid = str(d.get("title_id") or "")
        if not tid or not access.can_see(user, tid):
            raise Err(404, "Không tìm thấy phim")
        c.update(title_id=tid, episode_id=d.get("episode_id") or None, label=str(d.get("label") or "")[:120])
        if isinstance(d.get("start"), (int, float)):
            c["start"] = float(d["start"])
    if cmd in ("seek", "seek_by") and isinstance(d.get("pos"), (int, float)):
        c["pos"] = float(d["pos"])
    e["q"] = (e["q"] + [c])[-10:]
    e["ev"].set()
    log.info("remote %s -> %s: %s", user["id"], e["name"], cmd)
    return JSONResponse({"ok": True})


@authed
async def logout(request):
    db.x("DELETE FROM sessions WHERE token_hash=?", (request.state.user["session_hash"],))
    _ucache.pop(request.state.user["session_hash"], None)
    return JSONResponse({"ok": True})


# ---------- chuyển tiếp API danh mục sang web ----------
ALLOW = [
    ("GET", r"/api/(home|categories|hot|theatrical|titles|search|watchlist|history|auth/me)"),
    ("GET", r"/api/titles/[A-Za-z0-9_-]+"),
    ("POST", r"/api/watchlist/[A-Za-z0-9_-]+"), ("DELETE", r"/api/watchlist/[A-Za-z0-9_-]+"),
    ("POST", r"/api/watched"), ("DELETE", r"/api/history/[A-Za-z0-9_-]+"),
    # Khám phá (phim chưa có) + Yêu cầu phim
    ("GET", r"/api/explore"), ("GET", r"/api/explore/(movie|tv)/[0-9]+"),
    ("GET", r"/api/requests"), ("GET", r"/api/requests/search"), ("POST", r"/api/requests"), ("POST", r"/api/requests/seen"),
    # YouTube & Âm nhạc: tìm, lưu (chờ quản trị duyệt), huỷ yêu cầu
    ("GET", r"/api/yt/search"), ("GET", r"/api/yt/channel"), ("GET", r"/api/yt/playlist"), ("POST", r"/api/yt/playlist/save"), ("POST", r"/api/yt/channel/save-playlists"), ("POST", r"/api/yt/channel/save-videos"), ("GET", r"/api/yt/requests"), ("POST", r"/api/yt/requests"), ("DELETE", r"/api/yt/requests/[0-9]+"),
    # hồ sơ: TV chỉ chọn/chuyển hồ sơ (thêm/sửa hồ sơ làm trên web)
    ("GET", r"/api/profiles"), ("POST", r"/api/profiles/switch"),
    # thông báo (tập mới, phim yêu cầu đã có) – app điện thoại
    ("GET", r"/api/notifications"), ("POST", r"/api/notifications/seen"),
    ("GET", r"/img/[A-Za-z0-9_-]+/[a-z]+/[0-9]+"),
]


@authed
async def proxy(request):
    path = request.url.path
    if not any(m == request.method and re.fullmatch(rx, path) for m, rx in ALLOW):
        return jerr(404, "Không có")
    url = MAIN + path + (("?" + request.url.query) if request.url.query else "")
    data = await request.body() if request.method != "GET" else None
    headers = {"Cookie": f"hgvm_s={request.state.token}", "X-Forwarded-For": ip_of(request), "X-HGVM": "1",
               "User-Agent": (request.headers.get("user-agent") or "HGVM TV")[:200]}
    if data:
        headers["Content-Type"] = "application/json"

    def go():
        return _http.request(request.method, url, data=data, headers=headers, timeout=40, allow_redirects=False)

    try:
        r = await run_in_threadpool(go)
    except requests.RequestException as e:
        return jerr(502, f"Web HGVM không trả lời: {type(e).__name__}")
    if path == "/api/profiles/switch" and r.status_code == 200:
        _ucache.pop(request.state.user["session_hash"], None)  # hồ sơ mới có hiệu lực ngay cho /tv/play
    h = {k: r.headers[k] for k in ("Cache-Control", "ETag", "Last-Modified") if k in r.headers}
    return Response(r.content, status_code=r.status_code, media_type=r.headers.get("content-type"), headers=h)


# ---------- phát ----------
def _probe_if_needed(f):
    if f.get("probed_at") and f.get("vcodec") is not None and f.get("duration"):
        return f
    p = probe.probe(os.path.join(config.settings.roots[f["root_key"]], f["rel_path"]))
    db.x("UPDATE files SET duration=?, vcodec=?, vprofile=?, pix_fmt=?, color_transfer=?, width=?, height=?, bitrate=?, audio=?, probed_at=? WHERE id=?",
         (p["duration"], p["vcodec"], p["vprofile"], p["pix_fmt"], p["color_transfer"], p["width"], p["height"], p["bitrate"],
          json.dumps(p["audio"]), db.now(), f["id"]))
    return dict(db.q1("SELECT * FROM files WHERE id=?", (f["id"],)))


def _close(s, pos=None):
    SESSIONS.pop(s.sid, None)
    if pos is not None:
        s.client_pos = pos
    try:
        web_stream.save_progress(s.user_id, s.title_id, s.episode_id, s.client_pos, s.duration)
    except Exception:
        log.exception("lưu tiến độ")
    web_stream.play_flush(s, ended=True)
    s.close()


def _stream_slot(user):
    """Mỗi TV 1 luồng + giới hạn số thiết bị xem cùng lúc (tính chung web). Lỗi -> Err 429."""
    device = user["session_hash"]
    for s in [s for s in SESSIONS.values() if s.device == device]:
        _close(s)
    limit = _max_streams(user)
    fam = set(access.family_ids(user.get("account_id") or user["id"]))
    mine = [x for x in SESSIONS.values() if x.user_id in fam]
    web = web_stream.active_plays(user["id"], "web")
    while mine and len(mine) + len(web) >= limit:
        oldest = min(mine, key=lambda x: x.last_access)
        if time.time() - oldest.last_access <= 20:
            break
        _close(oldest)
        mine.remove(oldest)
    if len(mine) + len(web) >= limit:
        streams = web_stream.active_plays(user["id"])
        raise Err(429, web_stream.limit_message(limit, streams), {"code": "stream_limit", "limit": limit, "streams": streams})
    return device


async def yt_play(request, user, d):
    """Phát thẳng từ YouTube (không tải về máy chủ): {yt, title?, channel?, caps}."""
    from app import yt_play as ytp  # type: ignore
    from app.youtube import RE_ID, _available  # type: ignore
    vid = str(d.get("yt") or "")
    if not RE_ID.match(vid):
        raise Err(400, "Video không hợp lệ")
    tid = _available(vid)
    if tid:  # đã lưu trong thư viện -> app mở bản thư viện
        return JSONResponse({"library": tid})
    if sum(1 for s in SESSIONS.values() if s.mode == "transcode") >= MAX_TRANSCODES:
        raise Err(503, "Máy chủ đang chuyển mã quá nhiều, thử lại sau")
    ytp._seen(vid, d)
    try:
        y = await run_in_threadpool(ytp.resolve, vid)
    except Exception as e:
        raise Err(getattr(e, "status", 502), getattr(e, "message", None) or f"Không lấy được video từ YouTube: {str(e)[:150]}")
    if y.get("title") and not d.get("title"):
        ytp._seen(vid, {"title": y["title"], "channel": y.get("channel")})
    if not y.get("duration"):
        raise Err(502, "YouTube không cho biết thời lượng video")
    caps = d.get("caps") if isinstance(d.get("caps"), dict) else {}
    audio = [{"i": 0, "codec": y["acodec"], "channels": y["channels"], "lang": "und", "title": "", "default": True}] \
        if y["has_audio"] else []
    f = {"id": None, "url": y["video"], "headers": y["vheaders"], "audio_url": y["audio"], "audio_headers": y["aheaders"],
         "duration": y["duration"], "vcodec": y["vcodec"], "vprofile": "High", "pix_fmt": "yuv420p", "color_transfer": None,
         "width": y["width"], "height": y["height"], "bitrate": int((y["vbr"] or 0) * 1000) or None,
         "audio": json.dumps(audio), "subs": "[]"}
    ip = ip_of(request)
    remote = not security.is_lan(ip)
    dcaps = {"hevc": False, "hevc10": False, "maxh": min(int(caps.get("maxh") or 1080), 1080)}
    plan = decide(f, dcaps, remote, user, d.get("quality") or "auto")
    plan = dict(plan, vcopy=False, reason="Phát thẳng từ YouTube")
    device = _stream_slot(user)
    try:
        s = await run_in_threadpool(hls.Session, user, device, f, None, None, plan, 0 if audio else None,
                                    {**caps, "stereo_only": True})
    except Exception as e:
        log.exception("tạo phiên YouTube")
        raise Err(500, f"Không mở được video: {str(e)[:150]}")
    SESSIONS[s.sid] = s
    cur = db.x("INSERT INTO plays(user_id,title_id,episode_id,file_id,started_at,ip,remote,mode) VALUES(?,?,?,?,?,?,?,?)",
               (user["id"], None, None, None, db.now(), ip, int(remote), "yt"))
    s.play_id = cur.lastrowid
    ua = (db.q1("SELECT user_agent FROM sessions WHERE token_hash=?", (device,)) or {"user_agent": None})["user_agent"]
    cl = "phone" if (ua or "").startswith("HGVM App") else "tv"
    db.x("UPDATE plays SET client=?, device=?, height=?, watch_sec=0, file_id=? WHERE id=?",
         (cl, web_stream.device_name(ua or "HGVM TV"), plan.get("height"), "yt:" + vid, s.play_id))
    db.x("INSERT INTO yt_plays(user_id,yt_id,play_id,started_at) VALUES(?,?,?,?)", (user["id"], vid, s.play_id, db.now()))
    seen = db.q1("SELECT title, channel FROM yt_seen WHERE yt_id=?", (vid,))
    name = (seen and seen["title"]) or vid
    db.audit("play", user["id"], {"title": name[:120], "mode": "yt", "yt": vid, "device": "tv"}, ip)
    return JSONResponse({
        "sid": s.sid, "playlist": f"/tv/s/{s.sid}/media.m3u8", "duration": s.duration, "mode": s.mode,
        "reason": plan["reason"], "audio_desc": s.audio_desc,
        "audio": [{"idx": t["i"], "label": "Âm thanh", "lang": t["lang"], "desc": t["desc"]} for t in s.audio_tracks],
        "audio_idx": 0, "subs": [], "resume": 0, "yt": vid,
        "title": {"id": None, "kind": "yt", "name": name, "channel": seen and seen["channel"]},
        "episode": None, "next": None, "files": [],
    })


@authed
async def play(request):
    user = request.state.user
    d = await jbody(request)
    if d.get("yt"):
        return await yt_play(request, user, d)
    title_id, episode_id = d.get("title_id"), d.get("episode_id") or None
    if not title_id or not access.can_see(user, title_id):
        raise Err(404, "Không tìm thấy phim")
    t = db.q1("SELECT id, kind, title_vi, title_en FROM titles WHERE id=?", (title_id,))
    if t["kind"] == "tv" and not episode_id:
        raise Err(400, "Chọn tập cần xem")
    caps = d.get("caps") if isinstance(d.get("caps"), dict) else {}
    dcaps = {"hevc": bool(caps.get("hevc")), "hevc10": bool(caps.get("hevc10")), "maxh": caps.get("maxh") or 2160}
    log.info("play user=%s title=%s caps=%s", user["id"], title_id, json.dumps(caps, separators=(",", ":")))
    try:
        f = web_stream._pick_file(user, title_id, episode_id, d.get("file_id"), dcaps)
    except Exception as e:
        raise Err(404, getattr(e, "message", None) or "Không tìm thấy file phim (có thể ổ NAS đang tắt)")
    path = os.path.join(config.settings.roots[f["root_key"]], f["rel_path"])
    if not await run_in_threadpool(os.path.exists, path):
        raise Err(503, "Không đọc được file trên NAS (ổ có thể đang tắt)")
    try:
        f = await run_in_threadpool(_probe_if_needed, f)
    except Exception as e:
        raise Err(500, f"Không đọc được file phim: {str(e)[:150]}")
    if not f.get("duration"):
        raise Err(500, "File phim không có thời lượng")
    audio = json.loads(f.get("audio") or "[]")
    audio_idx = d.get("audio")
    if audio_idx is None or not any(a["i"] == audio_idx for a in audio):
        # tập sau: giữ ngôn ngữ âm thanh người xem đã chọn (chỉ số track mỗi file mỗi khác)
        lang = d.get("audio_lang")
        audio_idx = next((a["i"] for a in audio if lang and a.get("lang") == lang), None)
        if audio_idx is None:
            audio_idx = web_stream._default_audio(audio)
    ip = ip_of(request)
    remote = not security.is_lan(ip)
    plan = decide(f, dcaps, remote, user, d.get("quality") or "auto")
    if plan["vcopy"] and (f.get("color_transfer") or "") in ("smpte2084", "arib-std-b67") and not caps.get("hdr"):
        plan = decide(f, {**dcaps, "hevc": False, "hevc10": False}, remote, user, "auto")  # TV không HDR -> tone-map
    if not plan["vcopy"] and sum(1 for s in SESSIONS.values() if s.mode == "transcode") >= MAX_TRANSCODES:
        raise Err(503, "Máy chủ đang chuyển mã quá nhiều phim, thử lại sau")
    device = user["session_hash"]
    for s in [s for s in SESSIONS.values() if s.device == device]:  # mỗi TV 1 luồng
        _close(s)
    # giới hạn số thiết bị xem cùng lúc: tính chung luồng TV (ở đây) + luồng web (hgvm-movie, đọc từ DB)
    limit = _max_streams(user)
    fam = set(access.family_ids(user.get("account_id") or user["id"]))  # mọi hồ sơ trong tài khoản tính chung
    mine = [x for x in SESSIONS.values() if x.user_id in fam]
    web = web_stream.active_plays(user["id"], "web")
    while mine and len(mine) + len(web) >= limit:
        oldest = min(mine, key=lambda x: x.last_access)
        if time.time() - oldest.last_access <= 20:
            break
        _close(oldest)
        mine.remove(oldest)
    if len(mine) + len(web) >= limit:
        streams = web_stream.active_plays(user["id"])
        raise Err(429, web_stream.limit_message(limit, streams), {"code": "stream_limit", "limit": limit, "streams": streams})
    t0 = time.time()
    try:
        s = await run_in_threadpool(hls.Session, user, device, f, title_id, episode_id, plan, audio_idx,
                                    {**caps, "stereo_only": bool(d.get("stereo_only"))})
    except Exception as e:
        log.exception("tạo phiên")
        raise Err(500, f"Không mở được phim: {str(e)[:150]}")
    log.info("play ready %.2fs title=%s mode=%s kf=%s", time.time() - t0, title_id,
             "remux" if plan["vcopy"] else "transcode", getattr(s, "kf_source", "-"))
    SESSIONS[s.sid] = s
    cur = db.x("INSERT INTO plays(user_id,title_id,episode_id,file_id,started_at,ip,remote,mode) VALUES(?,?,?,?,?,?,?,?)",
               (user["id"], title_id, episode_id, f["id"], db.now(), ip, int(remote), "tv-" + ("remux" if plan["vcopy"] else "transcode")))
    s.play_id = cur.lastrowid
    ua = (db.q1("SELECT user_agent FROM sessions WHERE token_hash=?", (device,)) or {"user_agent": None})["user_agent"]
    cl = "phone" if (ua or "").startswith("HGVM App") else "tv"  # app điện thoại gốc dùng chung API TV
    db.x("UPDATE plays SET client=?, device=?, height=?, watch_sec=0 WHERE id=?",
         (cl, web_stream.device_name(ua or "HGVM TV"), plan.get("height"), s.play_id))
    db.audit("play", user["id"], {"title": t["title_vi"], "episode": episode_id, "device": "tv",
                                  "mode": "remux" if plan["vcopy"] else "transcode"}, ip)
    subs = subs_mod.all_subs(f)
    for i in range(len(subs)):  # chuẩn bị phụ đề trước (phụ đề nhúng cần trích ra)
        asyncio.get_running_loop().run_in_executor(None, subs_mod.get_vtt, f, subs, i)
    prog = db.q1("SELECT position, finished FROM progress WHERE user_id=? AND title_id=? AND episode_id=?",
                 (user["id"], title_id, episode_id or ""))
    resume = prog["position"] if prog and not prog["finished"] else 0
    st = d.get("start") if isinstance(d.get("start"), (int, float)) and d.get("start") >= 0 else resume
    # bắt đầu cắt ngay ở đoạn sẽ phát (xem dở -> giữa phim): init + đoạn đầu sẵn sàng sớm, không phải cắt từ đầu rồi tua
    with s.lock:
        s.start_k = s.seg_at(st)
        if not s.ep:
            s.restart(s.start_k)
    cur_ep, nxt = web_stream._neighbors(title_id, episode_id)
    sub_list = web_stream._sub_list(subs)
    for x in sub_list:
        x["url"] = f"/tv/s/{s.sid}/sub/{x['idx']}.vtt"
    return JSONResponse({
        "sid": s.sid, "playlist": f"/tv/s/{s.sid}/media.m3u8", "duration": s.duration, "mode": s.mode,
        "reason": plan["reason"], "audio_desc": s.audio_desc,
        # "audio": các bản âm thanh trong luồng, ĐÚNG THỨ TỰ track của luồng (app chọn theo vị trí)
        "audio": [{"idx": t["i"], "label": web_stream._audio_label(next(a for a in audio if a["i"] == t["i"])),
                   "lang": t["lang"], "desc": t["desc"]} for t in s.audio_tracks],
        "audio_idx": audio_idx,
        "subs": sub_list, "resume": resume,
        "title": {"id": t["id"], "kind": t["kind"], "name": t["title_vi"] or t["title_en"]},
        "episode": cur_ep, "next": nxt,
        "files": [{"id": r["id"], "label": " ".join(x for x in (r["quality"], r["source"], (r["vcodec"] or "").upper()) if x) or "Bản phim",
                   "current": r["id"] == f["id"]}
                  for r in db.q("SELECT id, quality, source, vcodec FROM files WHERE title_id=? AND (episode_id IS ? OR episode_id=?) AND status='active'",
                                (title_id, episode_id, episode_id))],
    })


KICKED = {}  # sid -> lý do bị dừng từ thiết bị khác / quản trị


def sess_of(request):
    s = SESSIONS.get(request.path_params["sid"])
    if not s or s.user_id != request.state.user["id"]:
        if request.path_params["sid"] in KICKED:
            raise Err(410, KICKED[request.path_params["sid"]])
        raise Err(404, "Phiên xem đã hết, mở lại phim")
    s.last_access = time.time()
    return s


@authed
async def media(request):
    s = sess_of(request)
    return Response(s.playlist(), media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})


@authed
async def key(request):
    s = sess_of(request)
    return Response(s.key, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


async def _wait(s, k, timeout=25.0):
    t0 = time.time()
    with s.lock:
        s.last_req = k
        if not s.ep or not s.ep.covers(k):
            s.restart(k)
        ep = s.ep
        ep.pause(False)
    while True:
        with s.lock:
            ep.parse()
            if ep is not s.ep:
                return None, "epoch"
            if ep.seg_ready(k) or ep.ended:
                return ep, None
        if time.time() - t0 > timeout:
            return None, "timeout"
        await asyncio.sleep(0.1)


@authed
async def init_seg(request):
    s = sess_of(request)
    t0 = time.time()
    while s.init is None:
        if not s.ep:
            with s.lock:
                s.restart(s.start_k)
        s.tick()
        if s.ep and s.ep.ended and s.init is None:
            return jerr(500, "ffmpeg lỗi: " + s.ep.tail()[-150:])
        if time.time() - t0 > 25:
            return Response(status_code=503, headers={"Retry-After": "1"})
        await asyncio.sleep(0.1)
    return Response(s.init, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@authed
async def segment(request):
    s = sess_of(request)
    k = int(request.path_params["k"])
    if k < 0 or k >= len(s.bounds):
        return Response(status_code=404)
    ep = None
    for _ in range(3):
        ep, err = await _wait(s, k)
        if err == "epoch":
            if s.last_req != k:  # đã có request mới hơn (người xem tua đi chỗ khác): không giành lại ffmpeg
                return Response(status_code=503, headers={"Retry-After": "1"})
            continue
        break
    if not ep:
        return Response(status_code=503, headers={"Retry-After": "1"})
    data = await run_in_threadpool(ep.seg_bytes, k)
    if data is None:
        if ep.ended and ep.proc.returncode not in (0, None):
            log.warning("[%s] seg %d rỗng, ffmpeg: %s", s.sid, k, ep.tail())
        return Response(status_code=503, headers={"Retry-After": "1"})
    s.bytes += len(data)
    return Response(s.encrypt(data, k), media_type="video/mp4", headers={"Cache-Control": "no-store"})


@authed
async def subtitle(request):
    s = sess_of(request)
    f = dict(db.q1("SELECT * FROM files WHERE id=?", (s.file["id"],)))
    status, val = await run_in_threadpool(subs_mod.get_vtt, f, subs_mod.all_subs(f), int(request.path_params["idx"]))
    if status == "pending":
        return Response(status_code=503, headers={"Retry-After": "2"})
    if status == "error":
        return jerr(404, val)
    with open(val, encoding="utf-8", errors="replace") as fh:
        return PlainTextResponse(fh.read(), media_type="text/vtt", headers={"Cache-Control": "no-store"})


@authed
async def trick(request):
    """Ảnh xem trước khi tua (dùng chung bộ tạo với web): meta JSON hoặc …/trick.jpg. 202 = đang tạo."""
    from app.stream import trickplay
    s = sess_of(request)
    st, val = await run_in_threadpool(trickplay.status, s.file)
    if st == "pending":
        return JSONResponse({"pending": True}, status_code=202, headers={"Retry-After": "10"})
    if st == "error":
        return JSONResponse({"none": True, "error": val})
    if request.url.path.endswith(".jpg"):
        return FileResponse(trickplay.sprite_path(s.file), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})
    return JSONResponse(val)


def _tv_device(request):
    u = getattr(request.state, "user", None)
    r = db.q1("SELECT user_agent FROM sessions WHERE token_hash=?", (u["session_hash"],)) if u else None
    return web_stream.device_name((r["user_agent"] if r else None) or "HGVM TV")


async def play_logged(request):
    """/tv/play + ghi lỗi mở phim vào nhật ký lỗi của quản trị."""
    try:
        resp = await play(request)
        status, msg = resp.status_code, (json.loads(resp.body).get("error") if resp.status_code >= 400 else None)
    except Exception as e:  # noqa
        log.exception("mở phim")
        resp, status, msg = jerr(500, "Lỗi máy chủ khi mở phim, quản trị đã được báo"), 500, f"{type(e).__name__}: {str(e)[:300]}"
    if status >= 400 and status not in (400, 401, 403, 404):
        try:
            u = getattr(request.state, "user", None)
            d = json.loads(await request.body() or b"{}")
            if status == 429:
                msg = f"Vượt giới hạn {_max_streams(u) if u else '?'} thiết bị xem cùng lúc (mở trên TV)"
            errors.record(u["id"] if u else None, "tv", "limit" if status == 429 else "play", msg,
                          {"status": status, "caps": d.get("caps")}, d.get("title_id"), d.get("episode_id"), _tv_device(request), ip_of(request))
        except Exception:  # noqa
            log.exception("ghi lỗi")
    return resp


@authed
async def my_streams(request):
    u = request.state.user
    return JSONResponse({"streams": web_stream.active_plays(u["id"]), "limit": _max_streams(u)})


@authed
async def stream_stop(request):
    """Vượt số thiết bị xem cùng lúc: người xem chọn trên TV thiết bị cần thoát."""
    u = request.state.user
    pid = int(request.path_params["id"])
    if not db.q1("SELECT 1 FROM plays WHERE id=? AND user_id=? AND ended_at IS NULL", (pid, u["id"])):
        raise Err(404, "Thiết bị này đã dừng xem")
    own = next((s for s in SESSIONS.values() if getattr(s, "play_id", None) == pid), None)
    if own:  # luồng TV khác do chính dịch vụ này phục vụ
        KICKED[own.sid] = web_stream.KICK_MSG
        _close(own)
    else:  # luồng web: hgvm-movie đọc cờ này và đóng trong ~2 giây
        db.x("UPDATE plays SET stop_req=? WHERE id=? AND ended_at IS NULL", (web_stream.KICK_MSG, pid))
    db.audit("stream_stop_self", u["id"], {"play": pid, "from": "tv"}, ip_of(request))
    return JSONResponse({"ok": True})


@authed
async def report(request):
    """App TV gửi lỗi (tự động hoặc người xem bấm Báo lỗi)."""
    d = await jbody(request)
    kind = d.get("kind") if d.get("kind") in ("play", "js", "api", "report") else "play"
    msg = str(d.get("message") or d.get("note") or "")[:500]
    if not msg:
        raise Err(400, "Hãy mô tả lỗi")
    tid = d.get("title_id") if isinstance(d.get("title_id"), str) and len(d["title_id"]) < 40 else None
    eid = d.get("episode_id") if isinstance(d.get("episode_id"), str) and len(d["episode_id"]) < 40 else None
    detail = d.get("detail") if isinstance(d.get("detail"), (dict, list, str)) else None
    rid = errors.record(request.state.user["id"], "tv", kind, msg, detail, tid, eid, _tv_device(request), ip_of(request),
                        None, d.get("note"))
    return JSONResponse({"ok": True, "id": rid})


@authed
async def progress(request):
    s = sess_of(request)
    d = await jbody(request)
    try:
        s.client_pos = max(0.0, float(d.get("pos") or 0))
    except (TypeError, ValueError):
        pass
    s.paused = bool(d.get("paused"))
    web_stream.track_watch(s, s.paused)
    web_stream.save_progress(s.user_id, s.title_id, s.episode_id, s.client_pos, s.duration)
    return JSONResponse({"ok": True})


@authed
async def stop(request):
    s = SESSIONS.get(request.path_params["sid"])
    if s and s.user_id == request.state.user["id"]:
        d = await jbody(request)
        pos = d.get("pos")
        _close(s, float(pos) if isinstance(pos, (int, float)) else None)
    return JSONResponse({"ok": True})


# ---------- bản app mới (tự cập nhật) ----------
def _app_info(meta="app.json", apk_name="hgvm-tv.apk"):
    p = os.path.join(APP_DIR, meta)
    apk = os.path.join(APP_DIR, apk_name)
    if not (os.path.exists(p) and os.path.exists(apk)):
        return None
    with open(p) as fh:
        info = json.load(fh)
    st = os.stat(apk)
    if info.get("_mtime") != st.st_mtime or not info.get("sha256"):
        h = hashlib.sha256()
        with open(apk, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        info.update({"sha256": h.hexdigest(), "size": st.st_size, "_mtime": st.st_mtime})
        try:
            with open(p, "w") as fh:
                json.dump(info, fh)
        except OSError:
            pass
    return info


async def app_info(request):
    info = await run_in_threadpool(_app_info)
    if not info:
        return jerr(404, "Chưa có bản app")
    return JSONResponse({k: v for k, v in info.items() if not k.startswith("_")} | {"apk_url": "/tv/apk"})


async def phone_app_info(request):
    """Bản app điện thoại mới nhất (app tự kiểm tra để cập nhật)."""
    info = await run_in_threadpool(_app_info, "phone.json", "hgvm-phone.apk")
    if not info:
        return jerr(404, "Chưa có bản app")
    return JSONResponse({k: v for k, v in info.items() if not k.startswith("_")} | {"apk_url": "/phone.apk"})


async def pc_app_info(request):
    """Bản app Windows mới nhất (app tự kiểm tra để cập nhật)."""
    info = await run_in_threadpool(_app_info, "pc.json", "hgvm-pc.exe")
    if not info:
        return jerr(404, "Chưa có bản app")
    return JSONResponse({k: v for k, v in info.items() if not k.startswith("_")} | {"exe_url": "/pc.exe"})


async def pc_exe(request):
    """App Windows – tải trong mạng nhà: http://<server>:8092/pc.exe"""
    p = os.path.join(APP_DIR, "hgvm-pc.exe")
    if not os.path.exists(p):
        return PlainTextResponse("Chưa có bản app Windows", status_code=404)
    return FileResponse(p, media_type="application/vnd.microsoft.portable-executable", filename="HGVM-Phim.exe")


async def apk(request):
    p = os.path.join(APP_DIR, "hgvm-tv.apk")
    if not os.path.exists(p):
        return PlainTextResponse("Chưa có bản app", status_code=404)
    return FileResponse(p, media_type="application/vnd.android.package-archive", filename="hgvm-tv.apk")


async def phone_apk(request):
    """App điện thoại (đường hầm + web phim) – tải trong mạng nhà: http://<server>:8092/phone.apk"""
    p = os.path.join(APP_DIR, "hgvm-phone.apk")
    if not os.path.exists(p):
        return PlainTextResponse("Chưa có bản app điện thoại", status_code=404)
    return FileResponse(p, media_type="application/vnd.android.package-archive", filename="hgvm-phone.apk")


async def health(request):
    return PlainTextResponse("ok")


async def stats(request):
    if not security.is_admin_net(ip_of(request)):
        return jerr(403, "Chỉ xem trong mạng nhà")
    return JSONResponse({"sessions": [{"sid": s.sid, "user": s.user_id, "file": os.path.basename(s.path), "mode": s.mode,
                                       "audio": s.audio_desc, "epochs": s.epochs, "pos": round(s.client_pos),
                                       "encoder": s.encoder, "idle_s": round(time.time() - s.last_access),
                                       "mb": round(s.bytes / 2**20, 1)} for s in SESSIONS.values()],
                         "pairs_pending": len(PAIRS)})


def _check_stop_requests():
    """Thiết bị khác (web) hoặc quản trị yêu cầu dừng luồng TV -> đóng."""
    ids = {s.play_id: s for s in SESSIONS.values() if getattr(s, "play_id", None)}
    if not ids:
        return
    for r in db.q(f"SELECT id, stop_req FROM plays WHERE stop_req IS NOT NULL AND id IN ({','.join('?' * len(ids))})", list(ids)):
        s = ids[r["id"]]
        if len(KICKED) > 200:
            KICKED.clear()
        KICKED[s.sid] = r["stop_req"]
        log.info("[%s] dừng theo yêu cầu: %s", s.sid, r["stop_req"])
        _close(s)


async def janitor():
    n = 0
    while True:
        await asyncio.sleep(1)
        n += 1
        if n % 2 == 0:
            try:
                await run_in_threadpool(_check_stop_requests)
            except Exception:
                log.exception("kiểm tra yêu cầu dừng")
        for s in list(SESSIONS.values()):
            try:
                if time.time() - s.last_access > hls.IDLE_CLOSE:
                    log.info("[%s] đóng do bỏ không", s.sid)
                    _close(s)
                else:
                    await run_in_threadpool(s.tick)
            except Exception:
                log.exception("janitor")


def _wrap(fn):
    async def w(request):
        try:
            return await fn(request)
        except Err as e:
            return jerr(e.status, e.msg)
    return w


@contextlib.asynccontextmanager
async def lifespan(app):
    import shutil
    shutil.rmtree(os.path.join(config.settings.cache_dir, "tv", "s"), ignore_errors=True)  # phiên cũ của lần chạy trước
    db.x("""UPDATE plays SET ended_at=? WHERE ended_at IS NULL
            AND COALESCE(client, CASE WHEN mode LIKE 'tv-%' THEN 'tv' ELSE 'web' END) IN ('tv','phone')""", (db.now(),))
    _tun_table()
    task = asyncio.get_running_loop().create_task(janitor())
    tg = asyncio.get_running_loop().create_task(tg_poller())
    pr = asyncio.get_running_loop().create_task(tun_pruner())
    log.info("HGVM TV: web=%s, public=%s", MAIN, PUBLIC_URL)
    yield
    task.cancel()
    tg.cancel()
    pr.cancel()
    for s in list(SESSIONS.values()):
        _close(s)


app = Starlette(lifespan=lifespan, routes=[
    Route("/", root), Route("/healthz", health),
    Route("/tv", pair_page),
    Route("/tv/pair/start", pair_start, methods=["POST"]),
    Route("/tv/pair/poll", pair_poll, methods=["POST"]),
    Route("/tv/pair/lookup", pair_lookup),
    Route("/tv/pair/approve", pair_approve, methods=["POST"]),
    Route("/tv/tunnel/enroll", tunnel_enroll, methods=["POST"]),
    Route("/tv/logout", logout, methods=["POST"]),
    Route("/tv/remote/poll", remote_poll, methods=["POST"]), Route("/tv/remote/state", remote_state, methods=["POST"]),
    Route("/tv/remote/devices", remote_devices), Route("/tv/remote/send", remote_send, methods=["POST"]),
    Route("/tv/app", app_info), Route("/tv/apk", apk), Route("/apk", apk), Route("/phone.apk", phone_apk), Route("/phone/app", phone_app_info),
    Route("/pc.exe", pc_exe), Route("/pc/app", pc_app_info),
    Route("/tv/stats", stats),
    Route("/tv/play", _wrap(play_logged), methods=["POST"]),
    Route("/tv/report", _wrap(report), methods=["POST"]),
    Route("/tv/streams", _wrap(my_streams)),
    Route("/tv/streams/{id:int}/stop", _wrap(stream_stop), methods=["POST"]),
    Route("/tv/s/{sid}/media.m3u8", _wrap(media)),
    Route("/tv/s/{sid}/key", _wrap(key)),
    Route("/tv/s/{sid}/init.mp4", _wrap(init_seg)),
    Route("/tv/s/{sid}/seg/{k:int}.m4s", _wrap(segment)),
    Route("/tv/s/{sid}/sub/{idx:int}.vtt", _wrap(subtitle)),
    Route("/tv/s/{sid}/trick", _wrap(trick)), Route("/tv/s/{sid}/trick.jpg", _wrap(trick)),
    Route("/tv/s/{sid}/progress", _wrap(progress), methods=["POST"]),
    Route("/tv/s/{sid}/stop", _wrap(stop), methods=["POST"]),
    Route("/api/{path:path}", proxy, methods=["GET", "POST", "DELETE"]),
    Route("/img/{path:path}", proxy),
])
