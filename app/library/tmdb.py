"""Client TMDB tối giản, có cache trên đĩa. Ưu tiên tiếng Việt, thiếu thì lấy tiếng Anh."""
import hashlib
import json
import os
import re
import threading
import time

import requests

from .. import config, db

API = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/"
_lock = threading.Lock()
_last = [0.0]


class TmdbError(Exception):
    pass


def credentials():
    key = db.get_setting("tmdb_api_key") or config.settings.tmdb_api_key
    tok = db.get_setting("tmdb_token") or config.settings.tmdb_token
    # Người dùng hay dán "API Key" v3 (32 ký tự hex) vào TMDB_TOKEN – v3 phải gửi bằng ?api_key=, không phải Bearer
    if tok and re.fullmatch(r"[0-9a-fA-F]{32}", tok.strip()):
        key, tok = key or tok.strip(), None
    return key, tok


def enabled():
    k, t = credentials()
    return bool(k or t)


def _cache_path(url):
    d = os.path.join(config.settings.cache_dir, "tmdb")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, hashlib.sha1(url.encode()).hexdigest() + ".json")


def get(path, params=None, max_age=7 * 86400, cache=True):
    key, tok = credentials()
    if not key and not tok:
        raise TmdbError("Chưa cấu hình TMDB API key")
    params = dict(params or {})
    url_id = path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
    cp = _cache_path(url_id)
    if cache and os.path.exists(cp) and time.time() - os.path.getmtime(cp) < max_age:
        with open(cp, encoding="utf-8") as f:
            return json.load(f)
    headers = {"Accept": "application/json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    else:
        params["api_key"] = key
    with _lock:  # tối đa ~4 request/giây
        wait = 0.25 - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    for attempt in range(3):
        try:
            r = requests.get(API + path, params=params, headers=headers, timeout=10)
        except requests.RequestException as e:
            if attempt == 2:
                raise TmdbError(f"Không kết nối được TMDB: {e}")
            time.sleep(1 + attempt)
            continue
        if r.status_code == 429 or r.status_code >= 500:  # quá tải / lỗi tạm thời phía TMDB -> thử lại
            if attempt == 2 and r.status_code >= 500:
                raise TmdbError(f"Không kết nối được TMDB: lỗi {r.status_code}")
            time.sleep(2 + attempt * 2)
            continue
        if r.status_code == 404:
            raise TmdbError("Không tìm thấy trên TMDB")
        if r.status_code in (401, 403):
            raise TmdbError("TMDB từ chối API key")
        if r.status_code >= 400:
            raise TmdbError(f"TMDB lỗi {r.status_code}")
        data = r.json()
        if cache:
            with open(cp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        return data
    raise TmdbError("TMDB quá tải, thử lại sau")


def _overview_any_language(t, tmdb_id, original_language):
    """TMDB không có tóm tắt tiếng Việt lẫn tiếng Anh (hay gặp ở phim TVB/Hoa ngữ/Hàn cũ): lấy bản của ngôn ngữ khác,
    ưu tiên ngôn ngữ gốc của phim. Bộ dịch Ollama (translate.py) sẽ tự dịch đoạn này sang tiếng Việt."""
    try:
        trs = get(f"/{t}/{tmdb_id}/translations").get("translations") or []
    except TmdbError:
        return None
    best = None
    for tr in trs:
        ov = ((tr.get("data") or {}).get("overview") or "").strip()
        if not ov:
            continue
        key = (tr.get("iso_639_1") == original_language, len(ov))
        if best is None or key > best[0]:
            best = (key, ov)
    return best[1] if best else None


def details(kind, tmdb_id):
    """Trả về metadata đã chuẩn hoá cho titles."""
    lang = config.settings.tmdb_language
    t = "movie" if kind == "movie" else "tv"
    extra = "credits,videos,images,release_dates" if t == "movie" else "aggregate_credits,videos,images,content_ratings"
    d = get(f"/{t}/{tmdb_id}", {"language": lang, "append_to_response": extra,
                                 "include_image_language": "vi,en,null", "include_video_language": "vi,en,null"})
    en = None
    if not d.get("overview") or not (d.get("title") or d.get("name")):
        try:
            en = get(f"/{t}/{tmdb_id}", {"language": "en-US"})
        except TmdbError:
            en = {}
    en = en or {}
    title_vi = d.get("title") or d.get("name")
    out = {
        "tmdb_id": d.get("id"),
        "title_vi": title_vi,
        "title_en": en.get("title") or en.get("name") or (d.get("original_title") or d.get("original_name") if (d.get("original_language") == "en") else None),
        "original_title": d.get("original_title") or d.get("original_name"),
        "overview": d.get("overview") or en.get("overview") or _overview_any_language(t, tmdb_id, d.get("original_language")),
        "tagline": d.get("tagline"),
        "genres": [g["name"] for g in d.get("genres", [])],
        "rating": d.get("vote_average"),
        "vote_count": d.get("vote_count"),
        "runtime": d.get("runtime") or (d.get("episode_run_time") or [None])[0],
        "poster_path": d.get("poster_path"),
        "backdrop_path": d.get("backdrop_path"),
        "collection": (d.get("belongs_to_collection") or {}).get("name"),
    }
    date = d.get("release_date") or d.get("first_air_date") or ""
    out["year"] = int(date[:4]) if date[:4].isdigit() else None
    out["release_date"] = date[:10] if len(date) >= 10 else None
    out["countries"] = [c.get("iso_3166_1") for c in d.get("production_countries", [])] or d.get("origin_country") or []
    if t == "movie":
        crew = (d.get("credits") or {}).get("crew", [])
        out["directors"] = [c["name"] for c in crew if c.get("job") == "Director"][:3]
        cast = (d.get("credits") or {}).get("cast", [])
        rd = (d.get("release_dates") or {}).get("results", [])
        cert = None
        for cc in ("VN", "US"):
            for r in rd:
                if r.get("iso_3166_1") == cc:
                    cert = next((x.get("certification") for x in r.get("release_dates", []) if x.get("certification")), None)
                    if cert:
                        break
            if cert:
                break
        out["content_rating"] = cert
    else:
        out["directors"] = [c["name"] for c in d.get("created_by", [])][:3]
        cast = (d.get("aggregate_credits") or {}).get("cast", [])
        cr = (d.get("content_ratings") or {}).get("results", [])
        out["content_rating"] = next((r.get("rating") for r in cr if r.get("iso_3166_1") in ("VN", "US")), None)
        out["seasons"] = [{"number": s.get("season_number"), "name": s.get("name"), "overview": s.get("overview"),
                           "poster_path": s.get("poster_path"), "air_date": s.get("air_date")}
                          for s in d.get("seasons", [])]
    out["cast"] = [{"name": c.get("name"), "character": c.get("character") or (c.get("roles") or [{}])[0].get("character"),
                    "profile": c.get("profile_path")} for c in cast[:15]]
    vids = (d.get("videos") or {}).get("results", [])
    tr = next((v for v in vids if v.get("site") == "YouTube" and v.get("type") == "Trailer"), None) or \
        next((v for v in vids if v.get("site") == "YouTube"), None)
    out["trailer_key"] = tr.get("key") if tr else None
    logos = (d.get("images") or {}).get("logos", [])
    logo = next((l for l in logos if l.get("iso_639_1") == "vi"), None) or next((l for l in logos if l.get("iso_639_1") == "en"), None) \
        or (logos[0] if logos else None)
    out["logo_path"] = logo.get("file_path") if logo else None
    return out


def season(tmdb_id, number):
    d = get(f"/tv/{tmdb_id}/season/{number}", {"language": config.settings.tmdb_language})
    return [{"episode": e.get("episode_number"), "name": e.get("name"), "overview": e.get("overview"),
             "still_path": e.get("still_path"), "air_date": e.get("air_date"), "runtime": e.get("runtime")}
            for e in d.get("episodes", [])]


def search(kind, query, year=None):
    t = "movie" if kind == "movie" else "tv"
    params = {"query": query, "language": config.settings.tmdb_language, "include_adult": "false"}
    if year:
        params["primary_release_year" if t == "movie" else "first_air_date_year"] = year
    d = get(f"/search/{t}", params, max_age=86400)
    out = []
    for r in d.get("results", [])[:10]:
        date = r.get("release_date") or r.get("first_air_date") or ""
        out.append({"tmdb_id": r.get("id"), "title": r.get("title") or r.get("name"),
                    "original_title": r.get("original_title") or r.get("original_name"),
                    "year": int(date[:4]) if date[:4].isdigit() else None, "overview": r.get("overview"),
                    "poster_url": IMG + "w185" + r["poster_path"] if r.get("poster_path") else None,
                    "popularity": r.get("popularity")})
    return out


def download_image(path, size="original", timeout=20):
    """Tải ảnh TMDB. None nếu ảnh không tồn tại; TmdbError("Không kết nối được ...") nếu lỗi mạng sau 3 lần thử."""
    if not path:
        return None
    for attempt in range(3):
        try:
            r = requests.get(IMG + size + path, timeout=timeout)
        except requests.RequestException as e:
            if attempt == 2:
                raise TmdbError(f"Không kết nối được ảnh TMDB: {e}") from e
            time.sleep(2 + attempt * 3)
            continue
        if r.status_code >= 500 or r.status_code == 429:
            if attempt == 2:
                raise TmdbError(f"Không kết nối được ảnh TMDB: lỗi {r.status_code}")
            time.sleep(2 + attempt * 3)
            continue
        return r.content if r.status_code == 200 else None
