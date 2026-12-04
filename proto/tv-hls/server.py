"""GĐ0 – server mẫu HLS VOD + AES-128 cho app Android TV.

KHÔNG phải code production: độc lập với app/ (chỉ mượn app.stream.encoders khi chạy trong image hgvm-movie),
chạy ở container riêng (hgvm-tvproto), cổng riêng, xác thực bằng 1 token tĩnh.

Ý tưởng chính (xem docs/android-tv-plan.md mục 2.3):
- Mốc segment biết trước: remux = keyframe thật (khối Cues của MKV), chuyển mã = đều 4 s (ép keyframe).
- ffmpeg xuất MỘT file fMP4 liên tục cho mỗi epoch: frag_keyframe -> mỗi GOP là 1 fragment (moof+mdat),
  delay_moov+frag_discont -> tfdt là thời gian tuyệt đối. Server tự đọc dần file, ghép các fragment có tfdt video
  nằm trong [B_k, B_k+1) thành segment k -> không phụ thuộc quy tắc cắt của muxer hls/segment.
- Client xin segment ngoài vùng ffmpeg đang tạo -> khởi động lại ffmpeg ở mốc B_k (epoch mới).
- Segment mã hoá AES-128-CBC (PKCS7), IV = số thứ tự segment (mặc định của HLS khi không ghi IV).
"""
import asyncio
import contextlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

sys.path.insert(0, os.path.dirname(__file__))
import keyframes as kfmod  # noqa: E402
import mp4box  # noqa: E402

TOKEN = os.environ.get("PROTO_TOKEN") or ""
CACHE = os.environ.get("PROTO_CACHE", "/tmp/tvproto")
SAMPLES = json.load(open(os.path.join(os.path.dirname(__file__), "samples.json"), encoding="utf-8"))
AHEAD = float(os.environ.get("PROTO_AHEAD", "120"))  # giây ffmpeg được chạy trước đoạn client đã xin
EPS = 0.05  # remux: mốc là pts keyframe thật, chỉ sai số làm tròn
EPS_TRANSCODE = 0.25  # chuyển mã: keyframe rơi vào khung hình đầu tiên sau mốc (≤ 1 khung)
RESTART_GAP = 3  # xin segment xa hơn đoạn đang tạo > 3 segment -> khởi động lại

try:  # chạy trong image hgvm-movie: dùng bộ dò encoder của app
    sys.path.insert(0, "/app")
    from app.stream import encoders  # type: ignore
except Exception:  # pragma: no cover
    encoders = None

LOG = []


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    LOG.append(line)
    del LOG[:-500]
    print(line, flush=True)


def ffprobe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=index,codec_type,codec_name,pix_fmt,height,channels",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout)


