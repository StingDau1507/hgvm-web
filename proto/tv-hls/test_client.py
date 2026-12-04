"""Kiểm thử server mẫu như một client HLS: tải tuần tự + tua ngẫu nhiên, giải mã AES-128, kiểm tra mốc tfdt,
tính liên tục và giải mã được (ffmpeg decode). Chạy trên host:  python3 -I test_client.py <sample> [mode] [số lần tua]"""
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import urllib.request

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mp4box  # noqa: E402

BASE = os.environ.get("PROTO_URL", "http://127.0.0.1:8091")
TOKEN = os.environ["PROTO_TOKEN"]


def req(path, data=None):
    r = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                               headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(r, timeout=60) as resp:
        return resp.read(), time.time() - t0


def dec(key, data, k):
    d = Cipher(algorithms.AES(key), modes.CBC(k.to_bytes(16, "big"))).decryptor()
    raw = d.update(data) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(raw) + u.finalize()


def tfdts(media, ts, vtrack):
    out = []
    for typ, off, size, _ in mp4box.boxes(media):
        if typ == "moof":
            out.append({vtrack: mp4box.first_pts(media[off:off + size], ts, vtrack, SHIFT[0])})
    return out


SHIFT = [0.0]


def decodable(init, media):
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(init + media)
        f.flush()
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-f", "null", "-"], capture_output=True, text=True)
        err = "\n".join(x for x in r.stderr.splitlines() if "non monotonically increasing dts" not in x).strip()
        return r.returncode == 0 and not err, err[:200]


def main():
    sample = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "auto"
    nseek = int(sys.argv[3]) if len(sys.argv) > 3 else 15
    raw, dt = req("/tv/play", {"sample": sample, "mode": mode, "keyuri": "rel"})
    info = json.loads(raw)
    print(f"play {dt*1000:.0f}ms", {k: info[k] for k in ("mode", "segments", "kf_source", "kf_secs", "duration")})
    sid = info["sid"]
    pl = req(info["playlist"])[0].decode()
    segs, durs = [], []
    for line in pl.splitlines():
        if line.startswith("#EXTINF:"):
            durs.append(float(line[8:].rstrip(",")))
        elif line.startswith("seg/"):
            segs.append(line)
    starts = [0.0]
    for d in durs[:-1]:
        starts.append(starts[-1] + d)
    print(f"playlist: {len(segs)} seg, tổng {sum(durs):.1f}s (duration {info['duration']:.1f}s)")
    key = req(f"/tv/s/{sid}/key")[0]
    init, dt = req(f"/tv/s/{sid}/init.mp4")
    ts = mp4box.timescales(init)
    vtrack = next(t for t, (_, h) in ts.items() if h == "vide")
    SHIFT[0] = mp4box.elst_shift(init, vtrack) + mp4box.TS_OFFSET
    print(f"init {len(init)}B {dt*1000:.0f}ms tracks={ts}")
    errors = []

    def fetch(k, check_decode=False):
        data, dt = req(f"/tv/s/{sid}/seg/{k}.m4s")
        media = dec(key, data, k)
        tf = tfdts(media, ts, vtrack)
        v0 = tf[0][vtrack]
        # mốc playlist: segment đầu tính từ 0 nên so với mốc thật (starts[k] chỉ lệch ở k=0)
        exp = starts[k] if k > 0 else None
        if exp is not None and abs(v0 - exp) > (0.06 if info["mode"] == "copy" else 0.26):
            errors.append(f"seg {k}: tfdt video {v0:.3f} != mốc playlist {exp:.3f}")
        if check_decode:
            okd, err = decodable(init, media)
            if not okd:
                errors.append(f"seg {k}: ffmpeg không giải mã được: {err}")
        vlast = tf[-1][vtrack]
        return dt, v0, vlast, len(media)

    # 1) phát tuần tự 6 segment đầu
    for k in range(min(6, len(segs))):
        dt, v0, vl, n = fetch(k, check_decode=(k < 2))
        print(f"  seg {k:4d} {dt*1000:6.0f}ms tfdt {v0:8.3f}..{vl:8.3f} {n/2**20:5.1f}MB")
    # 2) tua ngẫu nhiên: mỗi lần lấy 2 segment liên tiếp
    random.seed(int(time.time()))
    lat = []
    for i in range(nseek):
        k = random.randrange(0, len(segs) - 1)
        dt, v0, vl, n = fetch(k, check_decode=(i < 5))
        dt2, w0, _, _ = fetch(k + 1)
        lat.append(dt)
        print(f"  tua -> seg {k:4d} ({starts[k]:7.1f}s) lần đầu {dt*1000:6.0f}ms, seg kế {dt2*1000:5.0f}ms "
              f"tfdt {v0:.3f}/{w0:.3f}")
    # 3) segment cuối
    k = len(segs) - 1
    dt, v0, vl, n = fetch(k, check_decode=True)
    print(f"  seg cuối {k} {dt*1000:.0f}ms tfdt {v0:.3f}..{vl:.3f} (duration {info['duration']:.1f})")
    st = json.loads(req("/tv/stats")[0])
    me = next(s for s in st["sessions"] if s["sid"] == sid)
    req(f"/tv/s/{sid}/stop", {})
    print("stats:", {k: me[k] for k in ("encoder", "epochs", "init_mismatch", "late_start", "wait_ms_avg", "wait_ms_max")})
    if lat:
        lat.sort()
        print(f"độ trễ tua: trung vị {lat[len(lat)//2]*1000:.0f}ms, tối đa {lat[-1]*1000:.0f}ms")
    print("LỖI:" if errors else "ĐẠT: không lỗi mốc/giải mã", *errors[:10], sep="\n  ")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
