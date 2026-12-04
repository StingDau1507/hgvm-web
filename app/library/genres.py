"""Chuẩn hoá thể loại về tiếng Việt, tên ngắn không có chữ "Phim" đứng đầu ("Hành Động", "Chính Kịch", "Hài"…).

TMDB vi-VN chưa dịch các thể loại riêng của phim bộ ("Action & Adventure", "Sci-Fi & Fantasy"...),
info.json đôi khi ghi tiếng Anh ("Drama", "Crime"). Thể loại ghép được tách đôi để lọc chung với phim lẻ.
"""
import json
import re

_MAP = {
    "action": ["Hành Động"], "adventure": ["Phiêu Lưu"], "animation": ["Hoạt Hình"],
    "comedy": ["Hài"], "crime": ["Hình Sự"], "documentary": ["Tài Liệu"], "drama": ["Chính Kịch"],
    "family": ["Gia Đình"], "fantasy": ["Giả Tượng"], "history": ["Lịch Sử"], "horror": ["Kinh Dị"],
    "music": ["Nhạc"], "musical": ["Nhạc"], "mystery": ["Bí Ẩn"], "romance": ["Lãng Mạn"],
    "science fiction": ["Khoa Học Viễn Tưởng"], "sci-fi": ["Khoa Học Viễn Tưởng"],
    "thriller": ["Gây Cấn"], "war": ["Chiến Tranh"], "western": ["Miền Tây"],
    "tv movie": ["Chương Trình Truyền Hình"],
    # thể loại riêng của phim bộ
    "action & adventure": ["Hành Động", "Phiêu Lưu"],
    "sci-fi & fantasy": ["Khoa Học Viễn Tưởng", "Giả Tượng"],
    "war & politics": ["Chiến Tranh", "Chính Trị"],
    "kids": ["Thiếu Nhi"], "news": ["Tin Tức"], "reality": ["Truyền Hình Thực Tế"],
    "soap": ["Truyền Hình Dài Tập"], "talk": ["Talk Show"],
    "bộ": [], "lẻ": [],   # "Phim bộ"/"Phim lẻ" (info.json phim bộ gom từ YouTube/Facebook) không phải thể loại
    "politics": ["Chính Trị"], "sport": ["Thể Thao"], "sports": ["Thể Thao"], "biography": ["Tiểu Sử"],
}


RE_PREFIX = re.compile(r"^phim\s+(?=\S)", re.I)


def short(name):
    """Bỏ chữ "Phim" đứng đầu: "Phim Hành Động" -> "Hành Động" (tên thể loại TMDB vi-VN)."""
    return RE_PREFIX.sub("", name.strip())


def _key(s):
    return re.sub(r"\s+", " ", s.strip().lower().replace(" and ", " & "))


def normalize(value):
    """list/chuỗi JSON/chuỗi "a, b"/list dict {"name"} -> list tên thể loại tiếng Việt, không trùng, giữ thứ tự."""
    if isinstance(value, str):
        s = value.strip()
        if s.startswith("["):
            try:
                value = json.loads(s)
            except ValueError:
                value = [s]
        else:
            value = [x for x in s.split(",")]
    out = []
    for g in value or []:
        if isinstance(g, dict):
            g = g.get("name")
        if not isinstance(g, str) or not g.strip():
            continue
        g = short(g)  # TMDB vi-VN: "Phim Hoạt Hình" -> "Hoạt Hình"
        for v in _MAP.get(_key(g), [g]):
            if v not in out:
                out.append(v)
    return out


def normalize_all():
    """Chuẩn hoá thể loại đã lưu trong DB (kể cả phim sửa tay – chỉ đổi tên, không đổi ý). Trả số phim đã đổi."""
    from .. import db
    n = 0
    for r in db.q("SELECT id, genres FROM titles WHERE genres IS NOT NULL AND genres<>'[]'"):
        new = json.dumps(normalize(r["genres"]), ensure_ascii=False)
        if new != r["genres"]:
            db.x("UPDATE titles SET genres=? WHERE id=?", (new, r["id"]))
            n += 1
    return n
