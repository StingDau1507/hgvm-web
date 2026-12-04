"""Tách hộp MP4 cấp 1: lấy init (ftyp+moov) và phần media (moof+mdat) của segment fMP4; đọc tfdt để kiểm tra."""
import struct


# ffmpeg chạy với -output_ts_offset TS_OFFSET: AAC mã hoá lại có độ trễ đầu (~1024 mẫu) -> tfdt audio âm,
# Media3 đọc tfdt v1 là số không dấu và báo "Top bit not zero". Dời mọi mốc lên +10 s, khi tính mốc thì trừ lại.
TS_OFFSET = 10.0


def boxes(data):
    i = 0
    while i + 8 <= len(data):
        size, typ = struct.unpack(">I4s", data[i:i + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", data[i + 8:i + 16])[0]
            hdr = 16
        elif size == 0:
            size = len(data) - i
        yield typ.decode("latin-1"), i, size, hdr
        i += size


def split_init(data):
    """-> (init_bytes, media_bytes). init = ftyp + moov; media = phần còn lại (moof/mdat, bỏ styp/sidx/mfra)."""
    init, media = [], []
    for typ, off, size, _ in boxes(data):
        chunk = data[off:off + size]
        if typ in ("ftyp", "moov"):
            init.append(chunk)
        elif typ in ("moof", "mdat", "emsg", "prft"):
            media.append(chunk)
    return b"".join(init), b"".join(media)


def _find(data, path):
    """Tìm các hộp theo đường dẫn ['moof','traf','tfdt']."""
    out = []
    for typ, off, size, hdr in boxes(data):
        if typ == path[0]:
            body = data[off + hdr:off + size]
            if len(path) == 1:
                out.append(body)
            else:
                out.extend(_find(body, path[1:]))
    return out


def timescales(init):
    """track_id -> timescale từ moov/trak/mdia/mdhd (+ tkhd lấy track id)."""
    res = {}
    for trak in _find(init, ["moov", "trak"]):
        tkhd = _find(trak, ["tkhd"])[0]
        v = tkhd[0]
        tid = struct.unpack(">I", tkhd[12:16] if v == 0 else tkhd[20:24])[0]
        mdhd = _find(trak, ["mdia", "mdhd"])[0]
        ts = struct.unpack(">I", mdhd[12:16] if mdhd[0] == 0 else mdhd[20:24])[0]
        hdlr = _find(trak, ["mdia", "hdlr"])[0][8:12].decode("latin-1")
        res[tid] = (ts, hdlr)
    return res


def first_tfdt(media, ts):
    """-> {track_id: giây} của moof đầu tiên mỗi track."""
    out = {}
    for traf in _find(media, ["moof", "traf"]):
        tfhd = _find(traf, ["tfhd"])[0]
        tid = struct.unpack(">I", tfhd[4:8])[0]
        tfdt = _find(traf, ["tfdt"])[0]
        t = struct.unpack(">Q", tfdt[4:12])[0] if tfdt[0] == 1 else struct.unpack(">I", tfdt[4:8])[0]
        if tid not in out:
            out[tid] = t / ts[tid][0]
    return out


def elst_shift(init, track_id):
    """media_time (giây) của edit list track -> thời điểm trình chiếu = dts + cto - shift."""
    ts = timescales(init)
    for trak in _find(init, ["moov", "trak"]):
        tkhd = _find(trak, ["tkhd"])[0]
        tid = struct.unpack(">I", tkhd[12:16] if tkhd[0] == 0 else tkhd[20:24])[0]
        if tid != track_id:
            continue
        el = _find(trak, ["edts", "elst"])
        if not el:
            return 0.0
        b = el[0]
        n = struct.unpack(">I", b[4:8])[0]
        for j in range(n):
            if b[0] == 1:
                _, mt = struct.unpack(">Qq", b[8 + 16 * j:24 + 16 * j])
            else:
                _, mt = struct.unpack(">Ii", b[8 + 8 * j:16 + 8 * j])
            if mt != -1:
                return mt / ts[tid][0]
    return 0.0


def first_pts(moof, ts, track_id, shift):
    """Thời điểm trình chiếu của mẫu đầu tiên (keyframe) của track trong moof: tfdt + cto - shift."""
    for traf in _find(moof, ["moof", "traf"]):
        if struct.unpack(">I", _find(traf, ["tfhd"])[0][4:8])[0] != track_id:
            continue
        tf = _find(traf, ["tfdt"])[0]
        t = struct.unpack(">Q", tf[4:12])[0] if tf[0] == 1 else struct.unpack(">I", tf[4:8])[0]
        tr = _find(traf, ["trun"])[0]
        ver, fl = tr[0], int.from_bytes(tr[1:4], "big")
        p = 8 + sum(4 for bit in (0x1, 0x4, 0x100, 0x200, 0x400) if fl & bit)
        cto = struct.unpack(">i" if ver else ">I", tr[p:p + 4])[0] if fl & 0x800 else 0
        return (t + cto) / ts[track_id][0] - shift
    return None
