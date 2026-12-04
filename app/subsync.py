"""Căn thời gian phụ đề tải trên mạng cho khớp với file phim (giai đoạn 3 phụ đề Việt).

Tham chiếu là các khoảng "có lời": câu phụ đề tiếng Anh của chính file (chính xác nhất) hoặc đoạn có tiếng nói do Silero VAD
dò từ âm thanh (tools/videtect -> data/vi-detect/vad/<file>.json). Tìm hệ số tốc độ (đổi 23.976/24/25 khung hình) + độ lệch
sao cho tổng thời gian câu phụ đề rơi vào khoảng có lời là lớn nhất; nửa đầu/nửa sau lệch khác nhau (bản cắt khác) thì căn
hai khúc. Thuần Python (máy chủ không có numpy): độ phủ tích luỹ + tìm nhị phân.
"""
import bisect

SCALES = (1.0, 25 / 23.976, 23.976 / 25, 24 / 23.976, 23.976 / 24, 25 / 24, 24 / 25)
SEARCH = 240.0     # giây lệch tối đa tìm


class Coverage:
    """C(t) = tổng thời gian có lời trong [0, t]."""

    def __init__(self, intervals):
        iv = sorted((float(a), float(b)) for a, b in intervals if b > a)
        merged = []
        for a, b in iv:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        self.starts = [a for a, _ in merged]
        self.ends = [b for _, b in merged]
        self.cum = [0.0]
        for a, b in merged:
            self.cum.append(self.cum[-1] + b - a)
        self.total = self.cum[-1]
        self.end = self.ends[-1] if merged else 0.0

    def at(self, t):
        i = bisect.bisect_right(self.starts, t) - 1
        if i < 0:
            return 0.0
        return self.cum[i] + min(t, self.ends[i]) - self.starts[i]


def score(cues, cov, scale, off):
    """Tỉ lệ thời lượng câu phụ đề (sau khi căn) rơi vào khoảng có lời."""
    tot = hit = 0.0
    for a, b in cues:
        tot += b - a
        hit += cov.at(b * scale + off) - cov.at(a * scale + off)
    return hit / scale / tot if tot else 0.0


def _search(cues, cov, scales, lo, hi, step):
    best = (-1.0, 1.0, 0.0)
    vals = []
    for s in scales:
        o = lo
        while o <= hi + 1e-9:
            v = score(cues, cov, s, o)
            vals.append(v)
            if v > best[0]:
                best = (v, s, o)
            o += step
    return best, vals


def _refine(cues, cov, s, o, span=1.2, step=0.05):
    (v, s, o2), _ = _search(cues, cov, (s,), o - span, o + span, step)
    return v, s, o2


def fit(cues, ref):
    """cues: [(bắt đầu, kết thúc)] của phụ đề tải về; ref: khoảng có lời. Trả dict:
    ok, score, base (điểm trung vị khi lệch ngẫu nhiên), parts: [(từ giây – theo phụ đề gốc, hệ số, độ lệch)]."""
    cues = [(float(a), float(b)) for a, b in cues if b > a]
    cov = Coverage(ref)
    if len(cues) < 30 or cov.total < 60:
        return {"ok": False, "why": "quá ít câu hoặc quá ít đoạn có lời"}
    thin = cues[::2] if len(cues) > 400 else cues
    # dò thô từng hệ số (bước 1 giây), tinh chỉnh đỉnh của mỗi hệ số (đỉnh thật có thể hẹp hơn bước thô)
    cands, vals = [], []
    for sc in SCALES:
        (_, _, os_), vs = _search(thin, cov, (sc,), -SEARCH, SEARCH, 1.0)
        vals += vs
        cands.append(_refine(cues, cov, sc, os_))
    v, s, o = max(cands)
    vals.sort()
    base = vals[len(vals) // 2]
    res = {"score": round(v, 3), "base": round(base, 3), "parts": [(0.0, s, round(o, 2))]}
    # kiểm hai nửa: bản cắt khác (thêm/bớt cảnh) -> lệch khác nhau giữa hai nửa
    mid = len(cues) // 2
    h1, h2 = cues[:mid], cues[mid:]
    (v1, _, o1), _ = _search(h1, cov, (s,), o - 60, o + 60, 0.5)
    (v2, _, o2), _ = _search(h2, cov, (s,), o - 60, o + 60, 0.5)
    v1, _, o1 = _refine(h1, cov, s, o1)
    v2, _, o2 = _refine(h2, cov, s, o2)
    if abs(o1 - o2) > 1.0 and min(v1, v2) > v + 0.05:
        res["parts"] = [(0.0, s, round(o1, 2)), (h2[0][0], s, round(o2, 2))]
        res["score"] = round((v1 * len(h1) + v2 * len(h2)) / len(cues), 3)
    # VAD hụt tiếng nói lẫn nhạc/tiếng động (phim kinh dị, hành động) -> điểm tuyệt đối thấp nhưng đỉnh vẫn nổi rõ so với lệch ngẫu nhiên
    gain = res["score"] - base
    res["ok"] = (res["score"] >= 0.55 and gain >= 0.12) or (res["score"] >= 0.4 and gain >= 0.2)
    if not res["ok"]:
        res["why"] = f"không khớp tiếng (điểm {res['score']}, lệch ngẫu nhiên {res['base']})"
    return res


def apply(cues_full, parts):
    """cues_full: [(bắt đầu, kết thúc, chữ)] -> đã căn; bỏ câu rơi ra trước 0."""
    out = []
    for a, b, t in cues_full:
        _, s, o = max((p for p in parts if p[0] <= a), default=parts[0], key=lambda p: p[0])
        na, nb = a * s + o, b * s + o
        if nb <= 0:
            continue
        out.append((max(0.0, na), nb, t))
    return out


def _ts(x):
    p = x.strip().replace(",", ".").split(":")
    p = [float(v) for v in p]
    return p[0] * 3600 + p[1] * 60 + p[2] if len(p) == 3 else p[0] * 60 + p[1]


def parse(text):
    """WebVTT/SRT -> [(bắt đầu, kết thúc, chữ)] (giây)."""
    out = []
    for b in text.replace("\r\n", "\n").replace("\r", "\n").split("\n\n"):
        lines = [l for l in b.split("\n") if l.strip()]
        t = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if t is None:
            continue
        a, _, rest = lines[t].partition("-->")
        try:
            out.append((_ts(a), _ts(rest.split()[0]), "\n".join(lines[t + 1:])))
        except (ValueError, IndexError):
            continue
    return out


def _fmt(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def to_vtt(cues):
    return "WEBVTT\n\n" + "\n\n".join(f"{_fmt(a)} --> {_fmt(b)}\n{t}" for a, b, t in cues if t.strip()) + "\n"


def to_srt(cues):
    def ts(t):
        return _fmt(t).replace(".", ",")
    return "".join(f"{i + 1}\n{ts(a)} --> {ts(b)}\n{t}\n\n" for i, (a, b, t) in enumerate((c for c in cues if c[2].strip())))
