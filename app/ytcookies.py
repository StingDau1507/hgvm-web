"""Cookie YouTube dùng chung giữa web (container) và runner (host) – chỉ thư viện chuẩn, runner nạp thẳng file này.

YouTube xoay vòng cookie đăng nhập: yt-dlp nhận cookie mới trong lúc chạy và ghi vào file --cookies. Ta đưa yt-dlp
một bản sao (checkout), chạy xong ghi các cookie mới trở lại file chính (merge_back) dưới khoá flock, để file chính
luôn là bản mới nhất. Không bao giờ in/ghi log nội dung cookie.

Trạng thái kiểm tra (data/yt-cookies.json): {checked_at, ok, error, source, refreshed_at, gen}.
"""
import fcntl
import json
import os
import secrets
import shutil
import time

DOMAINS = ("youtube.com", "google.com")
LOGIN_NAMES = ("SAPISID", "__Secure-3PAPISID", "__Secure-1PAPISID", "LOGIN_INFO")
GEN_PREFIX = "# hgvm-gen: "

# chuỗi yt-dlp báo khi cookie hỏng / bị chặn (so khớp không phân biệt hoa thường)
BAD_SIGNS = [
    ("cookies are no longer valid", "Cookie đã bị YouTube vô hiệu (đã xoay vòng hoặc đăng xuất)"),
    ("login details are needed", "Cookie không còn đăng nhập"),
    ("not a bot", "YouTube đòi xác nhận không phải bot"),
]


def status_path(cookie_path):
    return os.path.splitext(cookie_path)[0] + ".json"


class _Lock:
    def __init__(self, cookie_path, exclusive):
        self.p, self.ex = cookie_path + ".lock", exclusive

    def __enter__(self):
        self.f = open(self.p, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX if self.ex else fcntl.LOCK_SH)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def parse(text):
    """-> (gen, {(domain, path, name): line}) chỉ cookie youtube/google đúng định dạng Netscape."""
    gen, out = None, {}
    for ln in text.replace("\r\n", "\n").split("\n"):
        if ln.startswith(GEN_PREFIX):
            gen = ln[len(GEN_PREFIX):].strip()
            continue
        raw = ln[len("#HttpOnly_"):] if ln.startswith("#HttpOnly_") else ln
        if not raw.strip() or raw.startswith("#"):
            continue
        c = raw.split("\t")
        if len(c) >= 7 and any(c[0].endswith(d) for d in DOMAINS):
            out[(c[0].lstrip("."), c[2], c[5])] = ln
    return gen, out


def has_login(cookies):
    now = time.time()
    for ln in cookies.values():
        c = (ln[len("#HttpOnly_"):] if ln.startswith("#HttpOnly_") else ln).split("\t")
        if c[5] in LOGIN_NAMES and (not c[4].isdigit() or int(c[4]) == 0 or int(c[4]) > now):
            return True
    return False


def _write(cookie_path, gen, cookies):
    tmp = cookie_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# Netscape HTTP Cookie File\n" + GEN_PREFIX + gen + "\n" + "\n".join(cookies.values()) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, cookie_path)


def save_upload(cookie_path, text):
    """Quản trị tải file mới lên -> thế hệ (gen) mới; trả số cookie hợp lệ (0 = không lưu)."""
    _, cookies = parse(text)
    if not cookies:
        return 0
    gen = secrets.token_hex(6)
    with _Lock(cookie_path, True):
        _write(cookie_path, gen, cookies)
    set_status(cookie_path, gen=gen, ok=None, error=None, checked_at=None, refreshed_at=None, notified_bad=False)
    return len(cookies)


def read_gen(cookie_path):
    try:
        with open(cookie_path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                if ln.startswith(GEN_PREFIX):
                    return ln[len(GEN_PREFIX):].strip()
    except OSError:
        pass
    return None


def checkout(cookie_path, dest):
    """Chép file chính ra `dest` cho yt-dlp dùng. Trả gen (chuỗi) hoặc None nếu không có cookie."""
    if not cookie_path or not os.path.isfile(cookie_path) or os.path.getsize(cookie_path) == 0:
        return None
    with _Lock(cookie_path, False):
        shutil.copyfile(cookie_path, dest)
    os.chmod(dest, 0o600)
    return read_gen(cookie_path) or ""


def merge_back(cookie_path, used, gen):
    """Ghi cookie yt-dlp vừa nhận (file `used`) vào file chính – chỉ khi file chính vẫn cùng thế hệ (chưa bị
    quản trị thay/xoá) và bản mới còn cookie đăng nhập. Trả True nếu đã ghi."""
    if gen is None or not os.path.isfile(used):
        return False
    try:
        with open(used, encoding="utf-8", errors="replace") as f:
            _, new = parse(f.read())
    except OSError:
        return False
    if not new or not has_login(new):
        return False
    with _Lock(cookie_path, True):
        if not os.path.isfile(cookie_path):
            return False
        with open(cookie_path, encoding="utf-8", errors="replace") as f:
            cur_gen, cur = parse(f.read())
        if (cur_gen or "") != gen:
            return False
        merged = dict(cur)
        merged.update(new)
        if merged == cur:
            return False
        _write(cookie_path, gen or secrets.token_hex(6), merged)
    set_status(cookie_path, refreshed_at=int(time.time()))
    return True


def classify(text):
    t = (text or "").lower()
    for sign, msg in BAD_SIGNS:
        if sign in t:
            return msg
    return None


def get_status(cookie_path):
    try:
        with open(status_path(cookie_path), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def set_status(cookie_path, **kw):
    p = status_path(cookie_path)
    with _Lock(cookie_path, True):
        st = get_status(cookie_path)
        st.update(kw)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
        os.replace(tmp, p)
    return st


def report_run(cookie_path, gen, output, ok, source):
    """Sau một lần chạy yt-dlp có cookie: ghi lỗi cookie nếu thấy dấu hiệu, hoặc đánh dấu tốt khi chạy thành công."""
    if gen is None:
        return
    bad = classify(output)
    if bad:
        set_status(cookie_path, ok=False, error=bad, checked_at=int(time.time()), source=source)
    elif ok:
        set_status(cookie_path, ok=True, error=None, checked_at=int(time.time()), source=source)
