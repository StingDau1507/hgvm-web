"""Tải phim từ AIOStreams về thư viện (KHÔNG phát thẳng): nguồn AIOStreams đi đúng đường của nguồn cloud –
tải về Download-new (dịch vụ trên host), auto_import chuẩn hoá, quét thư viện rồi mới hiện trên web.

- Chỉ dùng khi 5 nguồn cloud không có phim (Khám phá -> "Tìm nguồn khác", hoặc tự động cho yêu cầu thành viên).
- Chọn bản: thuyết minh > Vietsub (trong file/dính sẵn) /phụ đề Việt rời > không có; cùng bậc thì bản hợp hệ thống hơn
  (H.264 8-bit, SDR, 1080p, nhẹ). Bỏ ISO/3D/Dolby Vision thuần/bản quá nặng/chưa sẵn sàng trên debrid.
  Bản không có tiếng Việt: lấy kèm phụ đề Việt từ resource subtitles của AIOStreams (nếu có) làm phụ đề rời.
- Nguồn debrid (HTTP) tải bằng curl (tiếp tục được khi đứt); nguồn kkphim (HLS .m3u8) ghép bằng ffmpeg -c copy.
- URL nguồn (có thể chứa khoá debrid) chỉ nằm trong DB + file hàng đợi nội bộ data/import/fetch; không trả cho trình duyệt.
"""
import json
import logging
import os
import re
import threading
import time
from urllib.parse import unquote, urlsplit

from .. import aio, db
from . import cloud, tmdb

log = logging.getLogger("hgvm.aio_fetch")

SOURCE = "AIO"
VIDEO_EXT = (".mkv", ".mp4", ".m4v", ".ts", ".avi", ".mov")  # phải nằm trong FILE_EXTS của runner
MAX_MOVIE = 40e9        # bản phim lẻ nặng hơn: bỏ
MAX_EPISODE = 10e9
MEMBER_MAX_ACTIVE = 3   # mỗi thành viên tối đa 3 việc tải AIOStreams cùng lúc
MAX_EPISODES = 150
RE_FLAGS_AUDIO = re.compile(r"🗣️?([^📝\n]*)")
RE_FLAGS_SUB = re.compile(r"📝([^\n]*)")
RE_TM = re.compile(r"thuy[eế]t[ ._-]*minh|l[oồ]ng[ ._-]*ti[eế]ng|(?<![a-z])TM(?![a-z])|(?<![a-z])vie[ ._-]?dub", re.I)
RE_PD = re.compile(r"ph[uụ][ ._-]*đ[eề]|vietsub|sub[ ._-]?vi[eệ]t|(?<![a-z])vie[ ._-]?subs?(?![a-z])|vietnamese", re.I)
RE_VIDEO = re.compile(r"📺([^\n🎞️🎧]*)")
RE_CODEC = re.compile(r"🎞️?\s*([A-Za-z0-9.+-]+)")
RE_AUDIO = re.compile(r"🎧([^\n🔊🗣️]*)")

# Bậc tiếng Việt (ưu tiên tuyệt đối): thuyết minh/lồng tiếng > Vietsub (trong file, dính sẵn kiểu kkphim, hoặc phụ đề Việt
# rời từ addon) > không có. Trong cùng bậc mới xét độ hợp với hệ thống.
VI_TM, VI_SUB, VI_NONE = 3, 2, 0


