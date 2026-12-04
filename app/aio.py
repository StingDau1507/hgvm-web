"""AIOStreams (giao thức HTTP của Stremio addon): lấy nguồn phát cho phim/tập đang có trong thư viện.

- Quản trị dán URL cài đặt .../manifest.json (chứa cấu hình + khoá debrid -> coi như bí mật: chỉ lưu trong DB/biến môi trường,
  không bao giờ trả nguyên văn cho trình duyệt, không ghi log).
- Mọi request tới AIOStreams đi từ backend, chỉ tới đúng host của URL đã cấu hình; chuyển hướng được kiểm tra từng bước.
- Danh sách nguồn giữ nguyên thứ tự AIOStreams trả về. URL phát + header của từng nguồn nằm ở bộ nhớ máy chủ,
  trình duyệt chỉ nhận mã nguồn (token) – trừ khi phát thẳng (Direct Play) thì trình duyệt nhận đúng URL nguồn đó.
- Giao thức: https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/protocol.md
"""
import hashlib
import ipaddress
import logging
import os
import re
import secrets
import socket
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import requests

from . import config, db

log = logging.getLogger("hgvm.aio")

UA = "HGVM/1.0 (Stremio addon client)"
MAX_JSON = 5 * 1024 * 1024
MAX_SUB = 5 * 1024 * 1024
STREAM_TTL = 4 * 3600
MANIFEST_TTL = 600


class AioError(Exception):
    """state: disabled | config | no_id | none | upstream | timeout | unsupported | gone"""

    def __init__(self, state, message, status=None):
        super().__init__(message)
        self.state, self.message = state, message
        self.status = status or {"disabled": 404, "config": 400, "no_id": 404, "none": 404, "gone": 410,
                                 "unsupported": 415, "timeout": 504}.get(state, 502)


# ---------- cấu hình ----------
def conf():
    url = db.get_setting("aio_manifest") or config.settings.aio_manifest or ""
    en = db.get_setting("aio_enabled")
    return {"url": url, "enabled": bool(url) and (en is None or bool(en)), "mode": db.get_setting("aio_mode") or "direct",
            "from_env": bool(config.settings.aio_manifest) and not db.get_setting("aio_manifest")}


def check_url(u):
    """URL cài đặt hợp lệ: http(s)://host/…/manifest.json. Trả về URL đã chuẩn hoá (không đổi đường dẫn cấu hình)."""
    u = (u or "").strip()
    if u.startswith("stremio://"):  # link "Cài đặt" của AIOStreams dạng stremio:// -> https
        u = "https://" + u[len("stremio://"):]
    p = urlsplit(u)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise AioError("config", "URL phải bắt đầu bằng https:// (hoặc http:// trong mạng nhà)")
    if not p.path.endswith("/manifest.json"):
        raise AioError("config", "URL phải kết thúc bằng /manifest.json (copy từ nút Cài đặt / Copy URL của AIOStreams)")
    if p.fragment:
        raise AioError("config", "URL không được chứa #")
    return u


def base_url(u):
    """Bỏ đúng đuôi /manifest.json, giữ nguyên phần cấu hình phía trước (vd. /stremio/<uuid>/<config>)."""
    p = urlsplit(u)
    return f"{p.scheme}://{p.netloc}{p.path[:-len('/manifest.json')]}"


def mask(u):
    """Dạng an toàn để hiển thị: https://host/…/manifest.json"""
    if not u:
        return None
    p = urlsplit(u)
    return f"{p.scheme}://{p.hostname}{':' + str(p.port) if p.port else ''}/…/manifest.json"


def _instance_netloc():
    u = conf()["url"]
    return urlsplit(u).netloc.lower() if u else None


def _scrub(text):
    """Bỏ URL cấu hình khỏi thông báo lỗi trước khi trả cho người dùng/ghi log."""
    u = conf()["url"]
    t = str(text)
    if u:
        t = t.replace(base_url(u), "<aiostreams>")
    return re.sub(r"https?://\S+", "<url>", t)[:300]


