"""Bảng xếp hạng phim của các nền tảng, cho hàng "Top" ở trang chủ.

- Netflix: Top 10 chính thức theo tuần cho Việt Nam (file TSV công khai của Netflix Tudum).
  File chỉ có tên tiếng Anh -> khớp sang mã TMDB bằng tìm kiếm, chỉ nhận khi trùng tên chính xác.
- Disney+, Prime Video, Apple TV+, HBO Max: không có bảng xếp hạng công khai cho Việt Nam; dùng độ phổ biến
  trên TMDB của các phim đang có trên nền tảng đó ở thị trường Mỹ (TMDB không có dữ liệu nền tảng cho VN).
Kết quả lưu vào settings["platform_charts"], làm mới mỗi 12 giờ ở luồng nền.
"""
import csv
import io
import logging
import re
import threading
import time
import urllib.request

from .. import db, security
from . import tmdb

log = logging.getLogger("hgvm.charts")

NETFLIX_TSV = "https://www.netflix.com/tudum/top10/data/all-weeks-countries.tsv"
COUNTRY = "VN"
OTHERS = [(337, "Disney+"), (9, "Prime Video"), (350, "Apple TV+"), (1899, "HBO Max")]
PER_PLATFORM = 10
REFRESH_SEC = 12 * 3600

_lock = threading.Lock()


def _fold(s):
    """So tên bỏ dấu, hoa/thường và dấu câu ("Final Destination: Bloodlines" = "Final Destination Bloodlines")."""
    return " ".join(re.sub(r"[^\w]+", " ", security.fold(s or "")).split())


def _netflix_rows():
    """[(kind, rank, name)] của tuần mới nhất ở Việt Nam."""
    req = urllib.request.Request(NETFLIX_TSV, headers={"User-Agent": "HGVM/1.0"})
    rows, week = [], ""
    with urllib.request.urlopen(req, timeout=120) as r:
        for rec in csv.reader(io.TextIOWrapper(r, encoding="utf-8"), delimiter="\t"):
            if len(rec) < 6 or rec[1] != COUNTRY:
                continue
            w = rec[2]
            if w > week:
                week, rows = w, []
            if w == week:
                kind = "movie" if rec[3] == "Films" else "tv"
                rows.append((kind, int(rec[4]), rec[5]))
    return week, sorted(rows, key=lambda x: (x[0], x[1]))


def _match(kind, name, cache):
    """Tên tiếng Anh -> kết quả TMDB (chỉ nhận khi tên trùng chính xác)."""
    key = f"{kind}|{name}"
    if cache.get(key):  # chỉ nhớ kết quả khớp được; tên chưa khớp thì lần sau thử lại
        return cache[key]
    t = "movie" if kind == "movie" else "tv"
    d = tmdb.get(f"/search/{t}", {"query": name, "language": "en-US", "include_adult": "false"}, max_age=7 * 86400)
    want = _fold(name)
    hit = None
    for r in d.get("results", [])[:20]:
        names = (r.get("title"), r.get("name"), r.get("original_title"), r.get("original_name"))
        if any(n and _fold(n) == want for n in names):
            hit = r["id"]
            break
    cache[key] = hit
    return hit


def _info(kind, tmdb_id):
    """Tên tiếng Việt, năm, poster cho phim chưa có trong thư viện."""
    d = tmdb.get(f"/{'movie' if kind == 'movie' else 'tv'}/{tmdb_id}", {"language": "vi-VN"}, max_age=7 * 86400)
    date = d.get("release_date") or d.get("first_air_date") or ""
    return {"title": d.get("title") or d.get("name") or d.get("original_title") or d.get("original_name"),
            "year": int(date[:4]) if date[:4].isdigit() else None, "poster_path": d.get("poster_path")}


def _item(kind, tmdb_id, rank, platform):
    it = {"kind": kind, "tmdb_id": tmdb_id, "rank": rank, "platform": platform}
    it.update(_info(kind, tmdb_id))
    return it