class Epoch:
    def __init__(self, sess, k):
        self.sess, self.k0 = sess, k
        self.n = sess.epochs
        self.dir = os.path.join(sess.dir, f"e{self.n}")
        os.makedirs(self.dir, exist_ok=True)
        self.out = os.path.join(self.dir, "out.mp4")
        self.frags = []          # [(tfdt_video, offset, size)]
        self.pos = 0             # đã phân tích tới byte này
        self.pending = None      # moof đang chờ mdat: (t, off)
        self.init = None
        self.ended = False
        self.t_start = time.time()
        self.first_ready = None
        self.stopped = False
        cmd = sess.build_cmd(k)
        self.cmd = cmd
        self.logf = open(os.path.join(self.dir, "ffmpeg.log"), "wb")
        self.proc = subprocess.Popen(cmd, cwd=self.dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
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
                    if typ in ("moof",):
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
                        chunk = f.read(bsize)
                        self.init = (self.init or b"") + chunk
                        if typ == "moov":
                            self.sess.set_init(self.init)
                    self.pos = off + bsize
                    f.seek(self.pos)
        if not running and self.proc.poll() is not None and self.pos >= size:
            if not self.ended:
                self.ended = True
                rc = self.proc.returncode
                if rc not in (0, None) and not self.sess.closed:
                    log(f"[{self.sess.sid}] e{self.n} ffmpeg thoát mã {rc}: {self.tail()}")

    def tail(self):
        try:
            with open(os.path.join(self.dir, "ffmpeg.log"), "rb") as f:
                return f.read()[-300:].decode(errors="replace").strip()
        except Exception:
            return ""

    def produced_until(self):
        """Thời điểm (tfdt) fragment cuối đã xong."""
        return self.frags[-1][0] if self.frags else None

    def seg_ready(self, k):
        b = self.sess.bounds
        end = b[k + 1] if k + 1 < len(b) else None
        if end is None:
            return self.ended
        return self.ended or any(t is not None and t >= end - self.sess.eps for t, _, _ in self.frags[-3:])


    def seg_bytes(self, k):
        b = self.sess.bounds
        eps = self.sess.eps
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
        """Epoch này có thể (hoặc sắp) cung cấp segment k không."""
        if k < self.k0:
            return False
        pu = self.produced_until()
        b = self.sess.bounds
        if pu is None:
            return k <= self.k0 + RESTART_GAP
        if self.ended:
            return True
        # segment chứa thời điểm pu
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
    def __init__(self, sample, mode, audio):
        self.sid = "p_" + secrets.token_urlsafe(9)
        self.sample = sample
        self.path = sample["path"]
        self.key = os.urandom(16)
        self.dir = os.path.join(CACHE, self.sid)
        os.makedirs(self.dir, exist_ok=True)
        info = ffprobe(self.path)
        self.duration = float(info["format"]["duration"])
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        self.vcodec, self.pix, self.height = v.get("codec_name"), v.get("pix_fmt") or "", v.get("height") or 1080
        self.audio_streams = [s for s in info["streams"] if s["codec_type"] == "audio"]
        self.audio = audio if audio is not None and audio < len(self.audio_streams) else (0 if self.audio_streams else None)
        if mode == "auto":
            mode = "copy" if self.vcodec in ("h264", "hevc") and not (self.vcodec == "h264" and "10" in self.pix) else "transcode"
        self.mode = mode
        self.eps = EPS if mode == "copy" else EPS_TRANSCODE
        t0 = time.time()
        if mode == "copy":
            self.kf_source, self.kf = kfmod.keyframes(self.path)
            self.bounds = kfmod.boundaries(self.kf, self.duration, 6.0)
        else:
            self.kf_source, self.kf = "uniform", None
            self.bounds = kfmod.uniform_boundaries(self.duration, 4.0)
        self.kf_secs = round(time.time() - t0, 2)
        self.encoder = None
        self.init = None
        self.init_mismatch = 0
        self.ts, self.vtrack, self.vshift = None, None, 0.0
        self.epochs = 0
        self.ep = None
        self.lock = threading.Lock()
        self.closed = False
        self.last_req = 0
        self.last_access = time.time()
        self.stats = {"restarts": [], "served": 0, "bytes": 0, "late_start": 0, "seg_wait_ms": []}
        log(f"[{self.sid}] {sample['label']} mode={mode} vcodec={self.vcodec} {self.pix} kf={self.kf_source} "
            f"({self.kf_secs}s) segs={len(self.bounds)} dur={self.duration:.0f}")

    # ---------- ffmpeg ----------
    def build_cmd(self, k):
        b = self.bounds[k]
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-y"]
        pre, venc = [], []
        if self.mode == "copy":
            venc = ["-c:v", "copy"] + (["-tag:v", "hvc1"] if self.vcodec == "hevc" else [])
            if k > 0:
                nxt = next((t for t in self.kf if t > b + 1e-3), b + 1)
                # ffmpeg trừ ~0.13 s khi luồng có B-frame -> cộng bù; rơi vào keyframe trước cũng vô hại (bỏ fragment thừa)
                ss = b + min(0.14, (nxt - b) / 2)
                cmd += ["-ss", f"{ss:.3f}", "-noaccurate_seek"]
        else:
            if encoders:
                self.encoder = self.encoder or encoders.detect()
                venc, pre = encoders.video_args(self.encoder, min(self.height, 1080), self.height, 6000,
                                                False, keyint_s=4)
            else:
                self.encoder = "libx264"
                venc = ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "6000k", "-maxrate", "8000k", "-bufsize", "12000k",
                        "-force_key_frames", "expr:gte(t,n_forced*4)", "-sc_threshold", "0", "-pix_fmt", "yuv420p"]
            # Thử nghiệm: trong biểu thức force_key_frames, t tính từ điểm -ss (không phải mốc tuyệt đối của -copyts)
            # -> giữ nguyên gte(t,n_forced*4): keyframe tại khung hình đầu tiên >= B_k + 4n, không trôi.
            cmd = cmd[:6] + pre + cmd[6:]
            if k > 0:
                cmd += ["-ss", f"{b:.3f}"]
        cmd += ["-copyts", "-i", self.path, "-map", "0:v:0"]
        if self.audio is not None:
            cmd += ["-map", f"0:a:{self.audio}"]
        cmd += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"] + venc
        if self.audio is not None:
            a = self.audio_streams[self.audio]
            if a.get("codec_name") == "aac" and (a.get("channels") or 2) <= 2 and self.mode == "copy":
                cmd += ["-c:a", "copy"]
            else:
                cmd += ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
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
            self.init_mismatch += 1
            log(f"[{self.sid}] CẢNH BÁO: init epoch mới khác init đầu ({len(init)} vs {len(self.init)} byte)")

    def restart(self, k):
        if self.ep:
            self.ep.kill()
            shutil.rmtree(self.ep.dir, ignore_errors=True)
        self.epochs += 1
        self.ep = Epoch(self, k)
        self.stats["restarts"].append({"k": k, "t": round(self.bounds[k], 2), "at": time.strftime("%H:%M:%S")})
        log(f"[{self.sid}] epoch {self.epochs} từ segment {k} ({self.bounds[k]:.2f}s)")

    def tick(self):
        with self.lock:
            if self.ep:
                self.ep.parse()
                pu = self.ep.produced_until()
                req_t = self.bounds[min(self.last_req + 1, len(self.bounds) - 1)]
                self.ep.pause(pu is not None and pu > req_t + AHEAD)

    def close(self):
        self.closed = True
        with self.lock:
            if self.ep:
                self.ep.kill()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---------- dữ liệu ----------
    def encrypt(self, data, k):
        iv = k.to_bytes(16, "big")
        p = padding.PKCS7(128).padder()
        data = p.update(data) + p.finalize()
        e = Cipher(algorithms.AES(self.key), modes.CBC(iv)).encryptor()
        return e.update(data) + e.finalize()

    def playlist(self, keyuri):
        b = self.bounds
        durs = [(b[i + 1] if i + 1 < len(b) else self.duration) - b[i] for i in range(len(b))]
        durs[0] += b[0]  # segment đầu tính từ 0
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS",
                 f"#EXT-X-TARGETDURATION:{int(max(durs) + 0.999)}", "#EXT-X-MEDIA-SEQUENCE:0",
                 '#EXT-X-MAP:URI="init.mp4"',
                 f'#EXT-X-KEY:METHOD=AES-128,URI="{keyuri}"']
        for i, d in enumerate(durs):
            lines += [f"#EXTINF:{d:.6f},", f"seg/{i}.m4s"]
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"