# ---------- đọc đặc điểm + chấm điểm ----------
def features(pub, priv):
    text = f"{pub['name']}\n{pub['description']}"
    desc = pub["description"]
    fn = priv.get("filename") or ""
    url = priv.get("url") or ""
    path = unquote(urlsplit(url).path).lower()
    hls = path.endswith(".m3u8") or "📺 Live" in text
    res, src, codec, audio, _vi_name, _ = cloud._tags(fn + " " + desc.replace("\n", " "))
    if not res:
        res = 2160 if re.search(r"4K|UHD", pub["name"]) else 1080 if "FHD" in pub["name"] else \
            720 if re.search(r"\bHD\b", pub["name"]) else 480 if re.search(r"\bSD\b|Low Quality", pub["name"]) else None
    m = RE_CODEC.search(desc)
    if m:
        c = m.group(1).upper()
        codec = "H.264" if c in ("AVC", "H264", "H.264", "X264") else "HEVC" if c in ("HEVC", "H265", "H.265", "X265") else \
            "AV1" if c == "AV1" else "VP9" if c == "VP9" else codec
    vline = " ".join(RE_VIDEO.findall(desc)) + " " + cloud.norm(fn)
    vl = vline.lower()
    dv = bool(re.search(r"\bdv\b|dovi|dolby[ .]?vision", vl))
    hdr10 = bool(re.search(r"\bhdr(10)?\+?\b|hybrid", vl))
    sdr = bool(re.search(r"\bsdr\b", vl))
    bit10 = bool(re.search(r"10 ?bit|hi10", vl))
    am = RE_AUDIO.search(desc)
    alist = ((am.group(1) if am else "") + " " + (audio or "")).lower()
    a = RE_FLAGS_AUDIO.search(desc)
    sb = RE_FLAGS_SUB.search(desc)
    kk = "kkphim" in text.lower() or "ophim" in text.lower()
    # kkphim/ophim (yastream) luôn gắn 🗣️ 🇻🇳 cho mọi bản -> chỉ tin chữ "Thuyết Minh/Lồng Tiếng" trong tên; còn lại là Vietsub dính sẵn
    vi_flag = bool(a and "🇻🇳" in a.group(1))
    vi_audio = bool(RE_TM.search(fn) or (kk and RE_TM.search(text)) or (vi_flag and not kk))
    vi_sub = not vi_audio and bool((sb and "🇻🇳" in sb.group(1)) or RE_PD.search(fn) or (kk and (RE_PD.search(text) or vi_flag)))
    ready = False if re.search(r"Not Ready|❌", text) else True if re.search(r"⚡\s*Ready|Ready \(", text) else None
    ext = os.path.splitext(fn.lower())[1] if fn else os.path.splitext(path)[1]
    return {"res": res, "src": src, "codec": codec, "hdr": (hdr10 or dv) and not sdr, "dv_only": dv and not hdr10 and not sdr,
            "bit10": bit10, "lossless": bool(re.search(r"truehd|dts-?hd|dts ?ma|\bflac\b|lpcm", alist)), "aac": "aac" in alist,
            "hls": hls, "vi_audio": vi_audio, "vi_sub": vi_sub, "vi_side": False,
            "ready": ready, "size": priv.get("size") or pub.get("size"), "iso": ext in (".iso", ".img") or " ISO" in fn.upper(),
            "is3d": bool(re.search(r"\b3D\b|\bH?SBS\b|half[ .-]?ou", fn + " " + desc, re.I)),
            "ext": ext, "kk": kk, "fn": bool(fn), "remux": src == "REMUX" or "remux" in text.lower()}


def vi_tier(f):
    # Vietsub trong file/dính sẵn và phụ đề Việt rời cùng một bậc; phụ đề rời bị trừ điểm ở score() (có thể lệch thời gian)
    return VI_TM if f["vi_audio"] else VI_SUB if (f["vi_sub"] or f["vi_side"]) else VI_NONE


def fit(f, kind):
    """Độ hợp với hệ thống phát (cao = đỡ chuyển mã, đỡ tốn ổ): H.264 8-bit được chép thẳng (remux) mọi thiết bị;
    HEVC chỉ chép khi trình duyệt hỗ trợ; HDR phải tone-map; AV1/VP9/H.264 10-bit luôn phải chuyển mã."""
    s = {1080: 20, 720: 12, 2160: 6, 480: -10}.get(f["res"], 12 if f["hls"] else 0)
    if f["codec"] == "H.264":
        s += -10 if f["bit10"] else 20
    elif f["codec"] == "HEVC":
        s += 6 if f["bit10"] else 10
    elif f["codec"] in ("AV1", "VP9"):
        s -= 10
    elif f["hls"]:
        s += 15  # kkphim: H.264 + AAC
    s -= 8 if f["hdr"] else 0
    s += 3 if f["aac"] else -3 if f["lossless"] else 0
    s -= 5 if f["ext"] in (".ts", ".avi") else 0
    s -= 20 if f["remux"] else 0
    s += 4 if f["ready"] else 0
    if f["size"]:
        gb = f["size"] / 1e9
        if kind == "movie":
            s -= 10 if gb < 0.7 else 0  # bản quá nhẹ thường xấu
            s -= max(0.0, gb - 12)       # cùng chất lượng: ưu tiên bản nhẹ (đỡ tốn ổ)
        else:
            s -= max(0.0, gb - 3) * 2
    return s


