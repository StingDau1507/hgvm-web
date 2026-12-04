# Chép từ bản cũ; khoá TMDB đọc từ Movie/.env (TMDB_API_KEY hoặc TMDB_TOKEN)
import urllib.request
import urllib.parse
import json
import time
import re

import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENV = os.environ.get("HGVM_ENV_FILE", os.path.join(_HERE, "..", "..", ".env"))


def _load_env(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


_env = _load_env(_ENV)
_KEY = os.environ.get("TMDB_API_KEY") or _env.get("TMDB_API_KEY") or ""
_TOK = os.environ.get("TMDB_TOKEN") or _env.get("TMDB_TOKEN") or ""
if not _KEY and re.fullmatch(r"[0-9a-fA-F]{32}", _TOK):  # dán khoá v3 vào TMDB_TOKEN
    _KEY, _TOK = _TOK, ""
TMDB_API_KEY = _KEY

def request_with_retry(url, retries=3, delay=2):
    """Gửi yêu cầu HTTP với cơ chế tự động thử lại nếu bị rớt mạng hoặc Reset Connection"""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json'
    }
    if _TOK and not _KEY:
        headers['Authorization'] = f"Bearer {_TOK}"
        url = url.replace("api_key=&", "").replace("?api_key=", "?").replace("&api_key=", "&")
    req = urllib.request.Request(url, headers=headers)

    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return json.loads(response.read().decode('utf-8'))
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(delay)
            else:
                raise e
    return None

def convert_imdb_to_tmdb(imdb_id):
    """Tự động tra cứu quy đổi mã IMDb (dạng tt1234567) sang TMDB ID tương ứng qua API TMDB Find"""
    if not imdb_id.startswith('tt'):
        imdb_id = f"tt{imdb_id}"

    url = f"https://api.themoviedb.org/3/find/{imdb_id}?api_key={TMDB_API_KEY}&external_source=imdb_id"
    try:
        data = request_with_retry(url, retries=3, delay=2)
        if data:
            movie_results = data.get('movie_results', [])
            if movie_results:
                return str(movie_results[0]['id']), "movie"
            tv_results = data.get('tv_results', [])
            if tv_results:
                return str(tv_results[0]['id']), "tv"
    except Exception as e:
        print(f"⚠️ Lỗi quy đổi mã IMDb {imdb_id} sang TMDB: {e}")
    return None, None

def auto_translate(text):
    """Tự động dịch Tiếng Anh -> Tiếng Việt có Lọc HTML Lỗi (Error 500 / 429)"""
    if not text or not text.strip():
        return ""
    
    text_clean = text[:2000].strip()
    
    # 1. Thử dùng deep-translator nếu đã cài trong container
    try:
        from deep_translator import GoogleTranslator
        time.sleep(1.0)
        translated = GoogleTranslator(source='auto', target='vi').translate(text_clean)
        if translated and "Error 500" not in translated and "<html" not in translated.lower():
            return translated.strip()
    except Exception:
        pass

    # 2. Sử dụng MyMemory API (Bọc lót chống HTML Error)
    try:
        time.sleep(1.0)
        encoded_text = urllib.parse.quote(text_clean)
        url = f"https://api.mymemory.translated.net/get?q={encoded_text}&langpair=en|vi"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=5) as response:
            res_data = json.loads(response.read().decode('utf-8'))
            translated_text = res_data.get("responseData", {}).get("translatedText", "")
            # MyMemory trả lỗi ngay trong translatedText (vd. "QUERY LENGTH LIMIT EXCEEDED" khi > 500 ký tự) -> kiểm tra responseStatus
            if (res_data.get("responseStatus") in (200, "200") and translated_text
                    and "MYMEMORY WARNING" not in translated_text.upper() and "LIMIT EXCEEDED" not in translated_text.upper()
                    and "Error 500" not in translated_text and "<html" not in translated_text.lower()):
                return translated_text.strip()
    except Exception:
        pass

    # KHÓA AN TOÀN: Nếu dịch lỗi hoặc dính HTML Error, giữ nguyên tên Tiếng Anh gốc
    return text