SESSIONS = {}


def auth(request):
    h = request.headers.get("authorization", "")
    return TOKEN and secrets.compare_digest(h, "Bearer " + TOKEN)


def need_auth(fn):
    async def w(request):
        if not auth(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await fn(request)
    return w


def sess_of(request):
    s = SESSIONS.get(request.path_params["sid"])
    if not s or s.closed:
        return None
    s.last_access = time.time()
    return s


@need_auth
async def samples(request):
    return JSONResponse([{k: v for k, v in x.items() if k != "path"} for x in SAMPLES])


@need_auth
async def play(request):
    d = await request.json()
    sample = next((x for x in SAMPLES if x["id"] == d.get("sample")), None)
    if not sample:
        return JSONResponse({"error": "không có mẫu này"}, status_code=404)
    loop = asyncio.get_running_loop()
    s = await loop.run_in_executor(None, Session, sample, d.get("mode") or "auto", d.get("audio"))
    SESSIONS[s.sid] = s
    keyuri = d.get("keyuri") or "scheme"
    return JSONResponse({"sid": s.sid, "playlist": f"/tv/s/{s.sid}/media.m3u8?keyuri={keyuri}", "mode": s.mode,
                         "duration": s.duration, "segments": len(s.bounds), "kf_source": s.kf_source,
                         "kf_secs": s.kf_secs, "label": sample["label"]})


@need_auth
async def media(request):
    s = sess_of(request)
    if not s:
        return JSONResponse({"error": "hết phiên"}, status_code=404)
    k = request.query_params.get("keyuri", "scheme")
    uri = "key" if k == "rel" else f"hgvm-key://{s.sid}"
    return PlainTextResponse(s.playlist(uri), media_type="application/vnd.apple.mpegurl",
                             headers={"Cache-Control": "no-store"})


async def _wait(s, k, timeout=25.0):
    """Đảm bảo epoch hiện tại phủ segment k (khởi động lại nếu cần) và segment k đã xong."""
    t0 = time.time()
    with s.lock:
        s.last_req = k
        if not s.ep or not s.ep.covers(k):
            s.restart(k)
        ep = s.ep
        ep.pause(False)
    while True:
        with s.lock:
            ep.parse()
            if ep is not s.ep:
                return None, "epoch"
            if k < 0 or ep.seg_ready(k):
                if ep.first_ready is None:
                    ep.first_ready = time.time()
                    s.stats["restarts"][-1]["first_ms"] = int((ep.first_ready - ep.t_start) * 1000)
                s.stats["seg_wait_ms"].append(int((time.time() - t0) * 1000))
                del s.stats["seg_wait_ms"][:-200]
                return ep, None
            if ep.ended:
                return ep, None
        if time.time() - t0 > timeout:
            return None, "timeout"
        await asyncio.sleep(0.1)


@need_auth
async def init_seg(request):
    s = sess_of(request)
    if not s:
        return JSONResponse({"error": "hết phiên"}, status_code=404)
    t0 = time.time()
    while s.init is None:
        if not s.ep:
            with s.lock:
                s.restart(0)
        s.tick()
        if time.time() - t0 > 25:
            return Response(status_code=503, headers={"Retry-After": "1"})
        await asyncio.sleep(0.1)
    return Response(s.init, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@need_auth
async def segment(request):
    s = sess_of(request)
    if not s:
        return JSONResponse({"error": "hết phiên"}, status_code=404)
    k = int(request.path_params["k"])
    if k < 0 or k >= len(s.bounds):
        return Response(status_code=404)
    for _ in range(3):
        ep, err = await _wait(s, k)
        if err == "epoch":
            # epoch bị thay bởi request mới hơn (client đã tua đi chỗ khác): request cũ KHÔNG được khởi động lại
            # ffmpeg về chỗ của nó, nếu không hai request luân phiên giết epoch của nhau (thấy trên TV: 363<->368).
            if s.last_req != k:
                return Response(status_code=503, headers={"Retry-After": "1"})
            continue
        break
    if not ep:
        return Response(status_code=503, headers={"Retry-After": "1"})
    data = ep.seg_bytes(k)
    if data is None:
        log(f"[{s.sid}] segment {k} rỗng (epoch k0={ep.k0}, mốc {s.bounds[k]:.3f}, frags={[round(t, 3) for t, _, _ in ep.frags[:8]]}) cmd={' '.join(ep.cmd[-30:])}")
        return Response(status_code=503, headers={"Retry-After": "1"})
    first = next(t for t, o, sz in ep.frags if t is not None and t >= s.bounds[k] - s.eps)
    if abs(first - s.bounds[k]) > s.eps and k > 0:
        s.stats["late_start"] += 1
        log(f"[{s.sid}] LỆCH MỐC seg {k}: fragment đầu {first:.3f} vs mốc {s.bounds[k]:.3f}")
    s.stats["served"] += 1
    s.stats["bytes"] += len(data)
    return Response(s.encrypt(data, k), media_type="video/mp4", headers={"Cache-Control": "no-store"})


@need_auth
async def key(request):
    s = sess_of(request)
    if not s:
        return JSONResponse({"error": "hết phiên"}, status_code=404)
    return Response(s.key, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@need_auth
async def stop(request):
    s = SESSIONS.pop(request.path_params["sid"], None)
    if s:
        s.close()
    return JSONResponse({"ok": True})


@need_auth
async def stats(request):
    out = []
    for s in SESSIONS.values():
        w = s.stats["seg_wait_ms"]
        out.append({"sid": s.sid, "label": s.sample["label"], "mode": s.mode, "encoder": s.encoder,
                    "segments": len(s.bounds), "epochs": s.epochs, "init_mismatch": s.init_mismatch,
                    "kf": s.kf_source, "restarts": s.stats["restarts"][-20:], "served": s.stats["served"],
                    "mb": round(s.stats["bytes"] / 2**20, 1), "late_start": s.stats["late_start"],
                    "wait_ms_avg": int(sum(w) / len(w)) if w else None, "wait_ms_max": max(w) if w else None,
                    "paused": bool(s.ep and s.ep.stopped)})
    return JSONResponse({"sessions": out, "reports": REPORTS[-20:], "log": LOG[-60:]})


REPORTS = []


@need_auth
async def report(request):
    """App gửi kết quả tự kiểm tra (tua ngẫu nhiên, khả năng thiết bị) – lưu vào cache/reports.jsonl."""
    d = await request.json()
    d["_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    d["_ip"] = request.client.host if request.client else None
    REPORTS.append(d)
    del REPORTS[:-200]
    with open(os.path.join(CACHE, "reports.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(d, ensure_ascii=False) + "\n")
    log(f"REPORT {d.get('kind')} từ {d['_ip']}: {json.dumps(d, ensure_ascii=False)[:300]}")
    return JSONResponse({"ok": True})


async def apk(request):
    """Tải APK thử nghiệm để cài bằng app Downloader trên TV (chỉ trong LAN)."""
    p = os.path.join(CACHE, "hgvm-tvproto.apk")
    if not os.path.exists(p):
        return PlainTextResponse("chưa có apk", status_code=404)
    from starlette.responses import FileResponse
    return FileResponse(p, media_type="application/vnd.android.package-archive", filename="hgvm-tvproto.apk")


async def health(request):
    return PlainTextResponse("ok")


async def janitor():
    while True:
        await asyncio.sleep(1)
        for s in list(SESSIONS.values()):
            if time.time() - s.last_access > 300:
                log(f"[{s.sid}] đóng do bỏ không")
                SESSIONS.pop(s.sid, None)
                s.close()
            else:
                s.tick()


@contextlib.asynccontextmanager
async def lifespan(app):
    os.makedirs(CACHE, exist_ok=True)
    if not TOKEN:
        log("CẢNH BÁO: chưa đặt PROTO_TOKEN – mọi request sẽ bị từ chối")
    task = asyncio.get_running_loop().create_task(janitor())
    yield
    task.cancel()
    for s in list(SESSIONS.values()):
        s.close()


app = Starlette(routes=[
    Route("/healthz", health),
    Route("/tv/samples", samples),
    Route("/tv/play", play, methods=["POST"]),
    Route("/tv/stats", stats),
    Route("/tv/report", report, methods=["POST"]),
    Route("/tv/apk", apk),
    Route("/apk", apk),
    Route("/tv/s/{sid}/media.m3u8", media),
    Route("/tv/s/{sid}/init.mp4", init_seg),
    Route("/tv/s/{sid}/key", key),
    Route("/tv/s/{sid}/seg/{k:int}.m4s", segment),
    Route("/tv/s/{sid}/stop", stop, methods=["POST"]),
], lifespan=lifespan)
