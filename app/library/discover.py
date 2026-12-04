"""Kho phim TMDB cho mục "Khám phá": phim chưa có trong thư viện, thành viên bấm "Yêu cầu" để tải về.

Không lấy toàn bộ TMDB (hơn 1 triệu phim, phần lớn là phim ngắn/không tên Việt/không poster) mà lọc theo lượt đánh giá:
- phim lẻ: >= 100 lượt, dài >= 40 phút; phim gốc Á (Hàn/Trung/Nhật/Thái/Việt…) >= 30 lượt (thấp hơn nữa lẫn nhiều phim 18+
  không được TMDB gắn cờ);
- phim bộ: >= 20 lượt; phim bộ gốc Á >= 3 lượt (phim Hoa ngữ/TVB/Hàn trên TMDB ít người chấm); bỏ tin tức, talk show.
Luôn bỏ phim người lớn (adult/softcore) và phim không có poster.

Mỗi truy vấn discover của TMDB chỉ trả tối đa 500 trang -> chia nhỏ theo khoảng ngày phát hành cho tới khi vừa.
Mỗi trang lấy 2 lần (vi-VN + en-US) để có cả tên Việt lẫn tên tiếng Anh (khớp nguồn cloud, hiển thị khi chưa có tên Việt).
Làm mới 7 ngày/lần ở luồng nền. Cột src = có nguồn trên cloud hay không (khớp lại sau mỗi lần chỉ mục cloud đổi).
"""
import datetime
import json
import logging
import threading
import time

from .. import db, security
from . import genres as genre_lib, tmdb, titles

log = logging.getLogger("hgvm.discover")

ASIAN = ["ko", "zh", "cn", "ja", "th", "vi"]
QUERIES = {
    "movie": [({"vote_count.gte": 100, "with_runtime.gte": 40}, None),
              ({"vote_count.gte": 30, "with_runtime.gte": 40}, ASIAN)],
    "tv": [({"vote_count.gte": 20, "without_genres": "10763,10767"}, None),
           ({"vote_count.gte": 3, "without_genres": "10763,10767"}, ASIAN)],
}
LANG_COUNTRY = {"ko": "KR", "zh": "CN", "cn": "HK", "ja": "JP", "th": "TH", "vi": "VN", "en": "US", "fr": "FR", "es": "ES",
                "de": "DE", "it": "IT", "hi": "IN", "ru": "RU", "pt": "BR", "tl": "PH", "id": "ID"}
REFRESH_SEC = 7 * 86400
PAGE_CACHE = 3 * 86400
MAX_PAGES = 500

_lock = threading.Lock()
progress = {"running": False}


def _date_keys(kind):
    return ("primary_release_date.gte", "primary_release_date.lte") if kind == "movie" else ("first_air_date.gte", "first_air_date.lte")


def _page(kind, params, page, lang):
    p = dict(params, page=page, language=lang, include_adult="false", sort_by="popularity.desc")
    return tmdb.get(f"/discover/{kind}", p, max_age=PAGE_CACHE)


def _ranges(kind, params, lo, hi):
    """Chia [lo, hi] (date) thành các khoảng mà mỗi khoảng <= 500 trang. Trả [(lo, hi, số trang)]."""
    k_lo, k_hi = _date_keys(kind)
    d = _page(kind, dict(params, **{k_lo: lo.isoformat(), k_hi: hi.isoformat()}), 1, "vi-VN")
    pages = d.get("total_pages") or 0
    if pages <= MAX_PAGES or (hi - lo).days < 2:
        return [(lo, hi, min(pages, MAX_PAGES))]
    mid = lo + (hi - lo) / 2
    return _ranges(kind, params, lo, mid) + _ranges(kind, params, mid + datetime.timedelta(days=1), hi)


def _genre_names(kind):
    out = {}
    for lang in ("vi-VN", "en-US"):
        try:
            for g in tmdb.get(f"/genre/{kind}/list", {"language": lang}, max_age=30 * 86400).get("genres", []):
                out.setdefault(g["id"], genre_lib.normalize([g["name"]]))
        except tmdb.TmdbError:
            pass
    return out