# ---------- chặn gọi vào mạng nội bộ ngoài ý muốn ----------
def _public_host(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def safe_target(url):
    """URL nguồn/phụ đề do AIOStreams trả: http(s), tới chính instance hoặc host công khai (không vào mạng nội bộ)."""
    p = urlsplit(url or "")
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    if p.netloc.lower() == _instance_netloc():
        return True
    return _public_host(p.hostname)


# ---------- gọi AIOStreams ----------
_http = requests.Session()


def _timeout():
    return config.settings.aio_timeout


def _fetch(url, timeout, same_host, limit, accept="application/json", inst=None):
    """GET có kiểm tra chuyển hướng từng bước. same_host: chỉ cho phép đúng host instance."""
    inst = (inst or _instance_netloc() or "").lower()
    for _ in range(4):
        p = urlsplit(url)
        if same_host and p.netloc.lower() != inst:
            raise AioError("upstream", "AIOStreams chuyển hướng sang máy khác – đã chặn")
        if not same_host and not safe_target(url):
            raise AioError("upstream", "Địa chỉ không được phép (mạng nội bộ)")
        try:
            r = _http.get(url, timeout=(min(5, timeout), timeout), allow_redirects=False, stream=True,
                          headers={"User-Agent": UA, "Accept": accept})
        except requests.Timeout:
            raise AioError("timeout", "AIOStreams không trả lời kịp (hết thời gian chờ)")
        except requests.RequestException as e:
            raise AioError("upstream", "Không kết nối được AIOStreams: " + _scrub(type(e).__name__))
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            r.close()
            continue
        if r.status_code >= 400:
            r.close()
            raise AioError("upstream", f"AIOStreams trả lỗi HTTP {r.status_code}")
        data = b""
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > limit:
                r.close()
                raise AioError("upstream", "Phản hồi quá lớn")
        return data
    raise AioError("upstream", "Chuyển hướng quá nhiều lần")


def _json(url, timeout=None, inst=None):
    import json
    raw = _fetch(url, timeout or _timeout(), True, MAX_JSON, inst=inst)
    try:
        return json.loads(raw)
    except ValueError:
        raise AioError("upstream", "AIOStreams trả dữ liệu không phải JSON")


_mcache = {"url": None, "at": 0, "data": None}
_mlock = threading.Lock()


def manifest(force=False, url=None):
    url = url or conf()["url"]
    if not url:
        raise AioError("disabled", "Chưa cấu hình AIOStreams")
    with _mlock:
        if not force and _mcache["url"] == url and time.time() - _mcache["at"] < MANIFEST_TTL:
            return _mcache["data"]
    m = _json(url, timeout=min(15, _timeout()), inst=urlsplit(url).netloc)
    if not isinstance(m, dict) or not m.get("id") or "resources" not in m:
        raise AioError("upstream", "Không phải manifest Stremio addon hợp lệ")
    with _mlock:
        _mcache.update(url=url, at=time.time(), data=m)
    return m


def capabilities(m):
    """resources có thể là chuỗi (dùng types/idPrefixes cấp manifest) hoặc object riêng {name, types, idPrefixes}."""
    types, prefixes = m.get("types") or [], m.get("idPrefixes")
    out = {}
    for r in m.get("resources") or []:
        if isinstance(r, str):
            out[r] = {"types": list(types), "idPrefixes": prefixes}
        elif isinstance(r, dict) and r.get("name"):
            out[r["name"]] = {"types": list(r.get("types") or types),
                              "idPrefixes": r["idPrefixes"] if "idPrefixes" in r else prefixes}
    return out


def supports(caps, resource, typ, vid):
    r = caps.get(resource)
    if not r or (r["types"] and typ not in r["types"]):
        return False
    px = r["idPrefixes"]
    return True if px is None else any(vid.startswith(p) for p in px)


def summary(m):
    caps = capabilities(m)
    return {"name": m.get("name"), "version": m.get("version"), "id": m.get("id"), "description": (m.get("description") or "")[:300],
            "types": m.get("types") or [], "resources": [{"name": k, **v} for k, v in caps.items()],
            "catalogs": [{"type": c.get("type"), "id": c.get("id"), "name": c.get("name")} for c in (m.get("catalogs") or [])][:50],
            "stream": any(k == "stream" for k in caps), "subtitles": "subtitles" in caps}


# ---------- mã phim ----------
def imdb_id(t):
    """IMDb của phim: cột titles.imdb_id, không có thì hỏi TMDB external_ids (API của nguồn metadata hiện tại)."""
    if t.get("imdb_id"):
        return t["imdb_id"]
    if not t.get("tmdb_id"):
        return None
    from .library import tmdb
    if not tmdb.enabled():
        return None
    try:
        d = tmdb.get(f"/{'movie' if t['kind'] == 'movie' else 'tv'}/{t['tmdb_id']}/external_ids", max_age=30 * 86400)
    except Exception as e:  # noqa: BLE001
        log.info("external_ids %s: %s", t["tmdb_id"], e)
        return None
    iid = d.get("imdb_id") or ""
    if re.fullmatch(r"tt\d{5,10}", iid):
        if t.get("id") and not str(t["id"]).startswith("x-"):
            db.x("UPDATE titles SET imdb_id=? WHERE id=?", (iid, t["id"]))
        return iid
    return None


def video_ids(t, ep):
    """(type, [id ưu tiên]) theo quy ước Stremio: phim tt…, tập tt…:mùa:tập; dự phòng tmdb:… nếu addon nhận."""
    typ = "movie" if t["kind"] == "movie" else "series"
    suffix = "" if typ == "movie" else f":{ep['season']}:{ep['episode']}"
    ids = []
    iid = imdb_id(t)
    if iid:
        ids.append(iid + suffix)
    if t.get("tmdb_id"):
        ids.append(f"tmdb:{t['tmdb_id']}{suffix}")
    return typ, ids


# ---------- danh sách nguồn (giữ phía máy chủ) ----------
_streams = {}
_slock = threading.Lock()
_HDR_BAD = {"host", "content-length", "connection", "transfer-encoding"}


def _clean_headers(h):
    out = {}
    if isinstance(h, dict):
        for k, v in list(h.items())[:20]:
            k, v = str(k).strip(), str(v)
            if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", k) or k.lower() in _HDR_BAD or "\r" in v or "\n" in v or len(v) > 2000:
                continue
            out[k] = v
    return out


def _text(v, n=600):
    return str(v or "").strip()[:n]


# "Nguồn" thông báo/thao tác của addon (vd. Comet "💩 Unknown – Sync debrid account library now…"): URL trả về video
# giữ chỗ vài giây, không phải phim (27/11: 7 phim tự tải AIOStreams chỉ có 8 giây vì chọn nhầm loại này).
RE_PLACEHOLDER = re.compile(r"sync debrid|retry this title|select this stream|\bnot cached\b|uncached|"
                            r"download(?:ing)? (?:started|in progress|to debrid)|added? to (?:your )?debrid|no streams? found", re.I)


def classify(s):
    """Một stream của addon -> (công khai, riêng tư). Bản đầu chỉ phát nguồn URL HTTP(S)."""
    bh = s.get("behaviorHints") or {}
    url = s.get("url")
    kind, reason = "http", None
    if RE_PLACEHOLDER.search(f"{s.get('name') or ''}\n{s.get('description') or s.get('title') or ''}"):
        kind, reason = "info", "Thông báo của addon (video giữ chỗ vài giây, không phải phim)"
    elif url and re.match(r"https?://", url, re.I):
        if not safe_target(url):
            kind, reason = "blocked", "Nguồn trỏ vào mạng nội bộ – không phát"
    elif s.get("infoHash"):
        kind, reason = "torrent", "Nguồn torrent (infoHash) – app chưa hỗ trợ, cần dịch vụ debrid trong AIOStreams"
    elif s.get("ytId"):
        kind, reason = "youtube", "Nguồn YouTube – app chưa hỗ trợ"
    elif s.get("externalUrl"):
        kind, reason = "external", "Chỉ mở được bằng ứng dụng/trang ngoài – app không phát"
    elif s.get("nzbUrl") or s.get("servers"):
        kind, reason = "usenet", "Nguồn Usenet – app chưa hỗ trợ"
    else:
        kind, reason = "other", "Kiểu nguồn chưa hỗ trợ"
    headers = _clean_headers((bh.get("proxyHeaders") or {}).get("request"))
    subs = [{"id": _text(x.get("id"), 80), "url": x["url"], "lang": _text(x.get("lang"), 16)}
            for x in (s.get("subtitles") or []) if isinstance(x, dict) and isinstance(x.get("url"), str)][:40]
    priv = {"url": url if kind == "http" else None, "headers": headers, "subs": subs,
            "filename": _text(bh.get("filename"), 300) or None, "size": bh.get("videoSize") if isinstance(bh.get("videoSize"), int) else None,
            "hash": _text(bh.get("videoHash"), 64) or None, "web_ready": not bh.get("notWebReady"),
            "group": _text(bh.get("bingeGroup"), 200) or None}
    pub = {"name": _text(s.get("name"), 200), "description": _text(s.get("description") or s.get("title"), 1200),
           "kind": kind, "playable": kind == "http", "reason": reason, "needs_headers": bool(headers),
           "direct": kind == "http" and not headers and priv["web_ready"], "filename": priv["filename"], "size": priv["size"],
           "subs": len(subs)}
    return pub, priv


def _gc():
    now = time.time()
    for k in [k for k, v in _streams.items() if now - v["at"] > STREAM_TTL]:
        _streams.pop(k, None)


def get_stream(token, user_id):
    with _slock:
        e = _streams.get(token)
    if not e or e["user_id"] != user_id or time.time() - e["at"] > STREAM_TTL:
        raise AioError("gone", "Danh sách nguồn đã cũ – mở lại danh sách nguồn AIOStreams")
    return e


def find_streams(user_id, t, ep):
    """Hỏi AIOStreams nguồn của đúng phim/tập. Trả về {state, message, streams[]} (không ném lỗi trừ khi chưa bật)."""
    c = conf()
    if not c["enabled"]:
        raise AioError("disabled", "AIOStreams chưa được bật")
    try:
        m = manifest()
    except AioError as e:
        return {"state": e.state if e.state in ("timeout",) else "upstream", "message": e.message, "streams": []}
    caps = capabilities(m)
    typ, ids = video_ids(t, ep)
    vid = next((i for i in ids if supports(caps, "stream", typ, i)), None)
    if not vid:
        why = "Phim chưa có mã IMDb" if not ids or not ids[0].startswith("tt") else "AIOStreams không nhận loại mã của phim này"
        return {"state": "no_id", "message": why + " – không tìm được nguồn AIOStreams", "streams": [], "type": typ}
    try:
        data = _json(f"{base_url(c['url'])}/stream/{typ}/{quote(vid, safe=':')}.json")
    except AioError as e:
        log.info("aio stream %s %s: %s", typ, vid, e.message)
        return {"state": e.state, "message": e.message, "streams": [], "type": typ}
    raw = data.get("streams") if isinstance(data, dict) else None
    if not raw:
        return {"state": "none", "message": "AIOStreams không có nguồn cho " + ("phim" if typ == "movie" else "tập") + " này",
                "streams": [], "type": typ}
    out = []
    now = time.time()
    with _slock:
        _gc()
        for s in raw[:200]:  # giữ nguyên thứ tự AIOStreams (đã sắp theo cấu hình người dùng, ưu tiên debrid…)
            if not isinstance(s, dict):
                continue
            pub, priv = classify(s)
            tok = secrets.token_urlsafe(12)
            _streams[tok] = {**priv, "user_id": user_id, "title_id": t["id"], "episode_id": ep["id"] if ep else None,
                             "type": typ, "vid": vid, "name": pub["name"], "description": pub["description"], "at": now}
            out.append({"id": tok, **pub})
    return {"state": "ok", "message": None, "streams": out, "type": typ, "video_id": vid}


def addon_subtitles(e):
    """Phụ đề từ resource subtitles (nếu manifest công bố cho đúng type/id), kèm videoHash/videoSize/filename khi có."""
    try:
        m = manifest()
    except AioError:
        return []
    if not supports(capabilities(m), "subtitles", e["type"], e["vid"]):
        return []
    extra = [(k, v) for k, v in (("videoHash", e.get("hash")), ("videoSize", e.get("size")), ("filename", e.get("filename"))) if v]
    path = f"/subtitles/{e['type']}/{quote(e['vid'], safe=':')}"
    if extra:
        path += "/" + "&".join(f"{k}={quote(str(v), safe='')}" for k, v in extra)
    try:
        d = _json(base_url(conf()["url"]) + path + ".json", timeout=min(12, _timeout()))
    except AioError as ex:
        log.info("aio subtitles: %s", ex.message)
        return []
    return [{"id": _text(x.get("id"), 80), "url": x["url"], "lang": _text(x.get("lang"), 16)}
            for x in (d.get("subtitles") or []) if isinstance(x, dict) and isinstance(x.get("url"), str)][:60]


def sub_vtt(url, headers=None):
    """Tải phụ đề rời (SRT/VTT/ASS…) -> đường dẫn file VTT trong cache (lọc quảng cáo như phụ đề trong thư viện)."""
    from .stream import subs as subs_mod
    d = os.path.join(config.settings.cache_dir, "aio-subs")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, hashlib.sha1(url.encode()).hexdigest() + f"_c{subs_mod.CLEAN_VER}.vtt")
    if os.path.exists(out):
        return out
    raw = _fetch(url, min(15, _timeout()), False, MAX_SUB, accept="*/*")  # instance hoặc host công khai
    if raw[:2] == b"\x1f\x8b":  # một số nguồn phụ đề trả gzip
        import gzip
        raw = gzip.decompress(raw)[:MAX_SUB]
    text = subs_mod._decode(raw).lstrip("﻿")
    fmt = "vtt" if text.lstrip().startswith("WEBVTT") else "ass" if "[Script Info]" in text[:2000] or "[Events]" in text else "srt"
    src = out + ".src." + fmt
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        subs_mod._convert_file(src, fmt, out)
    finally:
        try:
            os.unlink(src)
        except OSError:
            pass
    return out
