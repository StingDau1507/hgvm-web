"""Đọc thông số kỹ thuật file bằng ffprobe."""
import json
import re
import subprocess

from .. import config

TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}


def url_input_args(headers=None):
    """Tuỳ chọn đầu vào khi đọc nguồn HTTP(S) (AIOStreams): header riêng của nguồn + tự nối lại khi rớt mạng."""
    a = ["-rw_timeout", "20000000", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1",
         "-reconnect_delay_max", "5"]
    h = dict(headers or {})
    ua = next((h.pop(k) for k in list(h) if k.lower() == "user-agent"), None)
    if ua:
        a += ["-user_agent", ua]
    if h:
        a += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in h.items())]
    return a


def probe(path, timeout=90, headers=None):
    pre = url_input_args(headers) if re.match(r"https?://", path) else []
    cmd = [config.settings.ffprobe, "-v", "error"] + pre + ["-print_format", "json", "-show_format", "-show_streams", path]
    out = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or b"").decode(errors="ignore")[-300:] or "ffprobe lỗi")
    data = json.loads(out.stdout or b"{}")
    fmt = data.get("format", {})
    res = {"duration": None, "container": fmt.get("format_name"), "vcodec": None, "vprofile": None,
           "pix_fmt": None, "color_transfer": None, "width": None, "height": None, "bitrate": None, "audio": [], "embedded_subs": []}
    try:
        res["duration"] = float(fmt.get("duration")) if fmt.get("duration") else None
    except ValueError:
        pass
    try:
        res["bitrate"] = int(fmt.get("bit_rate")) if fmt.get("bit_rate") else None
    except ValueError:
        pass
    ai = si = 0
    for s in data.get("streams", []):
        t = s.get("codec_type")
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        disp = s.get("disposition") or {}
        if t == "video" and res["vcodec"] is None and not disp.get("attached_pic"):
            res.update(vcodec=s.get("codec_name"), vprofile=s.get("profile"), pix_fmt=s.get("pix_fmt"), color_transfer=s.get("color_transfer"),
                       width=s.get("width"), height=s.get("height"))
            if not res["duration"]:
                try:
                    res["duration"] = float(s.get("duration"))
                except (TypeError, ValueError):
                    pass
        elif t == "audio":
            res["audio"].append({"i": ai, "codec": s.get("codec_name"), "channels": s.get("channels"),
                                 "lang": (tags.get("language") or "und").lower(), "title": tags.get("title") or "",
                                 "default": bool(disp.get("default"))})
            ai += 1
        elif t == "subtitle":
            codec = s.get("codec_name")
            res["embedded_subs"].append({"i": si, "codec": codec, "lang": (tags.get("language") or "und").lower(),
                                         "title": tags.get("title") or "", "text": codec in TEXT_SUB_CODECS,
                                         "forced": bool(disp.get("forced"))})
            si += 1
    return res