def score(f, kind, pub):
    """(điểm, lý do loại) – điểm = bậc tiếng Việt × 100 + độ hợp hệ thống (luôn trong khoảng ±60)."""
    if pub["kind"] != "http":
        return None, pub.get("reason") or "Kiểu nguồn không tải được"
    if f["iso"]:
        return None, "File ISO đĩa – không dùng"
    if f["is3d"]:
        return None, "Bản 3D – không dùng"
    if f["dv_only"]:
        return None, "Dolby Vision không kèm HDR10/SDR – hệ thống không hiển thị đúng màu"
    if f["ready"] is False:
        return None, "Chưa có sẵn trên debrid (Not Ready)"
    if not f["hls"] and not f["fn"] and not f["size"]:
        return None, "Không rõ file (không tên, không dung lượng) – có thể là video giữ chỗ"
    lim = MAX_MOVIE if kind == "movie" else MAX_EPISODE
    if f["size"] and f["size"] > lim:
        return None, f"Quá nặng ({f['size'] / 1e9:.0f} GB)"
    if not f["hls"] and f["ext"] and f["ext"] not in VIDEO_EXT:
        return None, f"Định dạng {f['ext']} không dùng"
    side = -15 if f["vi_side"] and not f["vi_sub"] else 0
    return vi_tier(f) * 100 + max(-60.0, min(60.0, fit(f, kind) + side)), None


def label(f):
    parts = [f"{f['res']}p" if f["res"] else ("HLS" if f["hls"] else "?"), f["src"],
             (f["codec"] + (" 10-bit" if f["bit10"] else "")) if f["codec"] else None, "HDR" if f["hdr"] else None,
             f"{f['size'] / 1e9:.1f} GB" if f["size"] else None,
             "Thuyết minh" if f["vi_audio"] else "Vietsub" if f["vi_sub"] else "Phụ đề Việt rời" if f["vi_side"] else None,
             "Sẵn sàng" if f["ready"] else None]
    return " · ".join(p for p in parts if p)


def side_vi(res):
    """Addon có phụ đề Việt rời cho phim này không (resource subtitles; hỏi một lần theo nguồn đầu tiên)."""
    for pub in res.get("streams") or []:
        e = aio._streams.get(pub["id"])
        if e and pub["kind"] == "http":
            try:
                return any((x.get("lang") or "").lower() in ("vie", "vi", "vietnamese") for x in aio.addon_subtitles(e))
            except Exception:  # noqa
                return False
    return False


def ranked(res, kind, side=None):
    """Danh sách nguồn đã chấm (giữ token để tải), tốt nhất trước. Trả (dùng được, bị loại).
    side: addon có phụ đề Việt rời (None = tự hỏi khi không bản nào có tiếng Việt)."""
    good, bad = [], []
    rows = []
    for i, pub in enumerate(res.get("streams") or []):
        e = aio._streams.get(pub["id"]) or {}
        rows.append((i, pub, features(pub, e)))
    if side is None and kind == "movie" and not any(f["vi_audio"] or f["vi_sub"] for _, _, f in rows):
        side = side_vi(res)
    for i, pub, f in rows:
        f["vi_side"] = bool(side) and kind == "movie" and not (f["vi_audio"] or f["vi_sub"])
        sc, why = score(f, kind, pub)
        item = {"id": pub["id"], "name": pub["name"], "description": pub["description"], "label": label(f), "score": sc,
                "why": why, "vi_audio": f["vi_audio"], "vi_sub": f["vi_sub"], "vi_side": f["vi_side"], "tier": vi_tier(f),
                "ready": f["ready"], "size": f["size"], "res": f["res"], "hls": f["hls"], "order": i}
        (bad if sc is None else good).append(item)
    good.sort(key=lambda x: (-x["score"], x["order"]))
    return good, bad


# ---------- tìm nguồn cho phim chưa có ----------
def _fake_title(kind, tmdb_id):
    return {"id": f"x-{kind}-{tmdb_id}", "kind": kind, "tmdb_id": tmdb_id, "imdb_id": None}


