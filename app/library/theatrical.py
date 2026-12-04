"""Phim chiếu rạp 12 tháng gần nhất – danh mục "Phim chiếu rạp" tự động (không theo thư mục Chieu-Rap trên NAS).

- Phim chiếu rạp tại Việt Nam: TMDB discover region=VN, loại phát hành 2|3 (chiếu giới hạn / chiếu rạp) trong 365 ngày qua,
  ngày chiếu lấy từ /movie/{id}/release_dates (VN).
- Phim trong thư viện mà TMDB không có dữ liệu VN: lấy ngày chiếu rạp ở nước sản xuất (nếu trong 365 ngày qua).
  Phim chỉ phát hành trực tuyến (Netflix…) không tính.
Kết quả lưu settings["theatrical"], làm mới mỗi 12 giờ ở luồng nền. Phim chưa có hiện thẻ mờ để thành viên yêu cầu.
"""
import json
import logging
import threading
import time

from .. import db
from . import tmdb

log = logging.getLogger("hgvm.theatrical")

WINDOW_DAYS = 365
REFRESH_SEC = 12 * 3600
THEATRICAL = (2, 3)  # TMDB release type: 2 chiếu giới hạn, 3 chiếu rạp
_lock = threading.Lock()


def _theatrical_date(tmdb_id, countries):
    """Ngày chiếu rạp sớm nhất ở nước đầu tiên (theo thứ tự countries) có dữ liệu chiếu rạp."""
    d = tmdb.get(f"/movie/{tmdb_id}/release_dates", {}, max_age=30 * 86400)
    by = {r["iso_3166_1"]: r["release_dates"] for r in d.get("results", [])}
    for c in countries:
        dates = sorted(x["release_date"][:10] for x in by.get(c, []) if x.get("type") in THEATRICAL and x.get("release_date"))
        if dates:
            return dates[0], c
    return None, None


def refresh():
    if not tmdb.enabled() or not _lock.acquire(blocking=False):
        return
    try:
        today = time.strftime("%Y-%m-%d")
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - WINDOW_DAYS * 86400))
        items = {}
        page, pages = 1, 1
        while page <= min(pages, 30):
            d = tmdb.get("/discover/movie", {"region": "VN", "with_release_type": "2|3", "release_date.gte": since,
                                             "release_date.lte": today, "sort_by": "popularity.desc", "language": "vi-VN",
                                             "include_adult": "false", "page": page}, max_age=REFRESH_SEC)
            pages = d.get("total_pages") or 1
            for r in d.get("results", []):
                try:
                    date, _ = _theatrical_date(r["id"], ["VN"])
                except tmdb.TmdbError:
                    date = None
                date = date or r.get("release_date")
                if not date or not (since <= date <= today):
                    continue
                items[r["id"]] = {"tmdb_id": r["id"], "title": r.get("title") or r.get("original_title"), "date": date,
                                  "country": "VN", "year": int(date[:4]), "poster_path": r.get("poster_path"),
                                  "popularity": r.get("popularity") or 0}
            page += 1
        n_vn = len(items)
        # phim trong thư viện không có dữ liệu chiếu rạp VN: theo nước sản xuất
        for t in db.q("""SELECT tmdb_id, title_vi, year, countries, release_date FROM titles WHERE kind='movie'
                         AND tmdb_id IS NOT NULL AND status IN ('active','review') AND release_date>=?""",
                      (time.strftime("%Y-%m-%d", time.localtime(time.time() - (WINDOW_DAYS + 60) * 86400)),)):
            if t["tmdb_id"] in items:
                continue
            try:
                countries = [c for c in json.loads(t["countries"] or "[]") if isinstance(c, str) and len(c) == 2]
            except ValueError:
                countries = []
            if not countries:
                continue
            try:
                date, c = _theatrical_date(t["tmdb_id"], countries[:2])
            except tmdb.TmdbError:
                continue
            if date and since <= date <= today:
                items[t["tmdb_id"]] = {"tmdb_id": t["tmdb_id"], "title": t["title_vi"], "date": date, "country": c,
                                       "year": int(date[:4]), "poster_path": None, "popularity": 0}
        out = sorted(items.values(), key=lambda x: x["date"], reverse=True)
        db.set_setting("theatrical", {"updated": db.now(), "since": since, "items": out})
        log.info("phim chiếu rạp 12 tháng: %d (VN %d, theo nước sản xuất %d)", len(out), n_vn, len(out) - n_vn)
    except Exception as e:  # noqa
        log.warning("phim chiếu rạp: %s", e)
    finally:
        _lock.release()


def items():
    """Danh sách hiện tại (bỏ phim đã quá 12 tháng kể từ lần làm mới)."""
    st = db.get_setting("theatrical") or {}
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - WINDOW_DAYS * 86400))
    return [it for it in st.get("items", []) if it["date"] >= since], st.get("updated")


def maybe_refresh():
    st = db.get_setting("theatrical") or {}
    if time.time() - (st.get("updated") or 0) > REFRESH_SEC and not _lock.locked():
        threading.Thread(target=refresh, daemon=True, name="theatrical").start()
