"""Tên phim hiển thị: luôn ưu tiên tiếng Việt, viết hoa chữ cái đầu mỗi từ.

Thứ tự chọn tên tiếng Việt: tên gốc nếu là phim Việt -> title_vi (tiếng Việt, không phải bản dịch hỏng) -> tên TMDB vi-VN
-> bản dịch Ollama trong cache (translate.py) -> giữ nguyên.
"""
import re

_VI = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]", re.I)
_LETTER = re.compile(r"[^\W\d_]")
_KEEP_LOWER = {"x", "vs", "vs.", "v.", "&"}  # Hunter x Hunter, Godzilla vs. Kong


def has_vi(s):
    """Tên có chữ tiếng Việt (có ít nhất một ký tự đặc trưng)."""
    return bool(s and _VI.search(s))


def title_case(s):
    """Viết hoa chữ cái đầu mỗi từ, không đụng phần còn lại (giữ BURN·E, FBI, iPhone, 90s)."""
    if not s:
        return s
    out = []
    for tok in re.split(r"(\s+)", s.strip()):
        m = _LETTER.search(tok) if tok and not tok.isspace() and tok not in _KEEP_LOWER else None
        if m:
            i = m.start()
            ch, rest = tok[i], tok[i + 1:]
            if ch.islower() and not rest[:1].isupper() and not any(c.isdigit() for c in tok[:i]):
                tok = tok[:i] + ch.upper() + rest
        out.append(tok)
    return "".join(out)


def title_key(t):
    """Khoá cache bản dịch tên: tên tiếng Anh/hiện tại + năm + loại (phân biệt phim trùng tên)."""
    src = t.get("title_en") or t.get("title_vi") or ""
    return f"title:{src}|{t.get('year') or ''}|{t.get('kind') or ''}"


# chữ chỉ tiếng Việt có (không có trong tiếng Pháp/Tây Ban Nha/Bồ Đào Nha/Romania): nhận ra tên gốc là tiếng Việt
_VI_NATIVE = re.compile(r"[đơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịĩọỏốồổỗộớờởỡợụủũứừửữựỳỵỷỹ]", re.I)
_ABBR = {"jr", "sr", "dr", "mr", "mrs", "ms", "st", "vs", "co", "no", "inc", "ltd", "vol", "pt"}


def vi_native(s):
    return bool(s and _VI_NATIVE.search(s))


def junk_vi(s):
    """Tên tiếng Việt có dấu hiệu dịch máy hỏng: "- Gì", "Cám Ơn.", "Dầu Hỏa. Đúng Rồi, …", "♪ Đàn Bà Mỹ ♪"."""
    s = (s or "").strip()
    if not s:
        return True
    if re.match(r"^[-–—♪•*.,:;!?]", s) or "♪" in s or re.match(r"(?i)^từ bộ phim\b", s):
        return True
    m = re.search(r"(\S+)\.$", s)
    if m and not s.endswith(".."):  # chấm câu cuối tên (trừ viết tắt: Luxo Jr., K.O., S.W.A.T., George Và A.J.)
        w = m.group(1)
        if "." not in w and len(re.sub(r"\W", "", w)) >= 2 and any(c.islower() for c in w) and w.lower() not in _ABBR:
            return True
    for w in re.findall(r"(\w+)\.\s+\w", s):  # câu bị ngắt giữa tên: "Dầu Hỏa. Đúng Rồi"
        if len(w) >= 2 and any(c.islower() for c in w) and w.lower() not in _ABBR:
            return True
    return False


def good_vi(s):
    return has_vi(s) and not junk_vi(s)


def _clean(s):
    return title_case(re.sub(r"\s{2,}", " ", s or "").strip())


def pick_vi(t, tmdb_vi=None):
    """Chọn tên tiếng Việt tốt nhất cho dict t (title_vi, title_en, original_title, year, kind).
    Phim gốc Việt -> tên gốc (script nhập từng dịch máy tên tiếng Anh: "Bố Già" thành "- Gì")."""
    from . import translate
    og = t.get("original_title")
    if vi_native(og) and not junk_vi(og):
        return _clean(og)
    for cand in (t.get("title_vi"), og, tmdb_vi):
        if good_vi(cand):
            return _clean(cand)
    tr = translate.cached_title(t)
    keep = next((c for c in (t.get("title_vi"), tmdb_vi) if c and not junk_vi(c)), None)
    return _clean(tr or keep or t.get("title_en") or t.get("title_vi") or "")


def normalize_all():
    """Áp dụng pick_vi + viết hoa cho mọi phim chưa sửa tay. Trả số phim đã đổi."""
    from .. import db
    from .scanner import search_text
    n = 0
    for r in db.q("SELECT * FROM titles WHERE meta_locked=0"):
        r = dict(r)
        new = pick_vi(r)
        if new and new != r["title_vi"]:
            r["title_vi"] = new
            db.x("UPDATE titles SET title_vi=?, search=? WHERE id=?", (new, search_text(r), r["id"]))
            n += 1
    return n
