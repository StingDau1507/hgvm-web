"""Dò bộ mã hoá H.264 dùng được trên máy (NVENC -> VAAPI -> QSV -> libx264)."""
import logging
import os
import subprocess

from .. import config

log = logging.getLogger("hgvm.enc")
_detected = {"encoder": None, "tested": {}}

TEST_SRC = ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=1"]


def _try(name, args):
    cmd = [config.settings.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error"] + args + ["-frames:v", "12", "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30)
        ok = r.returncode == 0
        err = (r.stderr or b"").decode(errors="ignore").strip()[-300:]
    except Exception as e:  # noqa
        ok, err = False, str(e)
    _detected["tested"][name] = {"ok": ok, "error": None if ok else err}
    return ok


def candidates():
    dev = config.settings.vaapi_device
    return {
        "nvenc": TEST_SRC + ["-vf", "format=yuv420p", "-c:v", "h264_nvenc", "-preset", "p4"],
        "vaapi": ["-vaapi_device", dev] + TEST_SRC + ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi"],
        "qsv": ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"] + TEST_SRC + ["-vf", "format=nv12,hwupload=extra_hw_frames=16", "-c:v", "h264_qsv"],
        "software": TEST_SRC + ["-c:v", "libx264", "-preset", "veryfast"],
    }


def detect(force=False):
    if _detected["encoder"] and not force:
        return _detected["encoder"]
    want = (config.settings.hwaccel or "auto").lower()
    cands = candidates()
    order = ["nvenc", "vaapi", "qsv", "software"] if want == "auto" else ([want, "software"] if want in cands else ["software"])
    if want == "none":
        order = ["software"]
    _detected["tested"] = {}
    for name in order:
        if name == "vaapi" and not os.path.exists(config.settings.vaapi_device):
            _detected["tested"][name] = {"ok": False, "error": f"không có {config.settings.vaapi_device}"}
            continue
        if _try(name, cands[name]):
            _detected["encoder"] = name
            log.info("encoder: %s", name)
            return name
    _detected["encoder"] = "software"
    return "software"


def info():
    return {"encoder": _detected["encoder"], "tested": _detected["tested"], "requested": config.settings.hwaccel}


def video_args(encoder, height, src_height, kbps, hdr, keyint_s=4):
    """Tham số chuyển mã video sang H.264 8-bit (kèm tone-map HDR->SDR nếu cần)."""
    scale_h = height if (height and src_height and height < src_height) else None
    maxrate, bufsize = int(kbps * 1.5), int(kbps * 2)
    gop = ["-force_key_frames", f"expr:gte(t,n_forced*{keyint_s})", "-sc_threshold", "0"]
    rate = ["-b:v", f"{kbps}k", "-maxrate", f"{maxrate}k", "-bufsize", f"{bufsize}k"]
    filters = []
    if hdr:
        filters.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
                       "zscale=t=bt709:m=bt709:r=tv")
    if encoder == "vaapi":
        f = filters + ["format=nv12", "hwupload"] + ([f"scale_vaapi=w=-2:h={scale_h}"] if scale_h else [])
        return ["-vf", ",".join(f), "-c:v", "h264_vaapi", "-profile:v", "high"] + rate + gop, ["-vaapi_device", config.settings.vaapi_device]
    if encoder == "qsv":
        f = filters + ["format=nv12", "hwupload=extra_hw_frames=64"] + ([f"scale_qsv=w=-1:h={scale_h}"] if scale_h else [])
        return ["-vf", ",".join(f), "-c:v", "h264_qsv", "-preset", "faster", "-profile:v", "high"] + rate + gop, \
            ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
    if scale_h:
        filters.append(f"scale=-2:{scale_h}:flags=bicubic")
    filters.append("format=yuv420p")
    vf = ["-vf", ",".join(filters)]
    if encoder == "nvenc":
        return vf + ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-profile:v", "high",
                     "-forced-idr", "1"] + rate + gop, []
    return vf + ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-level", "4.1"] + rate + gop, []
