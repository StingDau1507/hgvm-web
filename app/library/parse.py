"""Phân tích tên thư mục / file theo quy ước trên NAS (và cả tên lộn xộn chưa chuẩn hoá)."""
import re

VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".ts", ".avi", ".mov", ".flv", ".webm", ".wmv", ".mpg", ".mpeg")
SUB_EXTS = (".vtt", ".srt", ".ass", ".ssa")
SKIP_DIRS = {"locked", "dxl", ".git", "@eadir", "#recycle", ".trash", "extras", "sample", "samples", "featurettes"}

RE_TMDB = re.compile(r"\{tmdb-([a-zA-Z0-9_-]+)\}", re.I)
RE_YEAR_PAREN = re.compile(r"\((\d{4})\)")
RE_YEAR = re.compile(r"(?<!\d)(19[2-9]\d|20[0-4]\d)(?!\d)")
RE_PART = re.compile(r"^part[-_ ]?\d+$", re.I)
RE_SE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,4})(?!\d)", re.I)
RE_X = re.compile(r"(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)", re.I)
RE_EP = re.compile(r"(?<![a-z])(?:ep?|episode|t[aậ]p)[ ._-]*(\d{1,4})(?!\d)", re.I)
RE_RES = re.compile(r"(?<!\d)(2160|1440|1080|720|576|480)[pi]\b", re.I)
RE_4K = re.compile(r"\b(4k|uhd)\b", re.I)
RE_SOURCE = re.compile(r"\b(web-?dl|webrip|bluray|blu-ray|bdrip|brrip|remux|hdtv|dvdrip|hdrip|cam)\b", re.I)
RE_BRACES = re.compile(r"\{([^}]*)\}")
RE_BRACKET_TITLE = re.compile(r"^\[([^\]]+)\]")
RE_LANG_SUB = re.compile(r"\.([a-z]{2,3}(?:-[a-z]{2})?)(?:\.(forced|sdh|cc))?\.(vtt|srt|ass|ssa)$", re.I)

LANG_NAMES = {"vi": "Tiếng Việt", "vie": "Tiếng Việt", "en": "English", "eng": "English", "ko": "한국어", "kor": "한국어",
              "zh": "中文", "chi": "中文", "zho": "中文", "ja": "日本語", "jpn": "日本語", "th": "ไทย", "tha": "ไทย",
              "fr": "Français", "fre": "Français", "fra": "Français", "es": "Español", "spa": "Español",
              "id": "Bahasa Indonesia", "ind": "Bahasa Indonesia", "ms": "Bahasa Melayu", "may": "Bahasa Melayu", "msa": "Bahasa Melayu",
              "yue": "粵語", "hi": "हिन्दी", "hin": "हिन्दी", "de": "Deutsch", "ger": "Deutsch", "deu": "Deutsch",
              "it": "Italiano", "ita": "Italiano", "pt": "Português", "por": "Português", "ru": "Русский", "rus": "Русский",
              "tl": "Filipino", "fil": "Filipino", "tgl": "Filipino", "tr": "Türkçe", "tur": "Türkçe", "ar": "العربية", "ara": "العربية",
              "und": "Không rõ"}


def is_part_dir(name):
    return bool(RE_PART.match(name))


def is_video(name):
    n = name.lower()
    return n.endswith(VIDEO_EXTS) and not n.startswith(("._", "_temp_")) and ".sample." not in n


def is_sub(name):
    return name.lower().endswith(SUB_EXTS)


def parse_folder(name):
    """'Dune Part Two (2024) {tmdb-693134}' -> dict(ext_id, title, year)"""
    m = RE_TMDB.search(name)
    ext_id = m.group(1).strip() if m else None
    rest = RE_TMDB.sub("", name).strip()
    year = None
    ym = RE_YEAR_PAREN.search(rest)
    if ym:
        year = int(ym.group(1))
        title = rest[:ym.start()].strip()
    else:
        ym = None
        for ym in RE_YEAR.finditer(rest):
            pass
        if ym and ym.start() > 0:
            year = int(ym.group(1))
            title = rest[:ym.start()]
        else:
            title = rest
    title = re.sub(r"[._]+", " ", title)
    title = re.sub(r"\s*[\[(].*$", "", title).strip(" -")
    return {"ext_id": ext_id, "title": title or name, "year": year}


def quality_of(name):
    """(độ phân giải, nguồn). Ưu tiên quy ước NAS "{1080p} {WEB-DL}", sau đó đoán từ tên."""
    res = src = None
    for b in (x.strip() for x in RE_BRACES.findall(name)):
        if not b or b.lower().startswith("tmdb"):
            continue
        if re.fullmatch(r"\d{3,4}[pi]", b, re.I):
            res = res or b.lower()
        elif re.fullmatch(r"4k|uhd", b, re.I):
            res = res or "2160p"
        else:
            src = src or b
    if not res:
        m = RE_RES.search(name)
        res = (m.group(1) + "p") if m else ("2160p" if RE_4K.search(name) else None)
    if not src:
        s = RE_SOURCE.search(name)
        if s:
            src = s.group(1).upper().replace("WEBDL", "WEB-DL").replace("BLU-RAY", "BLURAY")
    return res, src


def parse_episode(filename):
    """Trả về (season, episode) hoặc (None, None). Bỏ qua phần trong ngoặc để không bắt nhầm năm/độ phân giải."""
    clean = re.sub(r"\{[^}]*\}|\([^)]*\)", " ", filename)
    clean = re.sub(r"^\[[^\]]*\]", " ", clean)  # bỏ [Tên Việt] ở đầu
    m = RE_SE.search(clean)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = RE_X.search(clean)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = RE_EP.search(clean)
    if m:
        return None, int(m.group(1))
    # tên chỉ là số: "05.mkv", "Tập 05"
    stem = re.sub(r"\.[^.]+$", "", clean).strip(" -._")
    if re.fullmatch(r"\d{1,3}", stem):
        return None, int(stem)
    return None, None


def bracket_title(filename):
    m = RE_BRACKET_TITLE.match(filename)
    return m.group(1).strip() if m else None


def sub_lang(sub_name):
    """Ngôn ngữ phụ đề từ hậu tố: 'phim.vi.srt' -> ('vi', False). Không có hậu tố: coi là tiếng Việt."""
    m = RE_LANG_SUB.search(sub_name)
    if m:
        lang = m.group(1).lower()
        if lang in LANG_NAMES:
            return lang, bool(m.group(2))
    return "vi", False


def lang_label(code):
    return LANG_NAMES.get((code or "und").lower(), (code or "").upper() or "Không rõ")