def fetch_movie_from_tmdb(tmdb_id, default_title="", media_type="movie"):
    """Tải siêu dữ liệu từ TMDB (Tách biệt hoàn toàn 3 tiêu đề: Việt, Anh, Gốc)"""

    # Bổ sung: Tự động phát hiện mã IMDb (tt...) và quy đổi sang TMDB ID thực tế
    if str(tmdb_id).startswith("tt") or "imdb" in str(tmdb_id).lower():
        raw_imdb = re.search(r'tt\d+', str(tmdb_id), re.IGNORECASE)
        if raw_imdb:
            imdb_code = raw_imdb.group(0).lower()
            real_tmdb_id, detected_type = convert_imdb_to_tmdb(imdb_code)
            if real_tmdb_id:
                print(f"🔄 Đã tự động quy đổi mã IMDb {imdb_code} -> TMDB ID: {real_tmdb_id}")
                tmdb_id = real_tmdb_id
                if detected_type:
                    media_type = detected_type
            else:
                # KHÓA AN TOÀN: Nếu quy đổi thất bại do đứt mạng, TRẢ VỀ NONE để tránh tạo nhãn sai dạng {tmdb-tt...}
                print(f"❌ Quy đổi IMDb {imdb_code} thất bại do sự cố mạng. Bỏ qua phim này đợt này.")
                return None

    path_segment = "movie" if media_type == "movie" else "tv"

    url_vi = f"https://api.themoviedb.org/3/{path_segment}/{tmdb_id}?api_key={TMDB_API_KEY}&language=vi-VN&append_to_response=credits"
    url_en = f"https://api.themoviedb.org/3/{path_segment}/{tmdb_id}?api_key={TMDB_API_KEY}&language=en-US&append_to_response=credits"

    data_vi = None
    data_en = None

    time.sleep(0.3) # Giảm trễ một chút để chạy nhanh hơn

    try:
        data_en = request_with_retry(url_en)
    except Exception as e:
        print(f"⚠️ Lỗi tải thông tin gốc từ TMDB ({path_segment}) cho ID {tmdb_id}: {e}")

    try:
        data_vi = request_with_retry(url_vi)
    except Exception:
        data_vi = None

    if not data_en and not data_vi:
        return None

    ref_data = data_vi if data_vi else data_en

    title_field = "title" if media_type == "movie" else "name"
    original_title_field = "original_title" if media_type == "movie" else "original_name"
    release_date_field = "release_date" if media_type == "movie" else "first_air_date"

    title_en = data_en.get(title_field) if data_en else default_title

    title_vi = ""
    # Phim gốc tiếng Việt: tên tiếng Việt CHÍNH LÀ tên gốc (vd. "Bố Già") – không được đem tên tiếng Anh đi dịch máy
    # (MyMemory dịch "Dad, I'm Sorry" thành "- Gì", "Sister Sister" thành "Tỷ tỷ,... tỷ tỷ...").
    is_vi_original = (data_vi or data_en or {}).get("original_language") == "vi"
    if data_vi and data_vi.get(title_field) and (is_vi_original or data_vi[title_field] != data_vi.get(original_title_field)):
        title_vi = data_vi[title_field]
    else:
        title_vi = auto_translate(title_en)

    original_title = data_en.get(original_title_field, "") if data_en else ref_data.get(original_title_field, "")
    if original_title.lower() == title_en.lower():
        original_title = ""

    overview = ""
    if data_vi and data_vi.get("overview"):
        overview = data_vi["overview"]
    elif data_en and data_en.get("overview"):
        overview = auto_translate(data_en["overview"])
    else:
        overview = "Chưa có tóm tắt nội dung."

    original_lang = ref_data.get("original_language", "en")
    is_asian = original_lang in ['ko', 'zh', 'ja', 'th', 'vi']

    country_code = ""
    if media_type == "tv":
        origin_countries = ref_data.get("origin_country", [])
        if origin_countries:
            country_code = origin_countries[0]
    else:
        prod_countries = ref_data.get("production_countries", [])
        if prod_countries:
            country_code = prod_countries[0].get("iso_3166_1", "")
        elif ref_data.get("origin_country"):
            country_code = ref_data.get("origin_country")[0]

    credits_data = data_en.get('credits', {}) if data_en and 'credits' in data_en else (data_vi.get('credits', {}) if data_vi else {})
    cast_list = credits_data.get('cast', [])
    crew_list = credits_data.get('crew', [])

    actors = []
    for actor in cast_list[:12]:
        actors.append({
            "name": actor.get("name", ""),
            "character": actor.get("character", ""),
            "profile": actor.get("profile_path")
        })
    cast_str = json.dumps(actors, ensure_ascii=False)

    directors = []
    if media_type == "tv":
        creators = ref_data.get("created_by", [])
        for c in creators:
            directors.append({
                "name": c.get("name", ""),
                "job": "Creator",
                "profile": c.get("profile_path")
            })
    else:
        for member in crew_list:
            if member.get('job') == 'Director':
                directors.append({
                    "name": member.get("name", ""),
                    "job": "Director",
                    "profile": member.get("profile_path")
                })
    director_str = json.dumps(directors, ensure_ascii=False)

    return {
        "tmdb_id": str(tmdb_id),
        "title_en": title_en,
        "title_vi": title_vi,
        "original_title": original_title,
        "is_asian": is_asian,
        "country": country_code,
        "director": director_str,
        "cast": cast_str,
        "year": ref_data.get(release_date_field, "")[:4],
        "runtime": ref_data.get("runtime", 0) if media_type == "movie" else 0,
        "genres": [g["name"] for g in ref_data.get("genres", [])],
        "rating": ref_data.get("vote_average", 0.0),
        "overview": overview,
        "poster_path": ref_data.get("poster_path"),
        "backdrop_path": ref_data.get("backdrop_path"),
        "media_type": media_type
    }