def seasons(tmdb_id):
    d = tmdb.get(f"/tv/{tmdb_id}", {"language": "en-US"}, max_age=86400)
    today = time.strftime("%Y-%m-%d")
    out = []
    for s in d.get("seasons") or []:
        n = s.get("season_number") or 0
        if n > 0 and s.get("episode_count") and (not s.get("air_date") or s["air_date"] <= today):
            out.append({"season": n, "episodes": s["episode_count"], "name": s.get("name")})
    return out


def episodes(tmdb_id, season):
    d = tmdb.get(f"/tv/{tmdb_id}/season/{season}", {"language": "en-US"}, max_age=86400)
    today = time.strftime("%Y-%m-%d")
    return [e["episode_number"] for e in d.get("episodes") or []
            if e.get("episode_number") and (not e.get("air_date") or e["air_date"] <= today)]


def lookup(user_id, kind, tmdb_id, season=None):
    """Nguồn AIOStreams cho một phim chưa có (phim bộ: xem nguồn tập 1 của phần đã chọn)."""
    t = _fake_title(kind, tmdb_id)
    ep = None
    out = {"kind": kind}
    if kind == "tv":
        ss = seasons(tmdb_id)
        out["seasons"] = ss
        if not ss:
            return {**out, "state": "none", "message": "Phim bộ chưa có tập nào phát sóng", "streams": [], "rejected": 0}
        season = int(season or ss[0]["season"])
        ep = {"id": None, "season": season, "episode": 1}
        out["season"] = season
    res = aio.find_streams(user_id, t, ep)
    good, bad = ranked(res, kind)
    return {**out, "state": res["state"] if good or res["state"] != "ok" else "none",
            "message": res.get("message") if res["state"] != "ok" else (None if good else "Có nguồn nhưng không bản nào hợp để tải ("
                                                                         + "; ".join(sorted({b['why'] for b in bad})[:3]) + ")"),
            "streams": good[:25], "rejected": len(bad), "video_id": res.get("video_id")}


# ---------- tạo việc tải ----------
def _safe_name(s, ext):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", s or "").strip(" .")
    s = re.sub(r"\s+", " ", s)[:150] or "video"
    if not s.lower().endswith(VIDEO_EXT):
        s += ext
    return s


def _vi_sub(e, d_dir, base):
    """Phụ đề Việt từ resource subtitles của addon -> file VTT trong vùng hàng đợi (runner chép kèm video)."""
    try:
        subs = aio.addon_subtitles(e)
    except Exception:  # noqa
        return None
    for x in subs:
        if (x.get("lang") or "").lower() in ("vie", "vi", "vietnamese"):
            try:
                path = aio.sub_vtt(x["url"])
            except Exception as ex:  # noqa
                log.info("phụ đề Việt AIOStreams lỗi: %s", aio._scrub(ex))
                continue
            os.makedirs(d_dir, exist_ok=True)
            name = os.path.splitext(base)[0] + ".vi.vtt"
            with open(path, encoding="utf-8") as src, open(os.path.join(d_dir, name), "w", encoding="utf-8") as dst:
                dst.write(src.read())
            return name
    return None


def _file_entry(tok, kind, info, ep_code=None):
    e = aio._streams[tok]
    f = features({"name": e["name"], "description": e.get("description", ""), "size": e.get("size")}, e)
    ext = ".mkv" if f["hls"] else (f["ext"] if f["ext"] in VIDEO_EXT else ".mkv")
    base = e.get("filename") or ""
    if f["hls"] or not base:  # kkphim: tên kiểu "Cô Bé Coraline | Thuyết Minh 2009-kkphim" -> tên tiếng Anh + nhãn rõ ràng
        base = f"{info.get('title_en') or 'Video'} ({info.get('year') or ''})" + (f" {ep_code}" if ep_code else "") + \
            (" ViE TM" if f["vi_audio"] else " Vietsub" if f["vi_sub"] else "")
    name = _safe_name(base if not ep_code or ep_code in base.upper() else f"{ep_code} - {base}", ext)
    # độ dài tối thiểu runner kiểm tra sau khi tải (bắt video giữ chỗ/file cụt): phim lẻ 60% thời lượng TMDB (≥ 20 phút),
    # tập phim 40% (≥ 3 phút)
    rt = (info.get("runtime") or 0) * 60
    min_dur = int(max(180, rt * 0.4)) if ep_code else int(max(1200, rt * 0.6))
    return {"rel": name, "size": e.get("size") or 0, "ep": ep_code, "url": e["url"], "hls": bool(f["hls"]), "min_dur": min_dur,
            "headers": e.get("headers") or {}, "vi": "tm" if f["vi_audio"] else "sub" if f["vi_sub"] else None}, e, f