def _name_vi(r_vi, r_en, lang):
    vi = (r_vi.get("title") or r_vi.get("name") or "").strip()
    og = (r_vi.get("original_title") or r_vi.get("original_name") or "").strip()
    en = ((r_en or {}).get("title") or (r_en or {}).get("name") or "").strip()
    # TMDB vi-VN chưa dịch thì trả tên gốc (chữ Hán/Hàn…) – khi đó hiện tên tiếng Anh
    if lang == "vi" or titles.good_vi(vi) or (vi and vi != og):
        return titles.title_case(vi), en or None, og
    return titles.title_case(en or vi or og), en or None, og


def crawl():
    """Lấy kho phim từ TMDB. Chạy ở luồng nền (mất 15–30 phút lần đầu, các lần sau dùng cache trang)."""
    if not tmdb.enabled() or not _lock.acquire(blocking=False):
        return
    t0 = time.time()
    progress.clear()
    progress.update({"running": True, "started_at": db.now(), "pages": 0, "items": 0, "phase": "chuẩn bị"})
    try:
        today = datetime.date.today()
        lo = datetime.date(1900, 1, 1)
        total_new = 0
        for kind, qs in QUERIES.items():
            gmap = _genre_names(kind)
            for base, langs in qs:
                for lang in (langs or [None]):
                    params = dict(base)
                    if lang:
                        params["with_original_language"] = lang
                    progress["phase"] = f"{'phim lẻ' if kind == 'movie' else 'phim bộ'}{' ' + lang if lang else ''}"
                    k_lo, k_hi = _date_keys(kind)
                    for a, b, pages in _ranges(kind, params, lo, today):
                        rp = dict(params, **{k_lo: a.isoformat(), k_hi: b.isoformat()})
                        for page in range(1, pages + 1):
                            try:
                                vi = _page(kind, rp, page, "vi-VN").get("results", [])
                                en = {r["id"]: r for r in _page(kind, rp, page, "en-US").get("results", [])}
                            except tmdb.TmdbError as e:
                                log.warning("discover %s trang %d: %s", kind, page, e)
                                continue
                            total_new += _save(kind, vi, en, gmap)
                            progress["pages"] += 1
                            progress["items"] = total_new
        # phim không còn đạt tiêu chí (hoặc bị TMDB gỡ) sau 30 ngày không thấy lại -> xoá (trừ khi đang có yêu cầu)
        db.x("""DELETE FROM discover WHERE seen_at < ? AND NOT EXISTS (SELECT 1 FROM requests r WHERE r.kind=discover.kind
                AND r.tmdb_id=discover.tmdb_id AND r.status IN ('pending','approved'))""", (db.now() - 30 * 86400,))
        progress["phase"] = "khớp nguồn cloud"
        match_sources()
        n = db.q1("SELECT COUNT(*) FROM discover")[0]
        db.set_setting("discover_state", {"updated": db.now(), "count": n, "seconds": round(time.time() - t0),
                                          "pages": progress["pages"]})
        log.info("kho TMDB: %d phim (%d trang, %ds)", n, progress["pages"], time.time() - t0)
    except Exception as e:  # noqa
        log.exception("discover")
        st = db.get_setting("discover_state") or {}
        st["error"] = str(e)
        st["tried"] = db.now()
        db.set_setting("discover_state", st)
    finally:
        progress["running"] = False
        _lock.release()


