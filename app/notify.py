"""Thông báo cho quản trị qua Telegram (bot riêng).

Cấu hình: trang Quản trị → Cài đặt (lưu trong DB) hoặc TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID trong .env.
Gửi ở luồng nền, không bao giờ làm chậm hay hỏng request đang xử lý. Cùng một khoá sự kiện chỉ gửi lại sau
`cooldown` giây (tránh spam khi lỗi lặp lại).
"""
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, db

log = logging.getLogger("hgvm.notify")

# loại sự kiện -> (tên hiển thị, bật mặc định)
EVENTS = {
    "new_titles": ("Phim mới / tập mới đã lên web", True),
    "nas": ("Ổ Xpen mất kết nối / có lại", True),
    "login": ("Đăng nhập lạ (thiết bị/IP mới, từ Internet, sai mật khẩu nhiều lần)", True),
    "abuse": ("Nghi tải lậu (trình tải/bắt link bị chặn)", True),
    "requests": ("Yêu cầu phim mới / phim yêu cầu đã có", False),
    "backup": ("Sao lưu database lỗi", True),
}

_q = queue.Queue(maxsize=200)
_last = {}
_thread = None


def creds():
    if config.settings.standby:  # dự phòng: không gửi/đọc Telegram (tránh tranh getUpdates với máy chính)
        return None, None
    tok = db.get_setting("telegram_token") or config.settings.telegram_token
    chat = db.get_setting("telegram_chat") or config.settings.telegram_chat
    return tok, chat


def enabled(event):
    if event not in EVENTS:
        return True
    ev = db.get_setting("telegram_events") or {}
    return bool(ev.get(event, EVENTS[event][1]))


def _api(tok, method, params, timeout=15):
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}"}


