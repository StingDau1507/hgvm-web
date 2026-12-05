"""Giải mã VAAPI + đường lùi CPU (05/12/2026) và quy tắc phát gốc khi bitrate thấp dù thiết bị xin trần thấp hơn.

Không cần GPU: kiểm tham số ffmpeg và hành vi chạy lại bằng lệnh giả (sh)."""
import os
import subprocess
import threading
import time

import pytest

from app import config
from app.stream import encoders, manager


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    encoders._hwdec_fail.clear()
    monkeypatch.delenv("HGVM_VAAPI_HWDEC", raising=False)
    yield
    encoders._hwdec_fail.clear()


# ---------- tham số ffmpeg ----------
def test_vaapi_hwdec_args():
    venc, pre = encoders.video_args("vaapi", 720, 1080, 3000, False, hwdec=True)
    assert pre[:2] == ["-hwaccel", "vaapi"] and "-hwaccel_output_format" in pre
    assert venc[venc.index("-vf") + 1] == "scale_vaapi=w=-2:h=720:format=nv12"
    assert "hwupload" not in " ".join(venc) and "h264_vaapi" in venc
    venc, _ = encoders.video_args("vaapi", 1080, 1080, 6000, False, hwdec=True)
    assert venc[venc.index("-vf") + 1] == "scale_vaapi=format=nv12"       # không thu nhỏ, chỉ đổi sang 8-bit


def test_vaapi_without_hwdec_unchanged():
    venc, pre = encoders.video_args("vaapi", 720, 1080, 3000, False)
    assert "-hwaccel" not in pre and "hwupload" in venc[venc.index("-vf") + 1]


def test_hdr_never_hwdec():
    venc, pre = encoders.video_args("vaapi", 1080, 2160, 6000, True, hwdec=True)
    assert "-hwaccel" not in pre and "tonemap" in venc[venc.index("-vf") + 1]


def test_hwdec_ok_rules(monkeypatch):
    assert encoders.hwdec_ok("vaapi", "vp9", False)
    assert encoders.hwdec_ok("vaapi", "HEVC", False) and encoders.hwdec_ok("vaapi", "h264", False)
    assert not encoders.hwdec_ok("vaapi", "av1", False)          # UHD 630 không giải được AV1
    assert not encoders.hwdec_ok("vaapi", "vp9", True)           # HDR tone-map -> CPU
    assert not encoders.hwdec_ok("software", "vp9", False)
    assert not encoders.hwdec_ok("nvenc", "vp9", False)
    monkeypatch.setenv("HGVM_VAAPI_HWDEC", "0")
    assert not encoders.hwdec_ok("vaapi", "vp9", False)


def test_hwdec_disabled_after_limit():
    for i in range(encoders.HWDEC_FAIL_LIMIT - 1):
        encoders.hwdec_failed("vp9")
    assert encoders.hwdec_ok("vaapi", "vp9", False)
    encoders.hwdec_failed("vp9")
    assert not encoders.hwdec_ok("vaapi", "vp9", False)
    assert encoders.hwdec_ok("vaapi", "hevc", False)               # codec khác không bị ảnh hưởng


# ---------- decide: phát gốc khi bitrate thấp ----------
def F(**kw):
    f = {"vcodec": "h264", "pix_fmt": "yuv420p", "height": 1080, "bitrate": 2_398_000, "vprofile": "High"}
    f.update(kw)
    return f


PHONE_SAVER = {"hevc": True, "hevc10": True, "maxh": 720, "hdr": True}
USER = {"max_remote_height": 1080}


def test_low_bitrate_keeps_original():
    p = manager.decide(F(), PHONE_SAVER, True, USER, "auto")
    assert p["vcopy"] and "Giữ bản gốc" in p["reason"]


def test_high_bitrate_still_downscaled():
    p = manager.decide(F(bitrate=4_312_000), PHONE_SAVER, True, USER, "auto")
    assert not p["vcopy"] and p["height"] == 720 and "Hạ chất lượng" in p["reason"]


def test_manual_quality_respected():
    p = manager.decide(F(), {"maxh": 2160}, True, USER, "720")
    assert not p["vcopy"] and p["height"] == 720


def test_remote_limit_respected():
    p = manager.decide(F(), PHONE_SAVER, True, {"max_remote_height": 720}, "auto")
    assert not p["vcopy"] and p["height"] == 720


def test_threshold_zero_disables(monkeypatch):
    monkeypatch.setattr(config.settings, "saver_remux_kbps", 0)
    assert not manager.decide(F(), PHONE_SAVER, True, USER, "auto")["vcopy"]