def _active_for(user):
    return db.q1("""SELECT COUNT(*) FROM fetch_jobs WHERE source=? AND by_user=? AND status IN ('preparing','queued','copying','importing')""",
                 (SOURCE, user))[0]


def create_job(kind, tmdb_id, tok, by, auto=False, season=None):
    """Tạo việc tải từ một nguồn đã chọn. Phim bộ: chọn nguồn từng tập ở luồng nền (giữ cùng nhóm phát hành khi được)."""
    key = f"{kind}:{tmdb_id}"
    if cloud.active_job(key):
        raise ValueError("Phim này đang được tải")
    if db.q1("SELECT 1 FROM titles WHERE kind=? AND tmdb_id=? AND status='active'", (kind, tmdb_id)) and kind == "movie":
        raise ValueError("Phim đã có trong thư viện")
    e0 = aio._streams.get(tok)
    if not e0 or e0.get("title_id") != f"x-{kind}-{tmdb_id}":
        raise ValueError("Danh sách nguồn đã cũ – tìm lại nguồn")
    info = cloud.tmdb_info(kind, tmdb_id)
    cat = cloud.guess_category(kind, info)
    if kind == "movie":
        entry, e, f = _file_entry(tok, kind, info)
        files = [entry]
        quality = label(f)
        return _insert(kind, tmdb_id, info, cat, files, quality, by, auto, e, extra_vi=not (f["vi_audio"] or f["vi_sub"]))
    # phim bộ: dựng danh sách tập ở luồng nền
    jid = _insert(kind, tmdb_id, info, cat, [], "đang chọn nguồn từng tập…", by, auto, None, status="preparing")
    threading.Thread(target=_build_tv, args=(jid, kind, tmdb_id, info, e0, season), daemon=True, name="aio-tv").start()
    return jid


