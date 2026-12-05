"""Phiên phát: chạy ffmpeg tạo fMP4 (remux hoặc chuyển mã), mã hoá AES-GCM từng segment theo khoá riêng của phiên.

Trình duyệt không bao giờ thấy đường dẫn file, không có link .mp4/.m3u8 nào để bắt:
mỗi segment chỉ tải được bằng fetch() kèm cookie đăng nhập + token ngắn hạn trong header,
và dữ liệu trả về đã mã hoá – khoá chỉ nằm trong bộ nhớ của trang đang phát.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import config, db, security
from . import encoders

log = logging.getLogger("hgvm.stream")

QUALITY_LADDER = [(2160, 16000), (1080, 6000), (720, 3000), (480, 1200)]
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}


class StreamError(Exception):
    def __init__(self, status, message, data=None):
        super().__init__(message)
        self.status, self.message, self.data = status, message, data


def _jl(s, d):
    try:
        return json.loads(s) if s else d
    except Exception:
        return d


def decide(f, caps, remote, user, quality):
    """Quyết định phát gốc (remux) hay chuyển mã. f: dict hàng files."""
    caps = caps or {}
    vcodec, pix = (f.get("vcodec") or "").lower(), (f.get("pix_fmt") or "")
    ten_bit = "10" in pix or "12" in pix
    hdr = (f.get("color_transfer") or "") in HDR_TRANSFERS
    src_h = f.get("height") or 1080
    src_kbps = int((f.get("bitrate") or 0) / 1000) or None
    can_copy = False
    reason = ""
    if vcodec == "h264":
        can_copy = not ten_bit and "4:4:4" not in (f.get("vprofile") or "") and "10" not in (f.get("vprofile") or "")
        reason = "H.264 phát thẳng" if can_copy else "H.264 10-bit cần chuyển mã"
    elif vcodec == "hevc":
        can_copy = bool(caps.get("hevc10") if ten_bit else caps.get("hevc"))
        reason = "HEVC phát thẳng" if can_copy else "Thiết bị không giải mã được HEVC" + (" 10-bit" if ten_bit else "")
    else:
        reason = f"{vcodec or 'không rõ'} cần chuyển mã"
    max_h = int(caps.get("maxh") or 2160)
    target_h = None
    if quality and quality not in ("auto", "original"):
        target_h = int(quality)
    elif remote:
        limit_h = int(user.get("max_remote_height") or 1080)
        if src_h > limit_h or (src_kbps and src_kbps > config.settings.remote_max_bitrate):
            target_h = min(limit_h, 1080)
    # chỉ hạ vì trần maxh của thiết bị (không phải chọn tay / giới hạn xem từ xa)
    by_cap = src_h > max_h and target_h is None
    if src_h > max_h:
        target_h = min(target_h or max_h, max_h)
    if by_cap and can_copy and src_h <= 1080 and src_kbps and src_kbps <= config.settings.saver_remux_kbps:
        # 05/12/2026: thiết bị xin trần thấp hơn gốc (vd app ĐT "Tiết kiệm dữ liệu 4G" -> maxh 720) nhưng bản gốc ≤1080p
        # đã nhẹ (≤ HGVM_SAVER_REMUX_KBPS, mặc định 3000): phát gốc – nhanh hơn (không chuyển mã), tốn thêm ít dữ liệu.
        # ≤1080p: mọi thiết bị giải được (Caps app tối thiểu 1080) – maxh thấp hơn chỉ là chế độ tiết kiệm.
        reason = f"Giữ bản gốc {src_h}p (bitrate thấp {src_kbps} kb/s)"
        target_h = None
    if target_h and target_h < src_h:
        can_copy = False
        reason = f"Hạ chất lượng xuống {target_h}p"
    if hdr and not can_copy:
        reason += " (tone-map HDR→SDR)"
    height = target_h or min(src_h, 2160)
    kbps = next((k for h, k in QUALITY_LADDER if height >= h), 1200)
    if height < 480:
        kbps = 1000
    if src_kbps:
        kbps = min(kbps, max(800, int(src_kbps * 1.1)))
    return {"vcopy": can_copy, "height": height, "kbps": kbps, "hdr": hdr and not can_copy, "reason": reason}


def _hevc_codec(c: bytes):
    """hvcC -> 'hvc1.2.4.L120.B0' (ISO/IEC 14496-15 Annex E)."""
    b1 = c[1]
    space, tier, prof = (b1 >> 6) & 3, (b1 >> 5) & 1, b1 & 0x1F
    compat = int.from_bytes(c[2:6], "big")
    rev = int(f"{compat:032b}"[::-1], 2)
    cons = list(c[6:12])
    while cons and cons[-1] == 0:
        cons.pop()
    level = c[12]
    s = f"hvc1.{'' if space == 0 else 'ABC'[space - 1]}{prof}.{rev:X}.{'H' if tier else 'L'}{level}"
    if cons:
        s += "." + ".".join(f"{x:X}" for x in cons)
    return s


def codecs_from_init(data: bytes):
    parts = []
    i = data.find(b"avcC")
    if i > 0 and len(data) > i + 8:
        parts.append(f"avc1.{data[i + 5]:02x}{data[i + 6]:02x}{data[i + 7]:02x}")
    else:
        i = data.find(b"hvcC")
        if i > 0 and len(data) > i + 4 + 13:
            parts.append(_hevc_codec(data[i + 4:i + 4 + 13]))
    if not parts:
        return None
    j = data.find(b"esds")
    if j > 0:
        # tìm DecoderSpecificInfo (tag 0x05) -> audio object type
        k = data.find(b"\x05", j + 4)
        aot = 2
        try:
            seg = data[j:j + 80]
            idx = seg.find(b"\x05\x80\x80\x80")
            if idx >= 0:
                aot = seg[idx + 5] >> 3
            else:
                idx = seg.rfind(b"\x05")
                if idx >= 0:
                    aot = seg[idx + 2] >> 3
        except IndexError:
            pass
        parts.append(f"mp4a.40.{aot or 2}")
    elif b"Opus" in data or b"dOps" in data:
        parts.append("opus")
    return ",".join(parts)


class Session:
    def __init__(self, sid, user, frow, title_id, episode_id, plan, audio_idx, plain, ip, remote):
        self.sid, self.user_id, self.title_id, self.episode_id = sid, user["id"], title_id, episode_id
        self.file = frow
        # nguồn AIOStreams: đọc thẳng URL HTTP(S) (kèm header riêng của nguồn); còn lại là file trong thư viện NAS
        self.path = frow.get("url") or os.path.join(config.settings.roots[frow["root_key"]], frow["rel_path"])
        self.url_headers = frow.get("headers") if frow.get("url") else None
        self.plan = plan
        self.audio_idx = audio_idx
        self.plain = plain
        self.key = os.urandom(32)
        self.aes = AESGCM(self.key)
        self.ip, self.remote = ip, remote
        self.dir = os.path.join(config.settings.cache_dir, "streams", sid)
        self.epoch = 0
        self.start_pos = 0.0
        self.proc = None
        self.stopped_proc = False
        self.created = time.time()
        self.last_access = time.time()
        self.client_pos = 0.0
        self.paused = False
        self.bytes = 0
        self.served = set()
        self.encoder = None
        self.lock = threading.Lock()
        self.play_id = None
        self.closed = False
        self.audio = _jl(frow.get("audio"), [])

    # ---------- ffmpeg ----------
    def ep_dir(self, epoch=None):
        return os.path.join(self.dir, f"e{epoch or self.epoch}")

    def build_cmd(self, pos):
        s = config.settings
        plan = self.plan
        pre, post = [], []
        cmd = [s.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "warning", "-y"]
        self.hwdec = False
        if plan["vcopy"]:
            venc = ["-c:v", "copy"] + (["-tag:v", "hvc1"] if (self.file.get("vcodec") == "hevc") else [])
        else:
            self.encoder = encoders.detect()
            self.hwdec = not getattr(self, "hwdec_off", False) and \
                encoders.hwdec_ok(self.encoder, self.file.get("vcodec"), plan["hdr"])
            venc, pre = encoders.video_args(self.encoder, plan["height"], self.file.get("height"), plan["kbps"], plan["hdr"],
                                            hwdec=self.hwdec)
            # khoá keyframe theo thời gian tương đối để không bị dồn keyframe khi -copyts
            venc = [("expr:if(isnan(prev_forced_t),1,gte(t,prev_forced_t+4))" if a.startswith("expr:") else a) for a in venc]
        cmd += pre
        if pos > 0.5:
            cmd += ["-ss", f"{pos:.3f}"]
            if plan["vcopy"]:
                cmd += ["-noaccurate_seek"]
        if (self.file.get("container") or "").startswith("avi"):
            cmd += ["-fflags", "+genpts"]
        if self.file.get("url"):
            from ..library.probe import url_input_args
            cmd += url_input_args(self.url_headers)
        cmd += ["-copyts", "-i", self.path]
        a = next((x for x in self.audio if x["i"] == self.audio_idx), None)
        aurl = self.file.get("audio_url")   # YouTube: hình và tiếng là 2 luồng riêng
        if aurl:
            from ..library.probe import url_input_args
            if pos > 0.5:
                cmd += ["-ss", f"{pos:.3f}"]
            cmd += url_input_args(self.file.get("audio_headers")) + ["-copyts", "-i", aurl]
        cmd += ["-map", "0:v:0"]
        if a is not None:
            cmd += ["-map", "1:a:0" if aurl else f"0:a:{a['i']}"]
        cmd += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"] + venc
        if a is not None:
            if a.get("codec") == "aac" and (a.get("channels") or 2) <= 2:
                cmd += ["-c:a", "copy"]
            else:
                cmd += ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
        cmd += ["-max_muxing_queue_size", "4096", "-f", "hls", "-hls_time", "6" if plan["vcopy"] else "4",
                # đoạn đầu ngắn (cắt ở khung khoá đầu tiên sau 1 giây): tua/mở phim hiện hình sớm hơn, nhất là trên điện thoại
                "-hls_init_time", "1",
                "-hls_playlist_type", "event", "-hls_list_size", "0", "-hls_segment_type", "fmp4",
                # Ghi mốc tuyệt đối (-copyts) thẳng vào tfdt. Mặc định mov muxer đưa độ lệch vào edit list rỗng,
                # MSE của Chrome bỏ qua edit list -> sau khi tua dữ liệu bị đặt về ~0s và video đứng hình.
                "-hls_segment_options", "movflags=+frag_discont",
                "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", "s%05d.m4s",
                "-start_number", "0", "-master_pl_name", "master.m3u8", "p.m3u8"]
        return cmd

    def start(self, pos):
        with self.lock:
            self._kill()
            self.epoch += 1
            d = self.ep_dir()
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
            self.start_pos = max(0.0, float(pos))
            self.client_pos = self.start_pos
            self._spawn(d)
            # dọn epoch cũ
            for name in os.listdir(self.dir):
                if name.startswith("e") and name != f"e{self.epoch}":
                    shutil.rmtree(os.path.join(self.dir, name), ignore_errors=True)
            return self.epoch

    def _spawn(self, d):
        cmd = self.build_cmd(self.start_pos)
        self.cmd = cmd
        self.logf = open(os.path.join(d, "ffmpeg.log"), "wb")
        self.proc = subprocess.Popen(cmd, cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self.logf)
        self.stopped_proc = False

    def _hwdec_fallback(self):
        """ffmpeg lỗi khi giải mã VAAPI và chưa ra init.mp4 -> chạy lại CÙNG epoch/vị trí bằng giải mã CPU (người xem
        chỉ chờ thêm ~1 s). Trả True nếu đã chạy lại."""
        if not getattr(self, "hwdec", False) or getattr(self, "hwdec_off", False) or self.closed:
            return False
        d = self.ep_dir()
        if os.path.exists(os.path.join(d, "init.mp4")):
            return False
        with self.lock:
            if self.proc is None or self.proc.poll() in (None, 0) or not self.hwdec:
                return False
            try:
                with open(os.path.join(d, "ffmpeg.log"), "rb") as f:
                    tail = f.read()[-300:].decode(errors="ignore").strip()
            except Exception:
                tail = ""
            n = encoders.hwdec_failed(self.file.get("vcodec"))
            log.warning("[%s] giải mã VAAPI lỗi (%s, lần %d) – chạy lại bằng CPU: %s", self.sid,
                        self.file.get("vcodec"), n, tail[-200:])
            self.hwdec_off = True
            self._kill()
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
            self._spawn(d)
        return True

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                if self.stopped_proc:
                    self.proc.send_signal(signal.SIGCONT)
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        if getattr(self, "logf", None):
            try:
                self.logf.close()
            except Exception:
                pass

    def close(self):
        self.closed = True
        with self.lock:
            self._kill()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---------- trạng thái ----------
    def playlist(self, epoch=None):
        p = os.path.join(self.ep_dir(epoch), "p.m3u8")
        durs, ended = [], False
        try:
            with open(p) as f:
                for line in f:
                    if line.startswith("#EXTINF:"):
                        durs.append(float(line[8:].split(",")[0]))
                    elif line.startswith("#EXT-X-ENDLIST"):
                        ended = True
        except FileNotFoundError:
            pass
        return durs, ended

    def codecs(self):
        """Chuỗi codec cho MediaSource. Ưu tiên đọc trực tiếp từ init.mp4 (luôn có trước segment đầu)."""
        try:
            with open(os.path.join(self.ep_dir(), "init.mp4"), "rb") as f:
                c = codecs_from_init(f.read())
                if c:
                    return c
        except FileNotFoundError:
            pass
        try:
            with open(os.path.join(self.ep_dir(), "master.m3u8")) as f:
                m = re.search(r'CODECS="([^"]+)"', f.read())
                return m.group(1) if m else None
        except FileNotFoundError:
            return None

    def failed(self):
        if self.proc and self.proc.poll() not in (None, 0):
            if self._hwdec_fallback():
                return None
            try:
                with open(os.path.join(self.ep_dir(), "ffmpeg.log"), "rb") as f:
                    return f.read()[-600:].decode(errors="ignore") or f"ffmpeg thoát mã {self.proc.returncode}"
            except Exception:
                return f"ffmpeg thoát mã {self.proc.returncode}"
        return None

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def produced_end(self):
        durs, _ = self.playlist()
        return self.start_pos + sum(durs)

    def throttle(self):
        """Tạm dừng ffmpeg khi đã làm trước quá xa, chạy tiếp khi người xem đuổi kịp; dọn segment đã qua."""
        if not self.running():
            return
        ahead = self.produced_end() - self.client_pos
        try:
            if not self.stopped_proc and ahead > config.settings.max_ahead_seconds + 120:
                self.proc.send_signal(signal.SIGSTOP)
                self.stopped_proc = True
            elif self.stopped_proc and ahead < config.settings.max_ahead_seconds + 30:
                self.proc.send_signal(signal.SIGCONT)
                self.stopped_proc = False
        except ProcessLookupError:
            pass
        durs, _ = self.playlist()
        t = self.start_pos
        for n, dur in enumerate(durs):
            if t + dur < self.client_pos - 90 and (self.epoch, n) in self.served:
                try:
                    os.remove(os.path.join(self.ep_dir(), f"s{n:05d}.m4s"))
                except FileNotFoundError:
                    pass
            t += dur

    def resume_proc(self):
        if self.stopped_proc and self.running():
            try:
                self.proc.send_signal(signal.SIGCONT)
            except ProcessLookupError:
                pass
            self.stopped_proc = False

    # ---------- dữ liệu ----------
    def seal(self, data: bytes) -> bytes:
        if self.plain:
            return data
        iv = os.urandom(12)
        return iv + self.aes.encrypt(iv, data, self.sid.encode())

    def public(self):
        return {"sid": self.sid, "user_id": self.user_id, "title_id": self.title_id, "episode_id": self.episode_id,
                "file_id": self.file["id"], "mode": "remux" if self.plan["vcopy"] else "transcode",
                "encoder": None if self.plan["vcopy"] else self.encoder, "height": self.plan["height"],
                "reason": self.plan["reason"], "ip": self.ip, "remote": self.remote, "position": round(self.client_pos),
                "paused": self.paused, "started": int(self.created), "bytes": self.bytes, "throttled": self.stopped_proc}


class Manager:
    def __init__(self):
        self.sessions = {}
        self.kicked = {}  # sid -> lý do bị dừng (để thiết bị đó hiện thông báo rõ ràng)
        self._task = None

    def user_sessions(self, user_id, family=None):
        ids = set(family or ()) | {user_id}
        return [s for s in self.sessions.values() if s.user_id in ids and not s.closed]

    def transcodes(self):
        return [s for s in self.sessions.values() if not s.plan["vcopy"] and s.running()]

    def create(self, user, frow, title_id, episode_id, plan, audio_idx, plain, ip, remote, start):
        from .api import active_plays, limit_message
        limit = int(user.get("max_streams") or 2)
        from .. import access
        mine = self.user_sessions(user["id"], access.family_ids(user.get("account_id") or user["id"]))  # cả tài khoản (mọi hồ sơ)
        tv = active_plays(user["id"], "tv")  # luồng trên TV (dịch vụ hgvm-tv) cũng tính vào giới hạn
        # đóng phiên bỏ dở của chính người này (thường là tab cũ) thay vì chặn
        while mine and len(mine) + len(tv) >= limit:
            oldest = min(mine, key=lambda s: s.last_access)
            if time.time() - oldest.last_access <= 20:
                break
            self.close(oldest.sid)
            mine.remove(oldest)
        if len(mine) + len(tv) >= limit:
            streams = active_plays(user["id"])
            raise StreamError(429, limit_message(limit, streams), {"code": "stream_limit", "limit": limit, "streams": streams})
        if not plan["vcopy"] and len(self.transcodes()) >= config.settings.max_transcodes:
            raise StreamError(503, "Máy chủ đang chuyển mã quá nhiều phim cùng lúc, thử lại sau ít phút")
        sid = security.rand_id("s", 16)
        s = Session(sid, user, frow, title_id, episode_id, plan, audio_idx, plain, ip, remote)
        os.makedirs(s.dir, exist_ok=True)
        s.start(start)
        s.play_id = db.x("INSERT INTO plays(user_id,title_id,episode_id,file_id,started_at,ip,remote,mode) VALUES(?,?,?,?,?,?,?,?)",
                         (user["id"], title_id, episode_id, frow["id"], db.now(), ip, int(remote),
                          "remux" if plan["vcopy"] else "transcode")).lastrowid
        self.sessions[sid] = s
        return s

    def get(self, sid, user_id):
        s = self.sessions.get(sid)
        if not s or s.closed or s.user_id != user_id:
            if sid in self.kicked:
                raise StreamError(410, self.kicked[sid])
            raise StreamError(404, "Phiên xem đã kết thúc, hãy mở lại phim")
        s.last_access = time.time()
        return s

    def close(self, sid, reason=None):
        if reason:
            if len(self.kicked) > 200:
                self.kicked.clear()
            self.kicked[sid] = reason
        s = self.sessions.pop(sid, None)
        if s:
            s.close()
            if s.play_id:
                from .api import play_flush
                play_flush(s, ended=True)

    def close_user(self, user_id):
        for s in list(self.sessions.values()):
            if s.user_id == user_id:
                self.close(s.sid)

    async def wait_ready(self, s, n=0, timeout=25.0):
        """Đợi segment n (hoặc kết thúc). Trả về (durs, ended)."""
        t0 = time.time()
        epoch = s.epoch
        while True:
            durs, ended = s.playlist(epoch)
            if len(durs) > n or ended:
                return durs, ended
            err = s.failed()
            if err:
                raise StreamError(500, "Lỗi xử lý video: " + err.strip().splitlines()[-1][:200])
            if s.epoch != epoch:
                raise StreamError(409, "Đã tua sang vị trí khác")
            if not s.running() and not ended:
                durs, ended = s.playlist(epoch)
                if len(durs) > n:
                    return durs, ended
                return durs, True
            s.resume_proc()
            if time.time() - t0 > timeout:
                raise StreamError(504, "Máy chủ xử lý chậm, đang thử lại")
            await asyncio.sleep(0.15)

    def _stop_requests(self):
        """Dịch vụ TV (thành viên chọn thoát thiết bị từ TV) đánh dấu stop_req -> đóng luồng web tương ứng."""
        ids = {s.play_id: s for s in self.sessions.values() if s.play_id}
        if not ids:
            return
        for r in db.q(f"SELECT id, stop_req FROM plays WHERE stop_req IS NOT NULL AND id IN ({','.join('?' * len(ids))})", list(ids)):
            self.close(ids[r["id"]].sid, r["stop_req"])

    def cleanup_once(self):
        now = time.time()
        try:
            self._stop_requests()
        except Exception:  # noqa
            log.exception("stop requests")
        for s in list(self.sessions.values()):
            idle = now - s.last_access
            if idle > 90 or (s.paused and idle > 1800):
                log.info("close idle session %s", s.sid)
                self.close(s.sid)
                continue
            try:
                s.throttle()
            except Exception:  # noqa
                log.exception("throttle")

    async def loop(self):
        while True:
            try:
                await asyncio.to_thread(self.cleanup_once)
            except Exception:  # noqa
                log.exception("cleanup")
            await asyncio.sleep(2)

    def start_background(self):
        if self._task is None:
            self._task = asyncio.get_event_loop().create_task(self.loop())

    def shutdown(self):
        for sid in list(self.sessions):
            self.close(sid)
        shutil.rmtree(os.path.join(config.settings.cache_dir, "streams"), ignore_errors=True)


manager = Manager()