def test_4k_low_bitrate_not_kept():
    p = manager.decide(F(height=2160, bitrate=2_000_000), {"maxh": 1080}, False, USER, "auto")
    assert not p["vcopy"] and p["height"] == 1080                  # trần 1080 có thể là giới hạn thật của thiết bị


def test_codec_needing_transcode_unchanged():
    p = manager.decide(F(vcodec="vp9"), PHONE_SAVER, True, USER, "auto")
    assert not p["vcopy"] and p["height"] == 720


def test_unknown_bitrate_not_kept():
    assert not manager.decide(F(bitrate=None), PHONE_SAVER, True, USER, "auto")["vcopy"]


def test_tv_no_cap_unchanged():
    assert manager.decide(F(), {"maxh": 2160}, False, USER, "auto")["vcopy"]


# ---------- đường lùi web (manager.Session) ----------
def _web_session(tmp_path, fail_hw=True):
    s = object.__new__(manager.Session)
    s.sid, s.lock, s.closed, s.epoch = "w1", threading.Lock(), False, 1
    s.file = {"vcodec": "vp9"}
    s.start_pos = 0.0
    s.proc, s.stopped_proc = None, False
    s.cmds = []
    d = tmp_path / "e1"
    d.mkdir()
    s.ep_dir = lambda epoch=None: str(d)

    def build_cmd(pos):
        s.hwdec = not getattr(s, "hwdec_off", False)
        c = ["sh", "-c", "echo 'hw lỗi' >&2; exit 1"] if (s.hwdec and fail_hw) else ["sh", "-c", "touch init.mp4; sleep 30"]
        s.cmds.append(("hw" if s.hwdec else "cpu"))
        return c
    s.build_cmd = build_cmd
    return s, str(d)


def _wait_exit(p):
    for _ in range(100):
        if p.poll() is not None:
            return
        time.sleep(0.02)


def test_web_fallback_to_cpu(tmp_path):
    s, d = _web_session(tmp_path)
    s._spawn(d)
    _wait_exit(s.proc)
    assert s.failed() is None                     # không báo lỗi cho người xem: đã chạy lại
    assert s.cmds == ["hw", "cpu"] and s.hwdec_off and s.epoch == 1
    assert encoders._hwdec_fail.get("vp9") == 1
    for _ in range(100):
        if os.path.exists(os.path.join(d, "init.mp4")):
            break
        time.sleep(0.02)
    assert s.proc.poll() is None and os.path.exists(os.path.join(d, "init.mp4"))
    s._kill()


def test_web_cpu_failure_reported(tmp_path):
    s, d = _web_session(tmp_path)
    s.build_cmd = lambda pos: (setattr(s, "hwdec", False), ["sh", "-c", "echo 'hỏng thật' >&2; exit 1"])[1]
    s._spawn(d)
    _wait_exit(s.proc)
    s.logf.flush()
    err = s.failed()
    assert err and "hỏng thật" in err and not encoders._hwdec_fail


def test_web_no_fallback_after_init(tmp_path):
    s, d = _web_session(tmp_path)
    s.build_cmd = lambda pos: (setattr(s, "hwdec", True), ["sh", "-c", "touch init.mp4; exit 1"])[1]
    s._spawn(d)
    _wait_exit(s.proc)
    s.logf.flush()
    assert s.failed() is not None and not getattr(s, "hwdec_off", False)


# ---------- đường lùi hgvm-tv (tvsvc.hls.Session.tick) ----------
def test_tv_fallback_to_cpu(tmp_path):
    from tvsvc import hls
    s = object.__new__(hls.Session)
    s.sid, s.lock, s.closed, s.retry403, s.epochs, s.ep = "t1", threading.Lock(), False, 0, 0, None
    s.dir, s.vcodec, s.bounds, s.last_req, s.ts = str(tmp_path), "vp9", [0.0, 4.0, 8.0], 0, None
    s.cmds = []

    def build_cmd(k):
        s.last_hwdec = not getattr(s, "hwdec_off", False)
        s.cmds.append("hw" if s.last_hwdec else "cpu")
        return ["sh", "-c", "exit 1"] if s.last_hwdec else ["sh", "-c", "sleep 30"]
    s.build_cmd = build_cmd
    s.restart(0)
    _wait_exit(s.ep.proc)
    s.ep.parse()                                  # đánh dấu ended
    s.tick()
    assert s.cmds == ["hw", "cpu"] and s.hwdec_off and s.epochs == 2
    assert s.ep.proc.poll() is None and not s.ep.hwdec
    s.tick()
    assert s.cmds == ["hw", "cpu"]                # không chạy lại thêm
    s.ep.kill()
