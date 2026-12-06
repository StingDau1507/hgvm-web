"""Phụ đề Việt dịch máy (giai đoạn 2): dịch phụ đề tiếng Anh có sẵn của file chưa có tiếng Việt bằng Google Gemini.

- Khoá Gemini nhập trong Quản trị → Cài đặt (bao nhiêu khoá cũng được), lưu ở máy chủ (settings 'subtr'), trang chỉ hiện dạng che.
- Xoay vòng khoá; khoá báo hết lượt (429) thì nghỉ tới lúc Google cấp lượt lại (hết lượt ngày: nửa đêm giờ Thái Bình Dương),
  mọi khoá hết lượt -> việc dịch tạm dừng, có lượt lại thì dịch tiếp đúng chỗ đang dở (tiến độ lưu theo từng đoạn).
- Chỉ dịch file mà giai đoạn 1 (tools/videtect) đã xác nhận không có tiếng Việt (files.vi_probe='none') và có phụ đề tiếng Anh dạng chữ.
- Kết quả: <data>/subs/gen/<file_id>.vi.vtt (KHÔNG ghi NAS), hiện thêm một phụ đề "Tiếng Việt · dịch máy" cho web/app (subs.all_subs).
"""
import datetime
import json
import logging
import os
import re
import secrets
import threading
import time

import requests
from starlette.routing import Route

from . import config, db
from .stream import subs as subs_mod
from .web import ApiError, body, ip_of, ok, route

log = logging.getLogger("hgvm.subtr")

