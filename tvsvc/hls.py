"""Phát HLS VOD + AES-128 cho app Android TV (phát triển từ thử nghiệm GĐ0, proto/tv-hls).

- Mốc segment biết trước: phát thẳng = keyframe thật (khối Cues của MKV, dự phòng ffprobe; có cache),
  chuyển mã = đều 4 s (ép keyframe).
- ffmpeg xuất MỘT file fMP4 liên tục mỗi epoch (frag_keyframe + delay_moov -> tfdt tuyệt đối), server ghép các
  fragment có thời điểm trong [B_k, B_k+1) thành segment k. Client xin segment ngoài vùng đang tạo -> chạy lại ffmpeg
  từ B_k (epoch mới). Segment mã hoá AES-128-CBC, IV = số thứ tự segment.
- Bài học GĐ0 (docs/android-tv-plan.md mục 7): -output_ts_offset (tfdt audio âm khi mã hoá lại AAC làm Media3 lỗi
  "Top bit not zero"); request cũ không được khởi động lại ffmpeg.
"""
import json
import logging
import os
import secrets
import shutil
import signal
import subprocess
import threading
import time

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app import config  # type: ignore
from app.stream import encoders  # type: ignore

from . import keyframes as kfmod
from . import mp4box

log = logging.getLogger("hgvm.tv")

AHEAD = float(os.environ.get("HGVM_TV_AHEAD", "120"))  # giây ffmpeg được chạy trước đoạn client đã xin
EPS_COPY = 0.05
EPS_TRANSCODE = 0.25
RESTART_GAP = 3
IDLE_CLOSE = 180  # giây không có request nào -> đóng phiên


def cache_dir(*parts):
    d = os.path.join(config.settings.cache_dir, "tv", *parts)
    os.makedirs(d, exist_ok=True)
    return d


def keyframes_cached(f, path):
    """Danh sách keyframe (giây) của file, cache theo id + mtime."""
    p = os.path.join(cache_dir("kf"), f"{f['id']}_{f.get('mtime') or 0}.json")
    try:
        with open(p) as fh:
            d = json.load(fh)
            return d["source"], d["kf"]
    except Exception:
        pass
    src, kf = kfmod.keyframes(path)
    if kf:
        tmp = p + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"source": src, "kf": kf}, fh)
        os.replace(tmp, p)
    return src, kf


# ---------- âm thanh: tự động theo khả năng thiết bị (docs mục 2.6) ----------
def audio_plan(a, caps):
    """-> (tham số ffmpeg, mô tả). caps: aac_ch (số kênh AAC giải mã được), ac3, eac3 (giải mã/passthrough)."""
    if a is None:
        return [], None
    codec = (a.get("codec") or "").lower()
    ch = int(a.get("channels") or 2)
    aac_ch = int(caps.get("aac_ch") or 2)
    if caps.get("stereo_only"):  # app báo lỗi âm thanh nhiều kênh -> ép stereo
        if codec == "aac" and ch <= 2:
            return ["-c:a", "copy"], "AAC gốc"
        return ["-c:a", "aac", "-ac", "2", "-b:a", "192k"], "AAC stereo"
    if codec == "aac" and (ch <= 2 or aac_ch >= ch):
        return ["-c:a", "copy"], f"AAC gốc {ch} kênh"
    if codec == "ac3" and caps.get("ac3"):
        return ["-c:a", "copy"], "Dolby Digital gốc"
    if codec == "eac3" and caps.get("eac3"):
        return ["-c:a", "copy"], "Dolby Digital Plus gốc"
    if ch > 2 and caps.get("eac3"):
        return ["-c:a", "eac3", "-ac", "6", "-b:a", "640k"], "Dolby Digital Plus 5.1"
    if ch > 2 and caps.get("ac3"):
        return ["-c:a", "ac3", "-ac", "6", "-b:a", "640k"], "Dolby Digital 5.1"
    if ch > 2 and aac_ch >= 6:
        return ["-c:a", "aac", "-ac", "6", "-b:a", "384k"], "AAC 5.1"
    return ["-c:a", "aac", "-ac", "2", "-b:a", "192k"], "AAC stereo"