def _insert(kind, tmdb_id, info, cat, files, quality, by, auto, e, extra_vi=False, status="queued"):
    now = db.now()
    jid = db.x("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,title,year,source,rel,category,dest_name,files,quality,auto,by_user,
                  bytes_total,backlog,upgrade,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?,?)""",
               (f"{kind}:{tmdb_id}", kind, tmdb_id, info.get("title_en"), info.get("year"), SOURCE,
                (e or {}).get("vid") or f"tmdb:{tmdb_id}", cat, cloud.dest_name(info, tmdb_id), json.dumps(files, ensure_ascii=False),
                quality, int(auto), by, sum(x.get("size") or 0 for x in files), status, now, now)).lastrowid
    if extra_vi and e and files:
        name = _vi_sub(e, os.path.join(cloud.fetch_dir(), "subs", str(jid)), files[0]["rel"])
        if name:
            files.append({"rel": name, "size": 0, "ep": None, "local": f"subs/{jid}/{name}"})
            db.x("UPDATE fetch_jobs SET files=?, quality=? WHERE id=?",
                 (json.dumps(files, ensure_ascii=False), quality + " · + phụ đề Việt (AIOStreams)", jid))
    db.x("UPDATE requests SET status='approved', hold=0, hold_note=NULL, updated_at=? WHERE kind=? AND tmdb_id=? AND status='pending'",
         (now, kind, tmdb_id))
    cloud.export_queue()
    log.info("tạo việc tải AIOStreams #%d %s:%s (%s, %d file)", jid, kind, tmdb_id, "tự động" if auto else by, len(files))
    return jid


def _build_tv(jid, kind, tmdb_id, info, e0, season):
    try:
        group = e0.get("group")
        seas = [int(season)] if season else [s["season"] for s in seasons(tmdb_id)]
        files, missing = [], []
        for sn in seas:
            for en in episodes(tmdb_id, sn):
                if len([x for x in files if x.get("url")]) >= MAX_EPISODES:
                    break
                code = f"S{sn:02d}E{en:02d}"
                if code in cloud.library_episodes(kind, tmdb_id):
                    continue
                res = aio.find_streams(0, _fake_title(kind, tmdb_id), {"id": None, "season": sn, "episode": en})
                good, _ = ranked(res, kind, side=False)
                if not good:
                    missing.append(code)
                    continue
                pick = next((g for g in good if group and (aio._streams[g["id"]].get("group") == group)), good[0])
                entry, _, _ = _file_entry(pick["id"], kind, info, code)
                files.append(entry)
        if not files:
            db.x("UPDATE fetch_jobs SET status='error', error=?, updated_at=?, finished_at=? WHERE id=?",
                 ("AIOStreams không có tập nào hợp để tải", db.now(), db.now(), jid))
            return
        q = f"{len(files)} tập" + (f" · thiếu {len(missing)} tập ({', '.join(missing[:6])}{'…' if len(missing) > 6 else ''})" if missing else "")
        db.x("UPDATE fetch_jobs SET files=?, quality=?, bytes_total=?, status='queued', updated_at=? WHERE id=?",
             (json.dumps(files, ensure_ascii=False), q, sum(x.get("size") or 0 for x in files), db.now(), jid))
        cloud.export_queue()
    except Exception as ex:  # noqa
        log.warning("chọn nguồn tập AIOStreams #%s: %s", jid, aio._scrub(ex))
        db.x("UPDATE fetch_jobs SET status='error', error=?, updated_at=?, finished_at=? WHERE id=?",
             (("Lỗi chọn nguồn từng tập: " + aio._scrub(ex))[:300], db.now(), db.now(), jid))


def recover(delay=90):
    """Khởi động lại khi đang chọn nguồn từng tập (luồng nền đã mất): việc tự động -> tìm & tạo lại; việc thành viên
    tự chọn -> báo lỗi để chọn lại. Gọi một lần lúc khởi động (luồng nền)."""
    rows = db.q("SELECT id, kind, tmdb_id, auto FROM fetch_jobs WHERE source=? AND status='preparing'", (SOURCE,))
    for j in rows:
        db.x("UPDATE fetch_jobs SET status='error', error=?, updated_at=?, finished_at=? WHERE id=?",
             ("Bị gián đoạn khi máy chủ khởi động lại" + (" – đã tự tìm lại nguồn" if j["auto"] else " – hãy chọn lại nguồn"),
              db.now(), db.now(), j["id"]))
        log.info("AIOStreams #%d: đang chọn nguồn thì khởi động lại -> %s", j["id"], "tìm lại" if j["auto"] else "báo lỗi")
    auto = [j for j in rows if j["auto"]]
    if auto:
        def again():
            time.sleep(delay)  # chờ AIOStreams/TMDB sẵn sàng
            for j in auto:
                try:
                    auto_job(j["kind"], j["tmdb_id"])
                except Exception as ex:  # noqa
                    log.warning("AIOStreams tìm lại %s:%s: %s", j["kind"], j["tmdb_id"], aio._scrub(ex))
        threading.Thread(target=again, daemon=True, name="aio-recover").start()
    return len(rows)


RE_VI_NAME = re.compile(r" (ViE TM|Vietsub)\.mkv$")


def mark_burned():
    """Tiếng Việt mà máy không dò được trong file (Vietsub dính trên hình, thuyết minh không gắn nhãn ngôn ngữ):
    ghi files.vi_burn theo nguồn đã chọn của việc tải AIOStreams đã xong. Gọi sau mỗi lượt quét/đồng bộ. Trả số file."""
    n = 0
    for j in db.q("""SELECT id, kind, tmdb_id, files, created_at FROM fetch_jobs WHERE source=? AND status='done'
                     AND finished_at > ?""", (SOURCE, db.now() - 30 * 86400)):
        hints = {}
        for x in json.loads(j["files"] or "[]"):
            if x.get("local"):
                continue
            m = RE_VI_NAME.search(x.get("rel") or "")
            v = x.get("vi") or (("tm" if m.group(1) == "ViE TM" else "sub") if m else None)
            if v:
                hints[x.get("ep") or ""] = v
        if not hints:
            continue
        rows = db.q("""SELECT f.id, e.season, e.episode FROM files f JOIN titles t ON t.id=f.title_id
                       LEFT JOIN episodes e ON e.id=f.episode_id
                       WHERE t.kind=? AND t.tmdb_id=? AND f.status='active' AND f.vi_burn IS NULL AND f.added_at >= ?""",
                    (j["kind"], j["tmdb_id"], j["created_at"]))
        for f in rows:
            code = f"S{f['season']:02d}E{f['episode']:02d}" if f["season"] is not None and f["episode"] is not None else ""
            v = hints.get(code) if j["kind"] == "tv" else hints.get("")
            if v:
                db.x("UPDATE files SET vi_burn=?, vi_audio=CASE WHEN ?='tm' THEN 1 ELSE vi_audio END, "
                     "vi_sub=CASE WHEN ?='sub' THEN 1 ELSE vi_sub END WHERE id=?", (v, v, v, f["id"]))
                n += 1
    if n:
        log.info("AIOStreams: %d file có tiếng Việt dính trên hình/không nhãn", n)
    return n


REQUEUE_AFTER = 1800    # việc AIOStreams lỗi: sau 30 phút đưa yêu cầu về "Chờ" để tìm nguồn lại
REQUEUE_MAX_FAIL = 3    # lỗi ≥ 3 lần trong 7 ngày: thôi, để quản trị xử lý


def requeue_failed():
    """Yêu cầu thành viên kẹt ở "Đã duyệt" vì việc tải AIOStreams gần nhất bị lỗi (nguồn giả, hết hạn, bị gián đoạn…)
    -> về "Chờ" (resolved_at = NULL) để vòng tìm nguồn thường (5 cloud rồi AIOStreams) thử lại. Trả số yêu cầu đã đưa về."""
    now = db.now()
    n = 0
    for r in db.q("""SELECT kind, tmdb_id FROM requests WHERE status='approved' AND tmdb_id IS NOT NULL
                     GROUP BY kind, tmdb_id"""):
        key = f"{r['kind']}:{r['tmdb_id']}"
        last = db.q1("SELECT source, status, updated_at FROM fetch_jobs WHERE req_key=? ORDER BY id DESC LIMIT 1", (key,))
        if not last or last["source"] != SOURCE or last["status"] != "error" or now - (last["updated_at"] or 0) < REQUEUE_AFTER:
            continue
        fails = db.q1("SELECT COUNT(*) FROM fetch_jobs WHERE req_key=? AND source=? AND status='error' AND updated_at>?",
                      (key, SOURCE, now - 7 * 86400))[0]
        if fails >= REQUEUE_MAX_FAIL:
            continue
        n += db.x("""UPDATE requests SET status='pending', resolved_at=NULL, updated_at=? WHERE kind=? AND tmdb_id=?
                     AND status='approved'""", (now, r["kind"], r["tmdb_id"])).rowcount
    if n:
        log.info("AIOStreams: %d yêu cầu có việc tải lỗi được đưa về hàng chờ để tìm nguồn lại", n)
    return n


def auto_job(kind, tmdb_id):
    """Yêu cầu thành viên mà cloud không có: tự tải bản AIOStreams tốt nhất nếu có tiếng Việt (thuyết minh / Vietsub /
    phụ đề Việt rời từ addon) và ≥ 720p. Trả id việc hoặc None."""
    if not aio.conf()["enabled"] or not (db.get_setting("aio_auto") is None or db.get_setting("aio_auto")):
        return None
    try:
        res = lookup(0, kind, tmdb_id)
    except Exception as ex:  # noqa
        log.info("AIOStreams tự tìm %s:%s: %s", kind, tmdb_id, aio._scrub(ex))
        return None
    best = next((g for g in res["streams"] if g["tier"] > VI_NONE and ((g["res"] or 0) >= 720 or (g["hls"] and not g["res"]))), None)
    if not best:  # không bản nào có tiếng Việt (kể cả phụ đề rời) -> để thành viên/quản trị tự chọn ở "Tìm nguồn khác"
        log.info("AIOStreams %s:%s: không có bản tiếng Việt ≥720p – không tự tải", kind, tmdb_id)
        return None
    try:
        # phim bộ tự động: chỉ tải phần đầu chưa có (thành viên chọn tiếp phần khác ở trang phim)
        return create_job(kind, tmdb_id, best["id"], "AIOStreams (tự động)", auto=True, season=res.get("season"))
    except ValueError as ex:
        log.info("không tự tải AIOStreams %s:%s: %s", kind, tmdb_id, ex)
        return None