def refresh():
    """Tải lại bảng xếp hạng. Lỗi một nguồn không làm mất dữ liệu cũ của nguồn đó."""
    if not tmdb.enabled() or not _lock.acquire(blocking=False):
        return
    try:
        old = db.get_setting("platform_charts") or {}
        old_rows = {r["key"]: r for r in old.get("rows", [])}
        cache = db.get_setting("chart_title_map") or {}
        rows = []
        # Netflix VN
        try:
            week, nf = _netflix_rows()
            for kind, label in (("movie", "phim lẻ"), ("tv", "phim bộ")):
                items = []
                for k, rank, name in nf:
                    if k != kind:
                        continue
                    tid = _match(kind, name, cache)
                    if tid:
                        items.append(_item(kind, tid, rank, "Netflix"))
                    else:
                        log.info("Netflix #%d %s: không khớp được TMDB", rank, name)
                rows.append({"key": f"netflix-{kind}", "title": f"Top 10 {label} Netflix Việt Nam",
                             "subtitle": f"Tuần {week}", "ranked": True, "items": items})
        except Exception as e:  # noqa
            log.warning("Netflix Top 10: %s", e)
            rows += [old_rows[k] for k in ("netflix-movie", "netflix-tv") if k in old_rows]
        # các nền tảng khác: phổ biến trên TMDB (thị trường Mỹ), xen kẽ phim lẻ/phim bộ
        try:
            seen = {(it["kind"], it["tmdb_id"]) for r in rows for it in r["items"]}
            per = []
            for pid, pname in OTHERS:
                cand = []
                for kind in ("movie", "tv"):
                    d = tmdb.get(f"/discover/{kind}", {"watch_region": "US", "with_watch_providers": pid,
                                                        "with_watch_monetization_types": "flatrate",
                                                        "sort_by": "popularity.desc", "language": "vi-VN"}, max_age=REFRESH_SEC)
                    cand += [(r.get("popularity") or 0, kind, r["id"]) for r in d.get("results", [])]
                picked = []
                for _, kind, tid in sorted(cand, reverse=True):
                    if (kind, tid) in seen:
                        continue
                    seen.add((kind, tid))
                    picked.append(_item(kind, tid, len(picked) + 1, pname))
                    if len(picked) >= PER_PLATFORM:
                        break
                per.append(picked)
            mixed = [it for group in zip(*per) for it in group]  # xen kẽ: Disney+ #1, Prime #1, …
            rows.append({"key": "platforms", "title": "Đang hot trên các nền tảng",
                         "subtitle": "Disney+, Prime Video, Apple TV+, HBO Max · theo độ phổ biến TMDB",
                         "items": mixed})
        except Exception as e:  # noqa
            log.warning("nền tảng khác: %s", e)
            if "platforms" in old_rows:
                rows.append(old_rows["platforms"])
        db.set_setting("chart_title_map", cache)
        db.set_setting("platform_charts", {"updated": db.now(), "rows": rows})
        remember_hot(rows)
        log.info("bảng xếp hạng: %s", ", ".join(f"{r['key']}={len(r['items'])}" for r in rows))
    finally:
        _lock.release()


HOT_KEEP_DAYS = 400


def remember_hot(rows):
    """Lưu lần cuối mỗi phim còn nằm trong bảng xếp hạng nền tảng – "phim hot" khi dọn thư viện (libclean)."""
    hot = db.get_setting("chart_hot") or {}
    now = db.now()
    for r in rows:
        for it in r.get("items") or []:
            hot[f"{it['kind']}:{it['tmdb_id']}"] = now
    hot = {k: v for k, v in hot.items() if now - v < HOT_KEEP_DAYS * 86400}
    db.set_setting("chart_hot", hot)


def hot_keys(days=365):
    """{(kind, tmdb_id)} từng vào bảng xếp hạng nền tảng trong `days` ngày (kể cả bảng đang hiện)."""
    since = db.now() - days * 86400
    out = {tuple((k.split(":")[0], int(k.split(":")[1]))) for k, v in (db.get_setting("chart_hot") or {}).items() if v >= since}
    for r in (db.get_setting("platform_charts") or {}).get("rows") or []:
        out |= {(it["kind"], it["tmdb_id"]) for it in r.get("items") or []}
    return out


def maybe_refresh():
    """Gọi định kỳ từ scheduler: làm mới ở luồng nền khi dữ liệu cũ hơn REFRESH_SEC."""
    cur = db.get_setting("platform_charts") or {}
    if time.time() - (cur.get("updated") or 0) > REFRESH_SEC:
        threading.Thread(target=refresh, daemon=True, name="charts").start()