def _save(kind, results, en, gmap):
    now = db.now()
    rows = []
    for r in results:
        if r.get("adult") or r.get("softcore") or not r.get("poster_path"):
            continue
        lang = r.get("original_language")
        name, name_en, og = _name_vi(r, en.get(r["id"]), lang)
        if not name:
            continue
        date = r.get("release_date") or r.get("first_air_date") or ""
        year = int(date[:4]) if date[:4].isdigit() else None
        g = []
        for gid in r.get("genre_ids") or []:
            for x in gmap.get(gid, []):
                if x not in g:
                    g.append(x)
        countries = r.get("origin_country") or ([LANG_COUNTRY[lang]] if lang in LANG_COUNTRY else [])
        overview = r.get("overview") or (en.get(r["id"]) or {}).get("overview") or None
        search = security.fold(" ".join(x for x in (name, name_en, og, str(year or "")) if x))
        rows.append((kind, r["id"], name, name_en, og, lang, year, date[:10] or None, overview, json.dumps(g, ensure_ascii=False),
                     json.dumps(countries), r.get("vote_average"), r.get("vote_count"), r.get("popularity"),
                     r.get("poster_path"), r.get("backdrop_path"), search, now))
    if rows:
        with db.tx():
            db.conn().executemany("""INSERT INTO discover(kind,tmdb_id,title_vi,title_en,original_title,lang,year,release_date,overview,
                genres,countries,rating,vote_count,popularity,poster_path,backdrop_path,search,seen_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(kind,tmdb_id) DO UPDATE SET title_vi=excluded.title_vi, title_en=excluded.title_en,
                original_title=excluded.original_title, lang=excluded.lang, year=excluded.year, release_date=excluded.release_date,
                overview=excluded.overview, genres=excluded.genres, countries=excluded.countries, rating=excluded.rating,
                vote_count=excluded.vote_count, popularity=excluded.popularity, poster_path=excluded.poster_path,
                backdrop_path=excluded.backdrop_path, search=excluded.search, seen_at=excluded.seen_at""", rows)
    return len(rows)


def match_sources():
    """Đánh dấu phim có nguồn trên cloud: 2 = thư mục ghi đúng mã TMDB, 1 = trùng tên + đúng năm. Trả số phim có nguồn."""
    from .cloud import name_variants
    by_id = {}
    for r in db.q("SELECT kind, tmdb_id FROM cloud_items WHERE tmdb_id IS NOT NULL"):
        by_id.setdefault(r["tmdb_id"], set()).add(r["kind"])
    by_name = {}
    for r in db.q("""SELECT n.name, i.kind, i.year FROM cloud_names n JOIN cloud_items i ON i.id=n.item_id
                     WHERE i.tmdb_id IS NULL AND i.year IS NOT NULL"""):
        by_name.setdefault(r["name"], set()).add((r["kind"], r["year"]))
    upd = []
    for r in db.q("SELECT id, kind, tmdb_id, title_vi, title_en, original_title, year, src FROM discover"):
        ks = by_id.get(r["tmdb_id"])
        src = 0
        if ks and (None in ks or r["kind"] in ks):
            src = 2
        elif r["year"]:
            names = set()
            for n in (r["title_en"], r["original_title"], r["title_vi"]):
                if n:
                    names |= name_variants(n)
            if any((k in (None, r["kind"])) and y == r["year"] for n in names for k, y in by_name.get(n, ())):
                src = 1
        if src != r["src"]:
            upd.append((src, r["id"]))
    if upd:
        with db.tx():
            db.conn().executemany("UPDATE discover SET src=? WHERE id=?", upd)
    cloud_upd = (db.get_setting("cloud_sources") or {}).get("updated")
    db.set_setting("discover_src_at", cloud_upd or db.now())
    n = db.q1("SELECT COUNT(*) FROM discover WHERE src>0")[0]
    log.info("kho TMDB: %d phim có nguồn cloud (%d thay đổi)", n, len(upd))
    return n


def status():
    st = dict(db.get_setting("discover_state") or {})
    st["count"] = db.q1("SELECT COUNT(*) FROM discover")[0]
    st["with_source"] = db.q1("SELECT COUNT(*) FROM discover WHERE src>0")[0]
    st["progress"] = dict(progress)
    return st


def start():
    if _lock.locked():
        return False
    threading.Thread(target=crawl, daemon=True, name="discover").start()
    return True


def maybe_refresh():
    """Gọi mỗi phút từ scheduler: kho cũ hơn 7 ngày -> lấy lại; chỉ mục cloud vừa đổi -> khớp lại nguồn."""
    if _lock.locked():
        return
    st = db.get_setting("discover_state") or {}
    if time.time() - (st.get("updated") or 0) > REFRESH_SEC and time.time() - (st.get("tried") or 0) > 3600:
        start()
        return
    cloud_upd = (db.get_setting("cloud_sources") or {}).get("updated")
    if st.get("updated") and cloud_upd and cloud_upd != db.get_setting("discover_src_at"):
        threading.Thread(target=_match_locked, daemon=True, name="discover-src").start()


def _match_locked():
    if not _lock.acquire(blocking=False):
        return
    try:
        match_sources()
    finally:
        _lock.release()
