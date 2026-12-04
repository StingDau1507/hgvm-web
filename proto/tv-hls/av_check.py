"""Kiểm tra đồng bộ tiếng/hình của luồng server (không cần TV):
  - trong mỗi segment: audio đầu - video đầu (lệch bao nhiêu), audio có liên tục với segment kế (hở/chồng);
  - cùng segment lấy từ 2 epoch khác nhau (phát tuần tự vs sau khi tua) có cùng mốc audio không.
Chạy trên host:  python3 -I av_check.py <sample> [mode]"""
import json
import os
import random
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_client as tc  # noqa: E402


def packets(init, media):
    """-> {'video': [(pts, dur)], 'audio': [(pts, dur)]} theo thời gian đã trừ TS_OFFSET (giây)."""
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(init + media)
        f.flush()
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=codec_type,pts_time,duration_time",
                            "-show_entries", "stream=index,codec_type", "-of", "json", f.name],
                           capture_output=True, text=True)
    d = json.loads(r.stdout)
    out = {"video": [], "audio": []}
    for p in d.get("packets", []):
        t = p.get("codec_type")
        if t in out and p.get("pts_time") not in (None, "N/A"):
            out[t].append((float(p["pts_time"]) - tc.mp4box.TS_OFFSET, float(p.get("duration_time") or 0)))
    for v in out.values():
        v.sort()
    return out


def main():
    sample = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "auto"
    raw, _ = tc.req("/tv/play", {"sample": sample, "mode": mode, "keyuri": "rel"})
    info = json.loads(raw)
    sid = info["sid"]
    n = info["segments"]
    key = tc.req(f"/tv/s/{sid}/key")[0]
    init = tc.req(f"/tv/s/{sid}/init.mp4")[0]

    def seg(k):
        return packets(init, tc.dec(key, tc.req(f"/tv/s/{sid}/seg/{k}.m4s")[0], k))

    random.seed(1)
    picks = sorted(random.sample(range(5, n - 8), 6))
    worst_off, worst_gap, mism = 0.0, 0.0, 0
    print(f"{sample} mode={info['mode']} {n} segment")
    for k in picks:
        # epoch A: khởi động tại k-3, phát tuần tự tới k+2
        tc.req(f"/tv/s/{sid}/seg/{min(n - 1, k + 300 if k + 300 < n else 0)}.m4s")  # ép epoch khác
        A = {j: seg(j) for j in range(k - 3, k + 3)}
        # epoch B: tua thẳng vào k (khởi động lại tại k)
        tc.req(f"/tv/s/{sid}/seg/{min(n - 1, k + 300 if k + 300 < n else 0)}.m4s")
        B = {j: seg(j) for j in range(k, k + 3)}
        for name, S in (("A", A), ("B", B)):
            ks = sorted(S)
            for a, b in zip(ks, ks[1:]):
                au, nx = S[a]["audio"], S[b]["audio"]
                if au and nx:
                    gap = nx[0][0] - (au[-1][0] + au[-1][1])
                    worst_gap = max(worst_gap, abs(gap))
                    if abs(gap) > 0.03:
                        print(f"  epoch {name} seg {a}->{b}: audio hở/chồng {gap*1000:+.0f} ms")
            for j in ks:
                v, au = S[j]["video"], S[j]["audio"]
                if v and au:
                    off = au[0][0] - v[0][0]
                    worst_off = max(worst_off, abs(off))
        for j in range(k + 1, k + 3):  # bỏ segment đầu của B (bắt đầu epoch) – so các segment sau
            a0 = [round(p, 3) for p, _ in A[j]["audio"][:5]] if j in A else None
            b0 = [round(p, 3) for p, _ in B[j]["audio"][:5]]
            if a0 is not None and a0 != b0:
                mism += 1
                print(f"  seg {j}: audio A {a0} vs B {b0}")
        v = B[k]["video"][0][0]
        a = B[k]["audio"][0][0]
        print(f"  tua -> seg {k}: video đầu {v:.3f}, audio đầu {a:.3f} (lệch {(a - v)*1000:+.0f} ms); "
              f"seg trước tuần tự: audio đầu {A[k]['audio'][0][0]:.3f}")
    print(f"KẾT QUẢ: |audio đầu - video đầu| max {worst_off*1000:.0f} ms, hở/chồng audio max {worst_gap*1000:.0f} ms, "
          f"khác mốc audio giữa epoch: {mism}")
    tc.req(f"/tv/s/{sid}/stop", {})


if __name__ == "__main__":
    main()