class Epoch:
    def __init__(self, sess, k, n):
        self.sess, self.k0, self.n = sess, k, n
        self.dir = os.path.join(sess.dir, f"e{n}")
        os.makedirs(self.dir, exist_ok=True)
        self.out = os.path.join(self.dir, "out.mp4")
        self.frags = []          # [(thời điểm video, offset, size)]
        self.pos = 0
        self.pending = None
        self.init = None
        self.ended = False
        self.stopped = False
        self.cmd = sess.build_cmd(k)
        self.hwdec = getattr(sess, "last_hwdec", False)
        self.logf = open(os.path.join(self.dir, "ffmpeg.log"), "wb")
        self.proc = subprocess.Popen(self.cmd, cwd=self.dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=self.logf)

    def parse(self):
        try:
            size = os.path.getsize(self.out)
        except FileNotFoundError:
            size = 0
        running = self.proc.poll() is None
        if size > self.pos:
            with open(self.out, "rb") as f:
                f.seek(self.pos)
                while True:
                    hdr = f.read(16)
                    if len(hdr) < 8:
                        break
                    bsize = int.from_bytes(hdr[:4], "big")
                    typ = hdr[4:8].decode("latin-1")
                    if bsize == 1:
                        bsize = int.from_bytes(hdr[8:16], "big")
                    if bsize < 8 or self.pos + bsize > size:
                        break
                    off = self.pos
                    if typ == "moof":
                        f.seek(off)
                        body = f.read(bsize)
                        t = mp4box.first_pts(body, self.sess.ts, self.sess.vtrack, self.sess.vshift) if self.sess.ts else None
                        self.pending = (t, off)
                    elif typ == "mdat" and self.pending:
                        t, moff = self.pending
                        self.frags.append((t, moff, off + bsize - moff))
                        self.pending = None
                    elif typ in ("ftyp", "moov"):
                        f.seek(off)
                        self.init = (self.init or b"") + f.read(bsize)
                        if typ == "moov":
                            self.sess.set_init(self.init)
                    self.pos = off + bsize
                    f.seek(self.pos)
        if not running and self.pos >= size and not self.ended:
            self.ended = True
            rc = self.proc.returncode
            if rc not in (0, None) and not self.sess.closed and rc != -signal.SIGTERM:
                log.warning("[%s] e%d ffmpeg thoát mã %s: %s", self.sess.sid, self.n, rc, self.tail())

    def tail(self):
        try:
            with open(os.path.join(self.dir, "ffmpeg.log"), "rb") as f:
                return f.read()[-300:].decode(errors="replace").strip()
        except Exception:
            return ""

    def produced_until(self):
        return self.frags[-1][0] if self.frags else None

    def seg_ready(self, k):
        b = self.sess.bounds
        end = b[k + 1] if k + 1 < len(b) else None
        if end is None:
            return self.ended
        return self.ended or any(t is not None and t >= end - self.sess.eps for t, _, _ in self.frags[-3:])

    def seg_bytes(self, k):
        b, eps = self.sess.bounds, self.sess.eps
        lo = b[k] - eps if k > 0 else float("-inf")
        hi = b[k + 1] - eps if k + 1 < len(b) else float("inf")
        parts = [(o, s) for t, o, s in self.frags if t is not None and lo <= t < hi]
        if not parts:
            return None
        out = bytearray()
        with open(self.out, "rb") as f:
            for o, s in parts:
                f.seek(o)
                out += f.read(s)
        return bytes(out)

    def covers(self, k):
        if k < self.k0:
            return False
        pu = self.produced_until()
        b = self.sess.bounds
        if pu is None:
            return k <= self.k0 + RESTART_GAP
        if self.ended:
            return True
        cur = max(i for i in range(len(b)) if b[i] <= pu + self.sess.eps) if pu >= b[0] else 0
        return k <= cur + RESTART_GAP

    def pause(self, on):
        if self.proc.poll() is not None or on == self.stopped:
            return
        try:
            self.proc.send_signal(signal.SIGSTOP if on else signal.SIGCONT)
            self.stopped = on
        except ProcessLookupError:
            pass

    def kill(self):
        if self.proc.poll() is None:
            if self.stopped:
                self.proc.send_signal(signal.SIGCONT)
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        self.logf.close()


