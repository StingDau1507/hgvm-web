"""Kiểm thử dịch vụ TV như app: phát 1 phim/tập, tua ngẫu nhiên, giải mã AES-128, kiểm tra mốc + giải mã được,
phụ đề, tiến độ. Chạy trên host:  HGVM_TV_TOKEN=hgvmtv_... python3 -I tvsvc/test_tv.py <title_id> [episode_id] [số lần tua]"""
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mp4box  # noqa: E402

BASE = os.environ.get("HGVM_TV_URL", "http://127.0.0.1:8092")
TOKEN = os.environ["HGVM_TV_TOKEN"]
CAPS = json.loads(os.environ["HGVM_TV_CAPS"]) if os.environ.get("HGVM_TV_CAPS") else {"hevc": True, "hevc10": True, "maxh": 2160, "hdr": True, "aac_ch": 8, "ac3": True, "eac3": True}


def req(path, data=None, tries=30):
    for _ in range(tries):
        r = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                                   headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return resp.read(), time.time() - t0
        except urllib.error.HTTPError as e:
            if e.code == 503:
                time.sleep(1)
                continue
            raise RuntimeError(f"{path}: HTTP {e.code} {e.read()[:200]!r}")
    raise RuntimeError(f"{path}: 503 mãi")


def dec(key, data, k):
    d = Cipher(algorithms.AES(key), modes.CBC(k.to_bytes(16, "big"))).decryptor()
    raw = d.update(data) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(raw) + u.finalize()


def decodable(init, media):
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(init + media)
        f.flush()
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-f", "null", "-"], capture_output=True, text=True)
        err = "\n".join(x for x in r.stderr.splitlines() if "non monotonically increasing dts" not in x).strip()
        return r.returncode == 0 and not err, err[:200]


def main():
    tid = sys.argv[1]
    eid = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] != "-" else None
    nseek = int(sys.argv[3]) if len(sys.argv) > 3 else 8
    t0 = time.time()
    info = json.loads(req("/tv/play", {"title_id": tid, "episode_id": eid, "caps": CAPS})[0])
    print(f"play {1000*(time.time()-t0):.0f}ms mode={info['mode']} ({info['reason']}) audio={info['audio_desc']} "
          f"dur={info['duration']:.0f} subs={len(info['subs'])} resume={info['resume']}")
    sid = info["sid"]
    pl = req(info["playlist"])[0].decode()
    durs = [float(x[8:].rstrip(",")) for x in pl.splitlines() if x.startswith("#EXTINF:")]
    starts = [0.0]
    for d in durs[:-1]:
        starts.append(starts[-1] + d)
    key = req(f"/tv/s/{sid}/key")[0]
    init = req(f"/tv/s/{sid}/init.mp4")[0]
    ts = mp4box.timescales(init)
    vt = next(t for t, (_, h) in ts.items() if h == "vide")
    shift = mp4box.elst_shift(init, vt) + mp4box.TS_OFFSET
    na = sum(1 for _, h in ts.values() if h == "soun")
    print(f"  init: {na} bản âm thanh trong luồng, server báo {[a['label'] + ' → ' + a['desc'] for a in info['audio']]}")
    if na != len(info["audio"]):
        print("  LỖI: số bản âm thanh không khớp")
    tol = 0.06 if info["mode"] == "copy" else 0.26
    errors, lat = [], []

    def fetch(k, check=False):
        data, dt = req(f"/tv/s/{sid}/seg/{k}.m4s")
        media = dec(key, data, k)
        v0 = next(mp4box.first_pts(media[o:o + s], ts, vt, shift) for typ, o, s, _ in mp4box.boxes(media) if typ == "moof")
        if k > 0 and abs(v0 - starts[k]) > tol:
            errors.append(f"seg {k}: video {v0:.3f} != mốc {starts[k]:.3f}")
        if check:
            okd, err = decodable(init, media)
            if not okd:
                errors.append(f"seg {k}: không giải mã được: {err}")
        return dt

    for k in range(min(3, len(durs))):
        fetch(k, check=True)
    random.seed()
    for i in range(nseek):
        k = random.randrange(0, len(durs) - 1)
        lat.append(fetch(k, check=i < 3))
        fetch(k + 1)
    fetch(len(durs) - 1, check=True)
    for sub in info["subs"][:2]:
        body = req(sub["url"])[0].decode("utf-8", "replace")
        print(f"  phụ đề {sub['label']}: {len(body)} ký tự, {body.count('-->')} dòng thoại")
        if not body.startswith("WEBVTT"):
            errors.append(f"phụ đề {sub['idx']} không phải WebVTT")
    req(f"/tv/s/{sid}/progress", {"pos": 123.0})
    req(f"/tv/s/{sid}/stop", {"pos": 125.0})
    lat.sort()
    print(f"  {len(durs)} segment, tua trung vị {1000*lat[len(lat)//2]:.0f} ms, tối đa {1000*lat[-1]:.0f} ms")
    print("ĐẠT" if not errors else "LỖI:\n  " + "\n  ".join(errors))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
