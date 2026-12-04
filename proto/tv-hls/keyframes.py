"""Chỉ mục keyframe của file video – để biết trước mốc cắt segment khi remux (copy).

MKV: đọc khối Cues (chỉ vài trăm KB, không phải đọc cả file qua NAS).
Khác / MKV không có Cues: ffprobe quét gói video (chậm, đọc cả file) – chỉ dùng làm dự phòng.
"""
import json
import struct
import subprocess

EBML_ID, SEGMENT, SEEKHEAD, SEEK, SEEKID, SEEKPOS = 0x1A45DFA3, 0x18538067, 0x114D9B74, 0x4DBB, 0x53AB, 0x53AC
INFO, TIMESCALE, TRACKS, TRACKENTRY, TRACKNUM, TRACKTYPE = 0x1549A966, 0x2AD7B1, 0x1654AE6B, 0xAE, 0xD7, 0x83
CUES, CUEPOINT, CUETIME, CUETRACKPOS, CUETRACK, CLUSTER = 0x1C53BB6B, 0xBB, 0xB3, 0xB7, 0xF7, 0x1F43B675


def _vint(f, keep_marker):
    b = f.read(1)
    if not b:
        raise EOFError
    first = b[0]
    n = 1
    mask = 0x80
    while n <= 8 and not first & mask:
        mask >>= 1
        n += 1
    if n > 8:
        raise ValueError("vint hỏng")
    val = first if keep_marker else first & (mask - 1)
    rest = f.read(n - 1)
    for x in rest:
        val = (val << 8) | x
    unknown = (not keep_marker) and val == (1 << (7 * n)) - 1
    return val, n, unknown


def _elem(f):
    eid, _, _ = _vint(f, True)
    size, _, unknown = _vint(f, False)
    return eid, size, unknown


def _children(buf):
    """Duyệt phần tử con trong bộ đệm bytes -> (id, data)."""
    import io
    f = io.BytesIO(buf)
    while f.tell() < len(buf):
        try:
            eid, size, _ = _elem(f)
        except EOFError:
            return
        yield eid, f.read(size)


def _uint(b):
    return int.from_bytes(b, "big") if b else 0


def mkv_keyframes(path):
    """Trả về list thời điểm (giây) các keyframe của track video đầu tiên, hoặc None nếu không có Cues."""
    with open(path, "rb") as f:
        eid, size, _ = _elem(f)
        if eid != EBML_ID:
            return None
        f.seek(size, 1)
        eid, seg_size, unknown = _elem(f)
        if eid != SEGMENT:
            return None
        seg_start = f.tell()
        seg_end = None if unknown else seg_start + seg_size
        pos = {}
        timescale, video_track = 1_000_000, None
        cues_data = None
        # duyệt phần tử cấp 1 tới Cluster đầu tiên
        while True:
            here = f.tell()
            try:
                eid, size, unk = _elem(f)
            except EOFError:
                break
            if eid == CLUSTER or unk:
                break
            if eid in (SEEKHEAD, INFO, TRACKS, CUES):
                data = f.read(size)
                if eid == SEEKHEAD:
                    for cid, cdata in _children(data):
                        if cid == SEEK:
                            sid = sp = None
                            for k, v in _children(cdata):
                                if k == SEEKID:
                                    sid = _uint(v)
                                elif k == SEEKPOS:
                                    sp = _uint(v)
                            if sid is not None and sp is not None:
                                pos.setdefault(sid, seg_start + sp)
                elif eid == INFO:
                    for k, v in _children(data):
                        if k == TIMESCALE:
                            timescale = _uint(v)
                elif eid == TRACKS:
                    video_track = _video_track(data)
                elif eid == CUES:
                    cues_data = data
            else:
                f.seek(here + (f.tell() - here) + size)
            if seg_end and f.tell() >= seg_end:
                break
        if video_track is None and TRACKS in pos:
            f.seek(pos[TRACKS])
            eid, size, _ = _elem(f)
            if eid == TRACKS:
                video_track = _video_track(f.read(size))
        if cues_data is None and CUES in pos:
            f.seek(pos[CUES])
            eid, size, _ = _elem(f)
            if eid == CUES:
                cues_data = f.read(size)
    if cues_data is None:
        return None
    out = []
    for cid, cp in _children(cues_data):
        if cid != CUEPOINT:
            continue
        t, tracks = None, []
        for k, v in _children(cp):
            if k == CUETIME:
                t = _uint(v)
            elif k == CUETRACKPOS:
                for k2, v2 in _children(v):
                    if k2 == CUETRACK:
                        tracks.append(_uint(v2))
        if t is not None and (video_track is None or video_track in tracks):
            out.append(t * timescale / 1e9)
    out = sorted(set(round(x, 6) for x in out))
    return out or None


def _video_track(data):
    for k, v in _children(data):
        if k == TRACKENTRY:
            num = typ = None
            for k2, v2 in _children(v):
                if k2 == TRACKNUM:
                    num = _uint(v2)
                elif k2 == TRACKTYPE:
                    typ = _uint(v2)
            if typ == 1:
                return num
    return None


def ffprobe_keyframes(path, ffprobe="ffprobe"):
    """Dự phòng: quét toàn bộ gói video (đọc cả file)."""
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags",
                        "-of", "csv=p=0", path], capture_output=True, text=True, timeout=3600)
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(",")
        if len(parts) >= 2 and "K" in parts[1] and parts[0] not in ("", "N/A"):
            out.append(round(float(parts[0]), 6))
    return sorted(set(out))


def keyframes(path):
    kf = None
    if path.lower().endswith((".mkv", ".webm")):
        try:
            kf = mkv_keyframes(path)
        except Exception:
            kf = None
    return ("cues", kf) if kf else ("ffprobe", ffprobe_keyframes(path))


def boundaries(kf, duration, target=6.0):
    """Mốc bắt đầu các segment: tham lam, segment mới bắt đầu ở keyframe đầu tiên >= mốc trước + target.
    Segment cuối không ngắn hơn 1/3 target (gộp vào segment trước)."""
    if not kf:
        return [0.0]
    b = [kf[0]]
    for t in kf[1:]:
        if t >= b[-1] + target:
            b.append(t)
    if len(b) > 1 and duration - b[-1] < target / 3:
        b.pop()
    return b


def uniform_boundaries(duration, target=4.0):
    n = max(1, int(duration // target) + (1 if duration % target > target / 3 else 0))
    return [i * target for i in range(n)]


if __name__ == "__main__":
    import sys
    import time
    t0 = time.time()
    src, kf = keyframes(sys.argv[1])
    print(json.dumps({"source": src, "count": len(kf), "first": kf[:8], "last": kf[-3:], "secs": round(time.time() - t0, 2)}))