class Session:
    def __init__(self, user, device, f, title_id, episode_id, plan, audio_idx, caps):
        self.sid = "t_" + secrets.token_urlsafe(12)
        self.user_id = user["id"]
        self.device = device
        self.file = f
        self.title_id, self.episode_id = title_id, episode_id
        # YouTube: đọc thẳng link luồng (hình + tiếng riêng), luôn chuyển mã (không đọc được keyframe từ xa)
        self.path = f.get("url") or os.path.join(config.settings.roots[f["root_key"]], f["rel_path"])
        self.duration = float(f["duration"])
        self.vcodec = (f.get("vcodec") or "").lower()
        self.height = f.get("height") or 1080
        self.plan = plan
        self.mode = "copy" if plan["vcopy"] else "transcode"
        self.eps = EPS_COPY if self.mode == "copy" else EPS_TRANSCODE
        # Mọi bản âm thanh (thuyết minh, tiếng gốc...) đi chung luồng -> app đổi tức thì, không mở lại phim.
        # Bản mặc định đứng đầu; bỏ bình luận của đạo diễn; tối đa 4 bản.
        audio = json.loads(f.get("audio") or "[]")
        first = [a for a in audio if a["i"] == audio_idx]
        rest = [a for a in audio if a["i"] != audio_idx and "comment" not in (a.get("title") or "").lower()]
        self.audio_tracks = []
        for a in (first + rest)[:4]:
            args, desc = audio_plan(a, caps)
            self.audio_tracks.append({"i": a["i"], "args": args, "desc": desc, "lang": a.get("lang") or "und"})
        self.audio_idx = audio_idx
        self.audio_desc = self.audio_tracks[0]["desc"] if self.audio_tracks else None
        self.key = os.urandom(16)
        self.dir = cache_dir("s", self.sid)
        t0 = time.time()
        if self.mode == "copy":
            self.kf_source, self.kf = keyframes_cached(f, self.path)
            if not self.kf:
                raise RuntimeError("Không đọc được keyframe của file")
            self.bounds = kfmod.boundaries(self.kf, self.duration, 6.0)
        else:
            self.kf_source, self.kf = "uniform", None
            self.bounds = kfmod.uniform_boundaries(self.duration, 4.0)
        self.kf_secs = round(time.time() - t0, 2)
        self.encoder = None
        self.init = None
        self.ts, self.vtrack, self.vshift = None, None, 0.0
        self.epochs = 0
        self.start_k = 0       # đoạn bắt đầu cắt lần đầu (vị trí xem dở) – khỏi cắt từ đầu rồi mới tua
        self.retry403 = 0      # YouTube hay trả 403 ở lần mở đầu ngay sau khi lấy link – mở lại là được
        self.ep = None
        self.lock = threading.Lock()
        self.closed = False
        self.last_req = 0
        self.last_access = time.time()
        self.client_pos = 0.0
        self.paused = False
        self.started_at = time.time()
        self.bytes = 0
        self.play_id = None
        log.info("[%s] user=%s %s mode=%s v=%s audio=%s kf=%s(%.2fs) segs=%d", self.sid, self.user_id,
                 "[YouTube]" if f.get("url") else os.path.basename(self.path), self.mode, self.vcodec, self.audio_desc, self.kf_source, self.kf_secs,
                 len(self.bounds))

    def build_cmd(self, k):
        b = self.bounds[k]
        cmd = [config.settings.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "warning", "-y"]
        self.last_hwdec = False
        if self.mode == "copy":
            venc = ["-c:v", "copy"] + (["-tag:v", "hvc1"] if self.vcodec == "hevc" else [])
            if k > 0:
                nxt = next((t for t in self.kf if t > b + 1e-3), b + 1)
                # ffmpeg lùi ~0,13 s khi có B-frame -> cộng bù (rơi vào keyframe trước vô hại, fragment thừa bị bỏ)
                cmd += ["-ss", f"{b + min(0.14, (nxt - b) / 2):.3f}", "-noaccurate_seek"]
        else:
            self.encoder = self.encoder or encoders.detect()
            self.last_hwdec = not getattr(self, "hwdec_off", False) and \
                encoders.hwdec_ok(self.encoder, self.vcodec, self.plan["hdr"])
            venc, pre = encoders.video_args(self.encoder, self.plan["height"], self.height, self.plan["kbps"],
                                            self.plan["hdr"], keyint_s=4, hwdec=self.last_hwdec)
            # force_key_frames gte(t,n_forced*4): t tính từ điểm -ss -> keyframe tại B_k + 4n
            cmd += pre
            if k > 0:
                cmd += ["-ss", f"{b:.3f}"]
        aurl = self.file.get("audio_url")
        if self.file.get("url"):
            from app.library.probe import url_input_args  # type: ignore
            cmd += url_input_args(self.file.get("headers"))
        cmd += ["-copyts", "-i", self.path]
        if aurl:
            from app.library.probe import url_input_args  # type: ignore
            if k > 0:
                cmd += ["-ss", f"{b:.3f}"]
            cmd += url_input_args(self.file.get("audio_headers")) + ["-copyts", "-i", aurl]
        cmd += ["-map", "0:v:0"]
        for t in self.audio_tracks:
            cmd += ["-map", "1:a:0" if aurl else f"0:a:{t['i']}"]
        cmd += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"] + venc
        for n, t in enumerate(self.audio_tracks):
            a = t["args"]  # ["-c:a", X, "-ac", N, "-b:a", R] -> chỉ định riêng cho bản âm thanh thứ n
            cmd += [x if not x.startswith("-") else f"{x.split(':')[0]}:a:{n}" if x in ("-c:a", "-b:a") else f"{x}:a:{n}"
                    for x in a]
            cmd += [f"-metadata:s:a:{n}", f"language={t['lang'] if len(t['lang']) == 3 else 'und'}",
                    f"-disposition:a:{n}", "default" if n == 0 else "0"]
        cmd += ["-output_ts_offset", f"{mp4box.TS_OFFSET}", "-max_muxing_queue_size", "4096", "-f", "mp4",
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof+frag_discont+delay_moov", "out.mp4"]
        return cmd

    def set_init(self, init):
        if self.init is None:
            self.init = init
            self.ts = mp4box.timescales(init)
            self.vtrack = next(t for t, (_, h) in self.ts.items() if h == "vide")
            self.vshift = mp4box.elst_shift(init, self.vtrack) + mp4box.TS_OFFSET
        elif init != self.init:
            log.warning("[%s] init epoch mới khác init đầu (%d vs %d byte)", self.sid, len(init), len(self.init))

    def seg_at(self, pos):
        """Số thứ tự đoạn chứa giây pos."""
        import bisect
        return max(0, min(len(self.bounds) - 1, bisect.bisect_right(self.bounds, float(pos or 0)) - 1))

    def restart(self, k):
        if self.ep:
            self.ep.kill()
            shutil.rmtree(self.ep.dir, ignore_errors=True)
        self.epochs += 1
        self.ep = Epoch(self, k, self.epochs)
        log.info("[%s] epoch %d từ segment %d (%.2fs)", self.sid, self.epochs, k, self.bounds[k])

    def tick(self):
        with self.lock:
            if self.ep:
                self.ep.parse()
                ep = self.ep
                if (ep.ended and not ep.frags and ep.init is None and ep.proc.returncode not in (0, None)
                        and self.retry403 < 3 and not self.closed and "403" in ep.tail()):
                    self.retry403 += 1
                    log.info("[%s] nguồn trả 403 – mở lại lần %d", self.sid, self.retry403)
                    self.restart(ep.k0)
                    return
                if (ep.ended and not ep.frags and ep.init is None and ep.proc.returncode not in (0, None)
                        and ep.hwdec and not getattr(self, "hwdec_off", False) and not self.closed):
                    # giải mã VAAPI lỗi ngay (chưa ra init): chạy lại cùng đoạn bằng giải mã CPU
                    self.hwdec_off = True
                    n = encoders.hwdec_failed(self.vcodec)
                    log.warning("[%s] giải mã VAAPI lỗi (%s, lần %d) – chạy lại bằng CPU: %s", self.sid, self.vcodec, n,
                                ep.tail()[-200:])
                    self.restart(ep.k0)
                    return
                pu = self.ep.produced_until()
                req_t = self.bounds[min(self.last_req + 1, len(self.bounds) - 1)]
                self.ep.pause(pu is not None and pu > req_t + AHEAD)

    def close(self):
        self.closed = True
        with self.lock:
            if self.ep:
                self.ep.kill()
        shutil.rmtree(self.dir, ignore_errors=True)

    def encrypt(self, data, k):
        p = padding.PKCS7(128).padder()
        data = p.update(data) + p.finalize()
        e = Cipher(algorithms.AES(self.key), modes.CBC(k.to_bytes(16, "big"))).encryptor()
        return e.update(data) + e.finalize()

    def playlist(self):
        b = self.bounds
        durs = [(b[i + 1] if i + 1 < len(b) else self.duration) - b[i] for i in range(len(b))]
        durs[0] += b[0]
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS",
                 f"#EXT-X-TARGETDURATION:{int(max(durs) + 0.999)}", "#EXT-X-MEDIA-SEQUENCE:0",
                 '#EXT-X-MAP:URI="init.mp4"',
                 # khoá nằm sau URI riêng của app -> app đổi thành /tv/s/<sid>/key kèm Bearer; không có URL khoá công khai
                 f'#EXT-X-KEY:METHOD=AES-128,URI="hgvm-key://{self.sid}"']
        for i, d in enumerate(durs):
            lines += [f"#EXTINF:{d:.6f},", f"seg/{i}.m4s"]
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"