def send_now(text, tok=None, chat=None):
    """Gửi ngay (đồng bộ) – dùng cho nút 'Gửi thử'. Trả về (ok, lỗi)."""
    t, c = creds()
    tok, chat = tok or t, chat or c
    if not tok or not chat:
        return False, "Chưa nhập token bot hoặc chat ID"
    try:
        r = _api(tok, "sendMessage", {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"})
    except Exception as e:
        return False, str(e)[:200]
    return bool(r.get("ok")), r.get("description")


def find_chats(tok=None):
    """Đọc getUpdates: các cuộc trò chuyện vừa nhắn cho bot (để lấy chat ID)."""
    tok = tok or creds()[0]
    if not tok:
        return False, "Chưa nhập token bot", []
    try:
        r = _api(tok, "getUpdates", {"limit": 50, "timeout": 0})
    except Exception as e:
        return False, str(e)[:200], []
    if not r.get("ok"):
        return False, r.get("description") or "Token không đúng", []
    seen = {}
    for u in r.get("result", []):
        m = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        ch = m.get("chat") or {}
        if ch.get("id") is not None:
            name = ch.get("title") or " ".join(x for x in (ch.get("first_name"), ch.get("last_name")) if x) or ch.get("username")
            seen[str(ch["id"])] = {"id": str(ch["id"]), "name": name or "?", "type": ch.get("type")}
    return True, None, list(seen.values())


def send(event, text, key=None, cooldown=0):
    """Xếp hàng một thông báo (không chặn). key + cooldown: chống gửi lặp."""
    try:
        if not enabled(event):
            return
        tok, chat = creds()
        if not tok or not chat:
            return
        if key and cooldown:
            now = time.time()
            if now - _last.get(key, 0) < cooldown:
                return
            _last[key] = now
        _start()
        _q.put_nowait(f"{config.settings.site_name}: {text}")
    except queue.Full:
        pass
    except Exception:  # noqa – thông báo không được làm hỏng việc chính
        log.exception("notify")


def _start():
    global _thread
    if _thread and _thread.is_alive():
        return
    _thread = threading.Thread(target=_worker, daemon=True, name="telegram")
    _thread.start()


def _worker():
    while True:
        text = _q.get()
        for attempt in range(3):
            ok, err = send_now(text)
            if ok:
                break
            log.warning("telegram lỗi (lần %d): %s", attempt + 1, err)
            time.sleep(5 * (attempt + 1))
        time.sleep(1.1)  # Telegram: ~1 tin/giây mỗi chat


# ---------- theo dõi ổ NAS (gọi mỗi phút từ scheduler) ----------
_nas = {}


def check_nas():
    import os
    for key, path in config.settings.roots.items():
        try:
            ok = bool(os.listdir(path))
        except OSError:
            ok = False
        prev = _nas.get(key)
        _nas[key] = ok
        if prev is None:
            if not ok:
                send("nas", f"⚠️ Ổ {key} không đọc được hoặc trống (lúc khởi động). Phim trên ổ này tạm không xem được.",
                     key=f"nas:{key}", cooldown=3600)
            continue
        if prev and not ok:
            send("nas", f"⚠️ Ổ {key} vừa mất kết nối (thư mục trống/không đọc được). Phim trên ổ này tạm không xem được.")
        elif ok and not prev:
            send("nas", f"✅ Ổ {key} đã đọc lại được.")


# ---------- tin nhắn có nút bấm (duyệt dọn phim) ----------
_cb = {"handlers": {}, "wanted": {}, "thread": None, "offset": None, "until": 0}
_wake = threading.Event()
LISTEN_AFTER_SEND = 600   # sau khi gửi tin có nút: nghe liền 10 phút (không chờ chu kỳ kiểm tra)


def wake():
    """Có tin nút bấm mới -> vòng đọc getUpdates chạy ngay, bấm nút là ăn liền."""
    _cb["until"] = time.time() + LISTEN_AFTER_SEND
    _wake.set()


def send_buttons(text, buttons):
    """Gửi ngay tin có nút inline. buttons: [[(nhãn, callback_data)]]. Trả message_id hoặc None."""
    tok, chat = creds()
    if not tok or not chat:
        return None
    kb = {"inline_keyboard": [[{"text": t, "callback_data": d[:64]} for t, d in row] for row in buttons]}
    try:
        r = _api(tok, "sendMessage", {"chat_id": chat, "text": f"{config.settings.site_name}: {text}"[:4000],
                                      "disable_web_page_preview": "true", "reply_markup": json.dumps(kb)})
    except Exception as e:  # noqa
        log.warning("telegram nút: %s", e)
        return None
    wake()
    return (r.get("result") or {}).get("message_id") if r.get("ok") else None


def edit_message(mid, text, buttons=None):
    """Sửa tin; buttons ([[(nhãn, callback)]]) thay hàng nút – không truyền thì bỏ nút."""
    tok, chat = creds()
    if not tok or not chat or not mid:
        return
    p = {"chat_id": chat, "message_id": mid, "text": text[:4000], "disable_web_page_preview": "true"}
    if buttons:
        p["reply_markup"] = json.dumps({"inline_keyboard": [[{"text": t, "callback_data": d[:64]} for t, d in row] for row in buttons]})
    try:
        _api(tok, "editMessageText", p)
        if buttons:
            wake()
    except Exception:  # noqa
        pass


def on_callback(prefix, handler, wanted):
    """handler(arg, who) -> chữ trả lời; wanted() -> có việc đang chờ bấm nút không (chỉ khi đó mới đọc getUpdates)."""
    _cb["handlers"][prefix] = handler
    _cb["wanted"][prefix] = wanted   # mỗi loại nút (dọn phim, YouTube…) có điều kiện riêng
    if not (_cb["thread"] and _cb["thread"].is_alive()):
        _cb["thread"] = threading.Thread(target=_poll, daemon=True, name="telegram-cb")
        _cb["thread"].start()


def _any_wanted():
    for w in list(_cb["wanted"].values()):
        try:
            if w():
                return True
        except Exception:  # noqa
            pass
    return False


def _poll():
    while True:
        try:
            tok, chat = creds()
            if not tok or not chat or not (time.time() < _cb["until"] or _any_wanted()):
                _wake.wait(30)   # đánh thức ngay khi có tin nút mới
                _wake.clear()
                continue
            p = {"timeout": 50, "allowed_updates": json.dumps(["callback_query"])}
            if _cb["offset"]:
                p["offset"] = _cb["offset"]
            r = _api(tok, "getUpdates", p, timeout=65)
            for u in r.get("result") or []:
                _cb["offset"] = u["update_id"] + 1
                q = u.get("callback_query")
                if not q:
                    continue
                ans = "Không hợp lệ"
                msg = q.get("message") or {}
                if str((msg.get("chat") or {}).get("id")) == str(chat):  # chỉ nhận nút bấm từ đúng nhóm/chat quản trị
                    pre, _, arg = (q.get("data") or "").partition(":")
                    h = _cb["handlers"].get(pre)
                    if h:
                        fr = q.get("from") or {}
                        who = "telegram:" + (fr.get("username") or fr.get("first_name") or str(fr.get("id")))
                        try:
                            ans = h(arg, who) or "Đã nhận"
                        except Exception as e:  # noqa
                            ans = f"Lỗi: {e}"[:180]
                _api(tok, "answerCallbackQuery", {"callback_query_id": q["id"], "text": ans[:190]})
            if not r.get("ok"):
                time.sleep(20)
        except Exception as e:  # noqa
            log.warning("telegram nút bấm: %s", e)
            time.sleep(30)