# Thứ tự ưu tiên; quá tải/hết lượt mô hình đầu -> dùng mô hình sau. Chọn 30/11/2026 bằng dịch thử Sherlock Holmes (2009) so với bản
# người dịch: 3-flash-preview xưng hô theo ngữ cảnh tốt nhất; 3.5-flash-lite nhanh, ổn định; 3.1-flash-lite dự phòng.
# Không dùng: 2.5-flash (ngừng cấp cho tài khoản mới), 3.5-flash (lượt miễn phí/ngày rất ít), 3.6/3.7/3.8-flash (quá tải, treo), Pro (khoá miễn phí 0 lượt).
DEFAULT_MODEL = "gemini-3-flash-preview, gemini-3.5-flash-lite, gemini-3.1-flash-lite"
OLD_DEFAULTS = {"gemini-2.5-flash", "gemini-3.5-flash, gemini-3.5-flash-lite"}   # mặc định cũ đã lưu -> dùng mặc định mới
CHUNK = 150           # số câu mỗi lần gọi (lượt miễn phí tính theo số lần gọi/ngày -> gửi nhiều câu một lần)
MIN_GAP = 6.5         # giây tối thiểu giữa 2 lần gọi cùng một khoá (bản miễn phí ~10 lượt/phút)
MAX_WORKERS = 4
RE_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")
RE_VI = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)
EN_LANGS = ("en", "eng")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sub_jobs (
    id INTEGER PRIMARY KEY,
    file_id TEXT NOT NULL UNIQUE, title_id TEXT NOT NULL,
    src_idx INTEGER, state TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | error
    done_cues INTEGER NOT NULL DEFAULT 0, total_cues INTEGER NOT NULL DEFAULT 0,
    model TEXT, error TEXT, prio INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, finished_at INTEGER
)
"""

PROMPT = """Bạn là biên dịch viên phụ đề phim chuyên nghiệp. Dịch {src} sau sang tiếng Việt tự nhiên, ngắn gọn, dễ đọc
khi xem phim, đúng văn nói và cách xưng hô hợp ngữ cảnh (anh/em, cậu/tớ, ông/bà, con/bố mẹ, ta/ngươi…), giữ nhất quán với các câu trước.
Giữ nguyên tên riêng (người, địa danh, tổ chức). Giữ dấu xuống dòng "\\n" trong câu nếu có. Không thêm giải thích, không bỏ câu.
Phim: {film}
{plot}
Trả về DUY NHẤT một mảng JSON, mỗi phần tử {{"i": số thứ tự, "t": "câu tiếng Việt"}}, đủ và đúng các số thứ tự đã cho."""


def ensure_schema():
    db.x(SCHEMA)
    db.x("CREATE INDEX IF NOT EXISTS sub_jobs_state ON sub_jobs(state, prio)")


# ---------- cấu hình + khoá ----------
_lock = threading.RLock()
_key_state = {}    # "id khoá|mô hình" (lượt) hoặc "id khoá" (khoá hỏng: until=-1) -> {"until": ts nghỉ tới, "err": str, "last": ts gọi gần nhất, "ok": số lượt thành công hôm nay, "day": "YYYY-MM-DD"}
status = {"pause_until": None, "message": None, "running": {}}


def cfg():
    c = db.get_setting("subtr") or {}
    model = c.get("model") if c.get("model") and c.get("model") not in OLD_DEFAULTS else DEFAULT_MODEL
    return {"enabled": c.get("enabled", True), "model": model, "models": [m.strip() for m in model.split(",") if m.strip()],
            "keys": c.get("keys") or []}


def _save_cfg(c):
    db.set_setting("subtr", {k: v for k, v in c.items() if k != "models" and not (k == "model" and v == DEFAULT_MODEL)})


def _mask(k):
    return k[:4] + "…" + k[-4:] if len(k) > 10 else "…"


RE_KEY = re.compile(r"[A-Za-z0-9._~+/=\-]{20,256}")   # khoá Gemini: cũ "AIza…" 39 ký tự; Google có thể đổi dạng -> chỉ chặn rác, thử thật khi thêm


def add_keys(text):
    """Nhận nhiều khoá (mỗi dòng / phẩy / khoảng trắng một khoá; bỏ nhãn kiểu "Key:", ngoặc kép).
    Trả (id các khoá mới, số trùng, [mô tả khoá sai dạng – không chứa nội dung khoá])."""
    c = cfg()
    have = {k["key"] for k in c["keys"]}
    new, dup, bad = [], 0, []
    for tok in re.split(r"[\s,;]+", text or ""):
        tok = tok.strip().strip("\"'`<>()[]{}")
        if not tok or tok.endswith(":") or (len(tok) < 20 and tok.isalpha()):
            continue   # nhãn/chữ thường đi kèm khi dán (vd. "API key:")
        if tok in have:
            dup += 1
            continue
        if not RE_KEY.fullmatch(tok):
            odd = sorted({ch for ch in tok if not (ch.isascii() and (ch.isalnum() or ch in "._~+/=-"))})
            bad.append(f"{len(tok)} ký tự" + (f", có ký tự lạ {' '.join(repr(ch) for ch in odd[:5])}" if odd else ""))
            continue
        kid = secrets.token_hex(4)
        c["keys"].append({"id": kid, "key": tok, "added_at": db.now()})
        have.add(tok)
        new.append(kid)
    _save_cfg(c)
    return new, dup, bad


def remove_key(kid):
    c = cfg()
    c["keys"] = [k for k in c["keys"] if k["id"] != kid]
    _save_cfg(c)
    for sid in [x for x in _key_state if x == kid or x.startswith(kid + "|")]:
        _key_state.pop(sid, None)


def _pt_midnight(now=None):
    """Lượt miễn phí theo ngày của Gemini làm mới lúc nửa đêm giờ Thái Bình Dương."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Los_Angeles")
    t = datetime.datetime.fromtimestamp(now or time.time(), tz)
    nxt = (t + datetime.timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return int(nxt.timestamp())


def _ks(kid):
    s = _key_state.setdefault(kid, {"until": 0, "err": None, "last": 0, "ok": 0, "day": None})
    today = time.strftime("%Y-%m-%d")
    if s["day"] != today:
        s.update(day=today, ok=0)
    return s


def _pick_key():
    """(khoá, mô hình) dùng được ngay theo thứ tự ưu tiên mô hình -> ((khoá, mô hình), None);
    không có -> (None, thời điểm sớm nhất có cặp dùng được, hoặc None nếu không có khoá/mô hình nào dùng được)."""
    c = cfg()
    if not c["keys"]:
        return None, None
    now = time.time()
    soon = None
    with _lock:
        for model in c["models"]:
            best = None
            for k in c["keys"]:
                if _ks(k["id"])["until"] == -1:          # khoá sai/bị khoá: bỏ tới khi quản trị xoá/kiểm tra lại
                    continue
                s = _ks(f"{k['id']}|{model}")
                if s["until"] == -1:                     # mô hình không dùng được với khoá này
                    continue
                ready = max(s["until"], s["last"] + MIN_GAP)
                if ready <= now and (best is None or s["last"] < _ks(f"{best['id']}|{model}")["last"]):
                    best = k
                soon = ready if soon is None else min(soon, ready)
            if best:
                _ks(f"{best['id']}|{model}")["last"] = now
                return (best, model), None
    return None, soon


class QuotaError(Exception):
    pass


class KeyError_(Exception):
    pass


def _retry_delay(js):
    for d in ((js.get("error") or {}).get("details") or []):
        rd = d.get("retryDelay")
        if rd:
            m = re.match(r"(\d+(?:\.\d+)?)s", rd)
            if m:
                return float(m.group(1))
    return None


def _per_day(js):
    txt = json.dumps(js)
    return "PerDay" in txt or "per day" in txt.lower()


def gemini(key, model, system, user, timeout=150):
    """Gọi Gemini generateContent -> văn bản trả về. Lỗi lượt -> QuotaError, khoá hỏng -> KeyError_."""
    base = os.environ.get("HGVM_GEMINI_URL", "https://generativelanguage.googleapis.com").rstrip("/")
    gen = {"temperature": 0.3, "responseMimeType": "application/json"}
    if "2.5" in model and "pro" not in model:
        gen["thinkingConfig"] = {"thinkingBudget": 0}
    elif re.match(r"gemini-[3-9]", model) and "flash" in model and "lite" not in model:
        gen["thinkingConfig"] = {"thinkingLevel": "low"}   # dịch phụ đề không cần suy nghĩ lâu (mặc định chậm cả phút)
    for _ in range(2):
        try:
            r = requests.post(f"{base}/v1beta/models/{model}:generateContent", headers={"x-goog-api-key": key["key"]}, timeout=timeout,
                              json={"systemInstruction": {"parts": [{"text": system}]},
                                    "contents": [{"role": "user", "parts": [{"text": user}]}], "generationConfig": gen})
        except requests.RequestException as e:   # chờ quá lâu/mất kết nối = mô hình quá tải: nghỉ 3 phút, dùng mô hình sau
            s = _ks(f"{key['id']}|{model}")
            s.update(until=time.time() + 180, err="không trả lời (quá tải)")
            raise QuotaError(s["err"])
        try:
            js = r.json()
        except ValueError:
            js = {}
        if r.status_code == 400 and "thinking" in json.dumps(js).lower() and "thinkingConfig" in gen:
            gen.pop("thinkingConfig")   # mô hình không hỗ trợ mức suy nghĩ này -> gọi lại không đặt
            continue
        break
    s = _ks(f"{key['id']}|{model}")
    if r.status_code == 404 or (r.status_code == 400 and re.search(r"no longer available|not found|is not supported", json.dumps(js))):
        s.update(until=-1, err="mô hình không dùng được: " + ((js.get("error") or {}).get("message") or "")[:150])
        raise QuotaError(s["err"])
    if r.status_code == 429:
        viol = [(v.get("quotaId"), v.get("quotaValue")) for d in ((js.get("error") or {}).get("details") or [])
                for v in (d.get("violations") or [])]
        log.info("Gemini 429 %s khoá %s: %s retry=%s", model, key["id"], viol, _retry_delay(js))
        if _per_day(js):
            s.update(until=_pt_midnight(), err="hết lượt trong ngày")
        else:
            s.update(until=time.time() + (_retry_delay(js) or 60), err="hết lượt theo phút")
        raise QuotaError(s["err"])
    if r.status_code in (400, 401, 403) and any(x in json.dumps(js) for x in ("API_KEY_INVALID", "PERMISSION_DENIED", "API key not valid",
                                                                             "SERVICE_DISABLED", "has been suspended")):
        ks = _ks(key["id"])
        ks.update(until=-1, err=((js.get("error") or {}).get("message") or f"HTTP {r.status_code}")[:200])
        raise KeyError_(ks["err"])
    if r.status_code >= 500:
        log.info("Gemini %s %s khoá %s", r.status_code, model, key["id"])
    if r.status_code >= 500:   # 503 = mô hình quá tải: nghỉ 1 phút, dùng mô hình kế tiếp
        s.update(until=time.time() + (60 if r.status_code == 503 else 30), err="quá tải" if r.status_code == 503 else f"máy chủ Google lỗi {r.status_code}")
        raise QuotaError(s["err"])
    if r.status_code != 200:
        raise RuntimeError(((js.get("error") or {}).get("message") or f"HTTP {r.status_code}")[:300])
    try:
        text = "".join(p.get("text", "") for p in js["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError):
        reason = ((js.get("candidates") or [{}])[0].get("finishReason") or (js.get("promptFeedback") or {}).get("blockReason"))
        raise RuntimeError(f"Gemini không trả lời ({reason or 'không rõ'})")
    s.update(err=None, ok=s["ok"] + 1)
    return text


def test_key(kid):
    """Thử khoá với từng mô hình theo thứ tự; dùng được 1 mô hình là được."""
    k = next((k for k in cfg()["keys"] if k["id"] == kid), None)
    if not k:
        raise ApiError(404, "Không có khoá này")
    _ks(kid).update(until=0, err=None)
    errs = []
    for model in cfg()["models"]:
        _ks(f"{kid}|{model}").update(until=0, err=None)
        try:
            out = gemini(k, model, "Trả về JSON.", 'Dịch sang tiếng Việt, trả [{"i":1,"t":"..."}]: [{"i":1,"t":"Good morning"}]', timeout=60)
            return {"ok": True, "model": model, "sample": out[:120]}
        except KeyError_ as e:
            return {"ok": False, "error": str(e)[:200]}
        except (QuotaError, RuntimeError, requests.RequestException) as e:
            errs.append(f"{model}: {str(e)[:120]}")
    return {"ok": False, "error": " · ".join(errs)[:300]}


# ---------- VTT ----------
def parse_vtt(text):
    """-> [(timing, [dòng chữ])] (bỏ NOTE/STYLE, thẻ định dạng)."""
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = [x for x in block.split("\n") if x.strip()]
        ti = next((n for n, x in enumerate(lines) if "-->" in x), None)
        if ti is None:
            continue
        txt = [subs_mod._plain(x) for x in lines[ti + 1:]]
        txt = [x for x in txt if x]
        if txt:
            cues.append((lines[ti].strip(), txt))
    return cues


def write_vtt(path, cues, vi):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fo:
        fo.write("WEBVTT\n\n")
        for n, (timing, _) in enumerate(cues):
            fo.write(f"{timing}\n{vi[n].strip()}\n\n")
    os.replace(tmp, path)


def gen_path(fid):
    return os.path.join(config.settings.data_dir, "subs", "gen", f"{fid}.vi.vtt")


def _work_path(fid):
    return os.path.join(config.settings.data_dir, "subs", "work", f"{fid}.json")


class Partial(ValueError):
    """Thiếu vài câu: giữ các câu đã dịch được (got), chỉ dịch lại câu thiếu."""
    def __init__(self, got, miss):
        super().__init__(f"thiếu {len(miss)} câu")
        self.got, self.miss = got, miss


def _check_chunk(items, want):
    """Kết quả một đoạn -> {i: câu}; thiếu ít câu -> Partial; sai -> ValueError."""
    m = re.search(r"\[.*\]", items, re.S)
    arr = json.loads(m.group(0) if m else items, strict=False)   # mô hình đôi khi để tab/xuống dòng thật trong chuỗi
    got = {}
    for x in arr:
        if isinstance(x, dict) and isinstance(x.get("i"), int) and isinstance(x.get("t"), str):
            got[x["i"]] = x["t"].replace("\\n", "\n").strip()
    miss = [i for i in want if not got.get(i)]
    have = [i for i in want if got.get(i)]
    bad = [i for i in have if RE_CJK.search(got[i])]
    if len(bad) > max(1, len(want) // 20):
        raise ValueError("lẫn chữ Hán/Hàn/Nhật")
    joined = " ".join(got[i] for i in have)
    if len(joined) > 200 and len(RE_VI.findall(joined)) < len(joined) * 0.02:
        raise ValueError("không phải tiếng Việt")
    if miss:
        if len(miss) > len(want) // 2:
            raise ValueError(f"thiếu {len(miss)} câu")
        raise Partial({i: got[i] for i in have}, miss)
    return {i: got[i] for i in want}


# ---------- chọn file cần dịch ----------
def en_source(subs):
    """Chỉ số phụ đề tiếng Anh tốt nhất (không bắt buộc/forced, dạng chữ; ưu tiên file rời, SDH sau)."""
    best = None
    for i, s in enumerate(subs):
        if (s.get("lang") or "").lower() not in EN_LANGS or s.get("forced") or s.get("text") is False:
            continue
        if s.get("kind") == "emb" and (s.get("codec") or "") in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"):
            continue
        score = (2 if s.get("kind") == "file" else 1) - (0.5 if re.search(r"sdh|hearing", s.get("title") or "", re.I) else 0)
        if best is None or score > best[0]:
            best = (score, i)
    return best[1] if best else None


def enqueue():
    """Thêm việc cho file đã xác nhận không có tiếng Việt (vi_probe='none') có phụ đề tiếng Anh. Trả số việc mới."""
    rows = db.q("""SELECT f.id, f.title_id, f.subs, t.kind FROM files f JOIN titles t ON t.id=f.title_id
                   WHERE f.status='active' AND t.status IN ('active','review') AND f.vi_probe='none'
                     AND NOT (COALESCE(f.vi_audio,0)=1 OR COALESCE(f.vi_sub,0)=1)
                     AND (f.subs LIKE '%"en"%' OR f.subs LIKE '%"eng"%')
                     AND NOT EXISTS (SELECT 1 FROM sub_jobs j WHERE j.file_id=f.id)
                     AND NOT EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=f.id AND s.state='done')""")
    n, now = 0, db.now()
    for r in rows:
        idx = en_source(json.loads(r["subs"] or "[]"))
        if idx is None:
            continue
        if r["kind"] == "movie" and db.q1("""SELECT 1 FROM files WHERE title_id=? AND status='active' AND id<>?
                                             AND (vi_audio=1 OR vi_sub=1)""", (r["title_id"], r["id"])):
            continue   # phim lẻ đã có bản khác có tiếng Việt
        db.x("INSERT OR IGNORE INTO sub_jobs(file_id, title_id, src_idx, state, created_at, updated_at) VALUES(?,?,?,?,?,?)",
             (r["id"], r["title_id"], idx, "queued", now, now))
        n += 1
    if n:
        log.info("dịch phụ đề: thêm %d việc", n)
    return n


# ---------- giai đoạn 4: chép lời (Whisper, tools/videtect) rồi dịch – phim không có phụ đề nào để dịch ----------
ASR_SRC = -1          # sub_jobs.src_idx: nguồn là bản chép lời <data>/vi-detect/asr/<file_id>.json
ASR_KINDS = ("movie",)   # người dùng chọn 04/12/2026: phim lẻ trước; phim bộ để sau
LANG_NAMES = {"en": "tiếng Anh", "zh": "tiếng Trung", "ko": "tiếng Hàn", "ja": "tiếng Nhật", "th": "tiếng Thái", "fr": "tiếng Pháp",
              "es": "tiếng Tây Ban Nha", "de": "tiếng Đức", "it": "tiếng Ý", "ru": "tiếng Nga", "hi": "tiếng Hindi", "yue": "tiếng Quảng Đông"}


def _asr_dir():
    return os.path.join(config.settings.data_dir, "vi-detect", "asr")


def _asr_ready(f):
    try:
        r = json.load(open(os.path.join(_asr_dir(), f"{f['id']}.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return r if (r.get("size"), r.get("mtime")) == (f["size"], f["mtime"]) else None


def _ts(sec):
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def _wrap(text, width=42):
    """Câu dài -> 2 dòng, ngắt ở dấu cách gần giữa nhất."""
    text = " ".join(text.split())
    if len(text) <= width or " " not in text:
        return [text]
    mid = len(text) // 2
    cut = min((i for i, ch in enumerate(text) if ch == " "), key=lambda i: abs(i - mid))
    return [text[:cut], text[cut + 1:]]


def enqueue_asr():
    """Phim lẻ đã xác nhận không có tiếng Việt, không có phụ đề tiếng Anh để dịch, đã tìm phụ đề cộng đồng mà không có:
    chưa chép lời -> ghi <data>/vi-detect/asr-want.json cho videtect (phim mới tải về trước); chép lời xong -> thêm việc dịch.
    Trả số việc dịch mới."""
    kinds = ",".join("?" * len(ASR_KINDS))
    rows = db.q(f"""SELECT f.id, f.title_id, f.root_key, f.rel_path, f.size, f.mtime, f.subs, f.added_at FROM files f
                    JOIN titles t ON t.id=f.title_id
                    WHERE f.status='active' AND t.status IN ('active','review') AND t.kind IN ({kinds})
                      AND (t.ext_id IS NULL OR (t.ext_id NOT LIKE 'yt-%' AND t.ext_id NOT LIKE 'fb-%' AND t.ext_id NOT LIKE 'ser-%'))
                      AND f.vi_probe='none' AND NOT (COALESCE(f.vi_audio,0)=1 OR COALESCE(f.vi_sub,0)=1)
                      AND NOT EXISTS (SELECT 1 FROM sub_jobs j WHERE j.file_id=f.id)
                      AND EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=f.id AND s.state IN ('notfound','error'))
                      AND NOT EXISTS (SELECT 1 FROM files o WHERE o.title_id=f.title_id AND o.status='active' AND o.id<>f.id
                                      AND (o.vi_audio=1 OR o.vi_sub=1))
                    ORDER BY f.added_at DESC""", ASR_KINDS)
    want, n, now = [], 0, db.now()
    for r in rows:
        if en_source(json.loads(r["subs"] or "[]")) is not None:
            continue   # có phụ đề tiếng Anh: enqueue() thường lo
        res = _asr_ready(r)
        if res is None:
            want.append({"id": r["id"], "root_key": r["root_key"], "rel_path": r["rel_path"], "size": r["size"], "mtime": r["mtime"]})
            continue
        if res.get("lang") == "vi" and len(res.get("cues") or []) >= 50:
            # nghe cả phim đều là tiếng Việt (nghe thử 3 đoạn 30 giây trước đây bỏ sót) -> có thuyết minh/lồng tiếng
            db.x("""UPDATE files SET vi_burn='tm', vi_probe='tm', vi_audio=1 WHERE id=? AND size=? AND mtime=?""",
                 (r["id"], r["size"], r["mtime"]))
            log.info("chép lời: %s là tiếng Việt -> đánh dấu có thuyết minh", r["rel_path"][-80:])
            continue
        if res.get("error") or res.get("lang") == "vi" or len(res.get("cues") or []) < 20:
            err = ("Chép lời lỗi: " + res["error"] if res.get("error") else "Tiếng nói là tiếng Việt" if res.get("lang") == "vi"
                   else f"Chép lời được quá ít ({len(res.get('cues') or [])} câu)")
            db.x("""INSERT OR IGNORE INTO sub_jobs(file_id, title_id, src_idx, state, error, created_at, updated_at, finished_at)
                    VALUES(?,?,?,?,?,?,?,?)""", (r["id"], r["title_id"], ASR_SRC, "error", err[:300], now, now, now))
            continue
        db.x("INSERT OR IGNORE INTO sub_jobs(file_id, title_id, src_idx, state, created_at, updated_at) VALUES(?,?,?,?,?,?)",
             (r["id"], r["title_id"], ASR_SRC, "queued", now, now))
        n += 1
    p = os.path.join(config.settings.data_dir, "vi-detect", "asr-want.json")
    try:
        old = json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if old != want:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w", encoding="utf-8") as fo:
            json.dump(want, fo, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    status["asr_want"] = len(want)
    if n:
        log.info("chép lời xong %d phim -> thêm việc dịch", n)
    return n


def _next_job():
    """Ưu tiên (người dùng chọn 30/11/2026): phim lẻ trước – phim mới tải về trước nhất; hết phim lẻ mới dịch phim bộ
    (bộ có người đang xem trước, rồi theo tập). "Dịch lại" của quản trị (prio) luôn trước."""
    with _lock:
        j = db.q1("""SELECT j.*, (SELECT MAX(p.updated_at) FROM progress p WHERE p.title_id=j.title_id) AS seen,
                            t.kind, e.season, e.episode, f.added_at
                     FROM sub_jobs j JOIN files f ON f.id=j.file_id JOIN titles t ON t.id=j.title_id
                     LEFT JOIN episodes e ON e.id=f.episode_id
                     WHERE j.state='queued' AND f.status='active'
                       AND NOT EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=j.file_id AND s.state='done')
                     ORDER BY j.prio DESC, t.kind<>'movie',
                              CASE WHEN t.kind='movie' THEN -f.added_at END,
                              (seen IS NULL), seen DESC, j.title_id, e.season, e.episode LIMIT 1""")
        if j:
            db.x("UPDATE sub_jobs SET state='running', updated_at=? WHERE id=?", (db.now(), j["id"]))
        return j


def _source_cues(f, idx):
    if idx == ASR_SRC:
        r = _asr_ready(f)
        if not r or r.get("error"):
            raise RuntimeError("Chép lời: " + ((r or {}).get("error") or "chưa có kết quả"))
        return [(f"{_ts(a)} --> {_ts(b)}", _wrap(t)) for a, b, t in r["cues"]]
    subs = json.loads(f["subs"] or "[]")
    for _ in range(600):   # phụ đề nhúng: tách nền (đọc cả file trên NAS) – chờ tối đa 30 phút
        st, val = subs_mod.get_vtt(f, subs, idx)
        if st == "ready":
            with open(val, encoding="utf-8", errors="replace") as fh:
                return parse_vtt(fh.read())
        if st == "error":
            raise RuntimeError(f"Không đọc được phụ đề tiếng Anh: {val}")
        time.sleep(3)
    raise RuntimeError("Tách phụ đề nhúng quá lâu")


def _film_ctx(title_id):
    t = db.q1("SELECT title_vi, title_en, original_title, year, overview FROM titles WHERE id=?", (title_id,))
    name = " / ".join(x for x in dict.fromkeys([t["title_vi"], t["title_en"], t["original_title"]]) if x)
    return (f"{name} ({t['year']})" if t["year"] else name), ((t["overview"] or "")[:600])


def run_job(j, stop=lambda: False):
    """Dịch một việc. Hết lượt mọi khoá -> trả 'paused' (giữ tiến độ); xong -> 'done'."""
    f = db.q1("SELECT * FROM files WHERE id=?", (j["file_id"],))
    if not f or f["status"] != "active":
        raise RuntimeError("File không còn trong thư viện")
    f = dict(f)
    cues = _source_cues(f, j["src_idx"])
    if len(cues) < 20:
        raise RuntimeError(f"Phụ đề tiếng Anh quá ngắn ({len(cues)} câu)")
    wp = _work_path(f["id"])
    os.makedirs(os.path.dirname(wp), exist_ok=True)
    try:
        work = json.load(open(wp, encoding="utf-8"))
        if work.get("n") != len(cues) or work.get("mtime") != f["mtime"]:
            work = None
    except (OSError, ValueError):
        work = None
    work = work or {"n": len(cues), "mtime": f["mtime"], "vi": {}}
    film, plot = _film_ctx(j["title_id"])
    src = "phụ đề tiếng Anh"
    if j["src_idx"] == ASR_SRC:
        lang = (_asr_ready(f) or {}).get("lang") or "?"
        src = (f"lời thoại phim (ngôn ngữ gốc: {LANG_NAMES.get(lang, lang)}) do máy chép tự động từ tiếng nói – có thể nghe nhầm, "
               "sai chính tả hoặc ngắt câu chưa đúng; hãy dịch theo ý hợp ngữ cảnh, câu vô nghĩa thì dịch sát nhất có thể")
    system = PROMPT.format(src=src, film=film, plot=f"Nội dung: {plot}" if plot else "")
    db.x("UPDATE sub_jobs SET total_cues=?, updated_at=? WHERE id=?", (len(cues), db.now(), j["id"]))
    status["running"][j["id"]] = {"title": film, "done": len(work["vi"]), "total": len(cues)}
    try:
        start = 0
        while start < len(cues):
            want = [i for i in range(start, min(start + CHUNK, len(cues))) if str(i) not in work["vi"]]
            if not want:
                start += CHUNK
                continue
            if stop():
                return "paused"
            prev = [work["vi"][str(i)] for i in range(max(0, want[0] - 6), want[0]) if str(i) in work["vi"]]
            user = ((("Các câu trước (đã dịch, để giữ mạch): " + " | ".join(prev) + "\n\n") if prev else "")
                    + json.dumps([{"i": i, "t": "\n".join(cues[i][1])} for i in want], ensure_ascii=False))
            got, tries, part, todo = None, 0, {}, list(want)
            while got is None:
                pick, soon = _pick_key()
                if not pick:
                    if soon is None:
                        status["message"] = ("Không có khoá/mô hình Gemini nào dùng được – kiểm tra trong Quản trị → Cài đặt"
                                             if cfg()["keys"] else "Chưa có khoá Gemini – nhập trong Quản trị → Cài đặt")
                        status["pause_until"] = int(time.time() + 1800)
                        return "paused"
                    if soon - time.time() > 120:   # mọi khoá hết lượt lâu -> tạm dừng, nhường việc
                        status["pause_until"] = int(soon)
                        return "paused"
                    time.sleep(max(1, soon - time.time()))
                    continue
                key, model = pick
                try:
                    got = {**part, **_check_chunk(gemini(key, model, system, user), todo)}
                    db.x("UPDATE sub_jobs SET model=? WHERE id=?", (model, j["id"]))
                except Partial as e:   # thiếu vài câu: giữ phần đã dịch, lần sau chỉ gửi câu thiếu
                    part.update(e.got)
                    todo = e.miss
                    ctx = [part.get(i) or work["vi"].get(str(i)) for i in range(max(0, todo[0] - 4), todo[0])]
                    user = (("Các câu trước (đã dịch, để giữ mạch): " + " | ".join(x for x in ctx if x) + "\n\n")
                            + json.dumps([{"i": i, "t": "\n".join(cues[i][1])} for i in todo], ensure_ascii=False))
                    tries += 1
                    if tries >= 6:
                        raise RuntimeError(f"Dịch lỗi ở câu {todo[0] + 1}: {e}")
                    _ks(f"{key['id']}|{model}")["last"] = time.time() + 20   # thử mô hình/khoá khác cho câu thiếu
                except QuotaError:
                    continue
                except KeyError_ as e:
                    log.warning("khoá Gemini %s hỏng: %s", key["id"], e)
                    continue
                except (ValueError, RuntimeError, requests.RequestException) as e:
                    tries += 1
                    if tries >= 6:
                        raise RuntimeError(f"Dịch lỗi ở câu {want[0] + 1}: {e}")
                    _ks(f"{key['id']}|{model}")["last"] = time.time() + 20
                    time.sleep(3)
            for i in want:
                work["vi"][str(i)] = got[i]
            with open(wp + ".tmp", "w", encoding="utf-8") as fo:
                json.dump(work, fo, ensure_ascii=False)
            os.replace(wp + ".tmp", wp)
            status["pause_until"] = None
            status["running"][j["id"]]["done"] = len(work["vi"])
            db.x("UPDATE sub_jobs SET done_cues=?, updated_at=? WHERE id=?", (len(work["vi"]), db.now(), j["id"]))
            start += CHUNK
        out = gen_path(f["id"])
        os.makedirs(os.path.dirname(out), exist_ok=True)
        write_vtt(out, cues, [work["vi"][str(i)] for i in range(len(cues))])
        os.remove(wp)
        return "done"
    finally:
        status["running"].pop(j["id"], None)


# ---------- worker nền ----------
_stop = threading.Event()
_threads = []


def _worker(n):
    while not _stop.is_set():
        try:
            c = cfg()
            if not c["enabled"] or not c["keys"] or n >= min(MAX_WORKERS, len(c["keys"])):
                _stop.wait(30)
                continue
            if status["pause_until"] and status["pause_until"] > time.time():
                _stop.wait(min(300, status["pause_until"] - time.time()))
                continue
            if n == 0:
                enqueue()
                enqueue_asr()
            j = _next_job()
            if not j:
                _stop.wait(120)
                continue
            try:
                res = run_job(j, _stop.is_set)
            except Exception as e:  # noqa
                log.warning("dịch phụ đề #%s lỗi: %s", j["id"], e)
                db.x("UPDATE sub_jobs SET state='error', error=?, updated_at=? WHERE id=?", (str(e)[:300], db.now(), j["id"]))
                continue
            if res == "done":
                db.x("UPDATE sub_jobs SET state='done', error=NULL, finished_at=?, updated_at=? WHERE id=?", (db.now(), db.now(), j["id"]))
                log.info("dịch phụ đề xong #%s (%s)", j["id"], j["file_id"])
            else:
                db.x("UPDATE sub_jobs SET state='queued', updated_at=? WHERE id=?", (db.now(), j["id"]))
                _stop.wait(10)
        except Exception:  # noqa
            log.exception("worker dịch phụ đề")
            _stop.wait(60)


def start():
    ensure_schema()
    if os.environ.get("HGVM_SUBTR", "1") != "1":   # test: không chạy worker nền
        return
    db.x("UPDATE sub_jobs SET state='queued' WHERE state='running'")   # dở dang từ lần chạy trước
    for n in range(MAX_WORKERS):
        t = threading.Thread(target=_worker, args=(n,), daemon=True, name=f"subtr{n}")
        t.start()
        _threads.append(t)


def stop():
    _stop.set()


# ---------- API quản trị ----------
def _overview():
    c = cfg()
    now = time.time()
    keys = []
    for k in c["keys"]:
        kst = _ks(k["id"])
        ms = []
        for m in c["models"]:
            s = _ks(f"{k['id']}|{m}")
            ms.append({"model": m, "state": "invalid" if s["until"] == -1 else "cooldown" if s["until"] > now else "ok",
                       "until": s["until"] if s["until"] > now else None, "error": s["err"], "ok_today": s["ok"]})
        if kst["until"] == -1:
            st, until, err = "invalid", None, kst["err"]
        elif any(m["state"] == "ok" for m in ms):
            st, until, err = "ok", None, None
        elif any(m["state"] == "cooldown" for m in ms):
            st, until = "cooldown", min(m["until"] for m in ms if m["state"] == "cooldown")
            err = "; ".join(f"{m['model']}: {m['error']}" for m in ms if m["error"])
        else:
            st, until, err = "invalid", None, "; ".join(f"{m['model']}: {m['error']}" for m in ms if m["error"])
        keys.append({"id": k["id"], "masked": _mask(k["key"]), "added_at": k.get("added_at"), "state": st, "until": until,
                     "error": err, "ok_today": sum(m["ok_today"] for m in ms), "models": ms})
    counts = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) AS n FROM sub_jobs GROUP BY state")}
    waiting = db.q1("""SELECT COUNT(*) FROM files WHERE status='active' AND vi_probe IS NULL
                       AND NOT (COALESCE(vi_audio,0)=1 OR COALESCE(vi_sub,0)=1)
                       AND (subs LIKE '%"en"%' OR subs LIKE '%"eng"%')""")[0]
    recent = [dict(r) for r in db.q("""SELECT j.id, j.state, j.done_cues, j.total_cues, j.error, j.updated_at, j.finished_at,
                                              COALESCE(t.title_vi, t.title_en) AS title, e.season, e.episode
                                       FROM sub_jobs j JOIN titles t ON t.id=j.title_id JOIN files f ON f.id=j.file_id
                                       LEFT JOIN episodes e ON e.id=f.episode_id
                                       WHERE j.state IN ('running','error','done') ORDER BY j.updated_at DESC LIMIT 40""")]
    all_cool = keys and all(k["state"] != "ok" for k in keys)
    hour = db.q1("SELECT COUNT(*), COALESCE(SUM(total_cues),0) FROM sub_jobs WHERE state='done' AND finished_at > ?", (db.now() - 3600,))
    last = db.q1("SELECT model FROM sub_jobs WHERE model IS NOT NULL ORDER BY updated_at DESC LIMIT 1")
    return {"enabled": c["enabled"], "model": c["model"], "keys": keys, "counts": counts, "waiting_detect": waiting,
            "pause_until": status["pause_until"] if all_cool else None, "message": status["message"] if not keys else None,
            "running": list(status["running"].values()), "recent": recent,
            "last_hour": {"files": hour[0], "cues": hour[1]}, "asr_want": status.get("asr_want", 0), "model_now": last["model"] if last else None}


@route("admin")
def admin_get(request):   # luồng phụ (gói ổn định 3)
    return ok(_overview())


@route("admin")
async def admin_save(request):
    d = await body(request)
    user = request.state.user
    c = cfg()
    res = {}
    if (d.get("add_keys") or "").strip():
        new, dup, bad = add_keys(d["add_keys"])
        if not new:
            why = ([f"{dup} khoá đã có"] if dup else []) + ([f"khoá sai dạng ({'; '.join(bad[:3])})"] if bad else [])
            raise ApiError(400, "Không thêm được khoá nào: " + (", ".join(why) or "không thấy khoá trong nội dung dán"))
        from starlette.concurrency import run_in_threadpool
        tests = [await run_in_threadpool(test_key, kid) for kid in new[:8]]   # thử thật ngay khi thêm
        res = {"added": len(new), "skipped": dup + len(bad), "bad": bad,
               "working": sum(1 for t in tests if t["ok"]), "tested": len(tests),
               "errors": [t["error"] for t in tests if not t["ok"]][:3]}
        c = cfg()
    if d.get("remove_key"):
        remove_key(str(d["remove_key"]))
        c = cfg()
    if "enabled" in d:
        c["enabled"] = bool(d["enabled"])
    if d.get("model"):
        m = str(d["model"]).strip()
        ms = [x.strip() for x in m.split(",") if x.strip()]
        if not ms or len(ms) > 5 or not all(re.fullmatch(r"gemini-[a-z0-9.\-]{2,40}", x) for x in ms):
            raise ApiError(400, "Tên mô hình không hợp lệ (vd. gemini-3.5-flash, gemini-3.5-flash-lite – cách nhau dấu phẩy)")
        c["model"] = ", ".join(ms)
    _save_cfg(c)
    db.audit("subtr_settings", user["id"], {k: (v if k != "add_keys" else f"{res.get('added', 0)} khoá") for k, v in d.items()},
             ip_of(request))
    status["pause_until"] = None
    return ok(res)


@route("admin")
async def admin_test(request):
    from starlette.concurrency import run_in_threadpool
    d = await body(request)
    return ok(await run_in_threadpool(test_key, str(d.get("id") or "")))


@route("admin")
async def admin_job(request):
    d = await body(request)
    jid = int(request.path_params["id"])
    j = db.q1("SELECT * FROM sub_jobs WHERE id=?", (jid,))
    if not j:
        raise ApiError(404, "Không có việc này")
    if d.get("action") == "retry":
        db.x("UPDATE sub_jobs SET state='queued', error=NULL, prio=1, updated_at=? WHERE id=?", (db.now(), jid))
    elif d.get("action") == "delete":   # xoá bản dịch (dịch sai) – dịch lại thì bấm "Dịch lại"
        try:
            os.remove(gen_path(j["file_id"]))
        except OSError:
            pass
        from . import subnas
        subnas.discard(j["file_id"], "gen")
        db.x("UPDATE sub_jobs SET state='error', error='Quản trị đã xoá bản dịch', updated_at=? WHERE id=?", (db.now(), jid))
    else:
        raise ApiError(400, "Thao tác không hợp lệ")
    db.audit("subtr_job", request.state.user["id"], {"id": jid, "action": d.get("action")}, ip_of(request))
    return ok()


routes = [
    Route("/api/admin/subtr", admin_get),
    Route("/api/admin/subtr", admin_save, methods=["POST"]),
    Route("/api/admin/subtr/test", admin_test, methods=["POST"]),
    Route("/api/admin/subtr/job/{id:int}", admin_job, methods=["POST"]),
]
