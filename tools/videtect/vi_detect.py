"""Giai đoạn 1 phụ đề: nhận diện lại tiếng Việt cho file thư viện đang bị coi là "không có tiếng Việt".

- Tiếng: Whisper (large-v3, CPU int8 – không tranh GPU với Ollama/NVENC) nghe thử 3 đoạn 30 giây mỗi luồng âm thanh.
- Phụ đề in sẵn trong hình: chụp ~12 khung, OCR (tesseract vie) phần dưới màn hình, tìm chữ + từ tiếng Việt.
- Gom file theo (phim, mùa, chữ ký luồng âm thanh, độ phân giải, nguồn): thử 2 file đại diện, khớp nhau thì áp cho cả nhóm,
  lệch nhau thì thử từng file.
CHỈ ĐỌC: DB mở read-only, NAS gắn :ro. Kết quả ghi <out>/results.jsonl (app đọc vào bảng vi_detect).
Chạy (Ubuntu host):
  docker run --rm -u 1000:1000 -e HOME=/tmp -v ~/.cache/hgvm-whisper:/models -v $PWD/data:/data \
    -v /mnt/xpen240:/media/xpen240:ro -v /mnt/xpen250:/media/xpen250:ro -v $PWD/tools/videtect:/t:ro \
    hgvm-videtect:1 python3 /t/vi_detect.py
"""
import argparse
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

RE_VI_CHARS = re.compile(r"[ăđơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)
VI_WORDS = set("""không là của và tôi anh em này được có người gì cô ta thì mà đi chúng đã sẽ với cho một những nó ông bà
rồi đây đó vậy sao nào phải biết muốn làm nói hãy chứ ạ nhé đâu lại cũng còn đang vào ra lên xuống mình chị con cậu
thế như nhưng nếu khi đến chỉ rất quá ngươi hắn họ chưa đừng được bọn mẹ cha bố ai ở""".split())
CLIP = 30
FAILED = {}   # chữ ký nhóm -> lúc đọc lỗi (chế độ thường trực: nghỉ 1 ngày rồi thử lại, không chắn lượt của phim khác)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def ffaudio(path, track, start, dur=CLIP):
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", str(int(start)), "-i", path, "-map", f"0:a:{track}",
                        "-t", str(dur), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, timeout=180)
    a = np.frombuffer(r.stdout, dtype=np.float32)
    return a if a.size > 16000 * 8 else None


def ffframe(path, at):
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", str(int(at)), "-i", path, "-frames:v", "1",
                        "-vf", "crop=iw:ih*0.32:0:ih*0.68,scale=1600:-2", "-f", "image2", "-c:v", "png", "-"],
                       capture_output=True, timeout=120)
    return r.stdout or None


def ocr_vi(png):
    """Khung có phụ đề tiếng Việt? Thử chữ sáng (trắng/vàng) trên nền tối và ảnh xám nguyên bản."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(png)).convert("L")
    best = (0, "")
    for img in (im.point(lambda p: 0 if p > 185 else 255), ImageOps.autocontrast(im)):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        r = subprocess.run(["tesseract", "stdin", "stdout", "-l", "vie", "--psm", "6"], input=buf.getvalue(),
                           capture_output=True, timeout=60)
        text = r.stdout.decode("utf-8", "ignore")
        for line in text.splitlines():
            sc = line_score(line)
            if sc > best[0]:
                best = (sc, " ".join(line.split())[:80])
    return best


V = "aăâeêioôơuưyáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
RE_SYL = re.compile(rf"^(ngh|ng|nh|ch|gh|gi|kh|ph|qu|th|tr|[bcdđghklmnprstvx])?[{V}]{{1,3}}(ch|ng|nh|[cmnpt])?$")


def line_score(line):
    """Một dòng phụ đề tiếng Việt thật: >= 3 âm tiết, phần lớn là âm tiết tiếng Việt hợp lệ viết thường,
    có dấu + từ thông dụng, ít ký tự rác. Trả số từ thông dụng (0 = không phải)."""
    line = line.strip()
    toks = re.findall(r"[^\W\d_]+", line)
    if len(toks) < 3:
        return 0
    junk = sum(1 for ch in line if not (ch.isalnum() or ch.isspace() or ch in ",.?!-'\"…:;"))
    if junk > max(2, len(line) * 0.08):
        return 0
    low = [t for t in toks if t.islower() and RE_SYL.match(t)]
    valid = [t for t in toks if RE_SYL.match(t.lower()) and (t.islower() or t.istitle() or t.isupper() and len(t) > 2)]
    if len(low) < 3 or len(low) < 0.6 * len(toks) or len(valid) < 0.8 * len(toks):
        return 0
    if len(RE_VI_CHARS.findall(line)) < 2:
        return 0
    return sum(1 for t in toks if t.lower() in VI_WORDS)


class Detector:
    def __init__(self, threads):
        from faster_whisper import WhisperModel
        self.m = WhisperModel("large-v3", device="cpu", compute_type="int8", cpu_threads=threads)
        self.pool = ThreadPoolExecutor(6)

    def audio(self, path, ntracks, dur):
        out = []
        starts = [dur * x for x in (0.3, 0.5, 0.7)] if dur and dur > 240 else [60, 120, 180]
        for i in range(min(ntracks, 4)):
            clips = list(self.pool.map(lambda s: ffaudio(path, i, s), starts))
            tops, vis = [], []
            for a in clips:
                if a is None:
                    continue
                lang, prob, allp = self.m.detect_language(a)
                tops.append(lang)
                vis.append(dict(allp).get("vi", 0.0))
            if not vis:
                out.append({"i": i, "top": None, "vi": None})
                continue
            top = max(set(tops), key=tops.count)
            out.append({"i": i, "top": top, "vi": round(sum(vis) / len(vis), 3),
                        "is_vi": tops.count("vi") >= max(2, len(tops) - 1) and sum(vis) / len(vis) >= 0.5})
        return out

    def burn(self, path, dur):
        if not dur or dur < 120:
            return None
        ats = [dur * (0.12 + 0.065 * k) for k in range(12)]
        pngs = list(self.pool.map(lambda t: ffframe(path, t), ats))
        res = list(self.pool.map(lambda p: ocr_vi(p) if p else (0, ""), pngs))
        pos = [r for r in res if r[0] >= 2]
        return {"pos": len(pos), "n": sum(1 for p in pngs if p), "sample": pos[0][1] if pos else None,
                "is_vi": len(pos) >= 3}

    def check(self, path, f):
        audio = json.loads(f["audio"] or "[]")
        t = time.time()
        res = {"audio": self.audio(path, max(1, len(audio)), f["duration"] or 0)}
        res["audio_vi"] = any(a.get("is_vi") for a in res["audio"])
        if not res["audio_vi"]:
            res["burn"] = self.burn(path, f["duration"] or 0)
        res["burn_vi"] = bool((res.get("burn") or {}).get("is_vi"))
        res["sec"] = round(time.time() - t, 1)
        return res


def verdict(r):
    return "tm" if r["audio_vi"] else "sub" if r["burn_vi"] else "none"


def load(dbpath, only=None):
    con = sqlite3.connect(f"file:{dbpath}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = """SELECT f.id, f.title_id, f.root_key, f.rel_path, f.size, f.mtime, f.duration, f.width, f.quality, f.source, f.added_at,
                  f.audio, COALESCE(e.season, 0) AS season, t.title_vi, t.title_en, t.kind
           FROM files f JOIN titles t ON t.id=f.title_id LEFT JOIN episodes e ON e.id=f.episode_id
           WHERE f.status='active' AND t.status IN ('active','review')
             AND (t.ext_id IS NULL OR t.ext_id NOT LIKE 'yt-%')
             AND NOT (COALESCE(f.vi_audio,0)=1 OR COALESCE(f.vi_sub,0)=1)
             AND f.probed_at IS NOT NULL"""
    args = ()
    if only:
        q += " AND f.title_id IN (%s)" % ",".join("?" * len(only))
        args = tuple(only)
    rows = [dict(r) for r in con.execute(q + " ORDER BY f.title_id, f.rel_path", args)]
    con.close()
    return rows


def sig(f):
    a = json.loads(f["audio"] or "[]")
    return json.dumps([f["title_id"], f["season"], [(x.get("lang"), x.get("title"), x.get("codec"), x.get("channels")) for x in a],
                       f["width"], f["quality"], f["source"]], ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="/data/hgvm.db")
    ap.add_argument("--out", default="/data/vi-detect")
    ap.add_argument("--roots", default="xpen240=/media/xpen240,xpen250=/media/xpen250")
    ap.add_argument("--title", action="append", help="chỉ phim này (title_id), thử từng file")
    ap.add_argument("--limit", type=int, default=0, help="số nhóm tối đa")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--loop", type=int, default=0, help="chạy thường trực: nghỉ N giây khi hết việc; mỗi lượt tối đa --batch nhóm")
    ap.add_argument("--batch", type=int, default=10)
    a = ap.parse_args()
    det = None
    while True:
        n = vad_pass(a) if a.loop else 0
        det, m = run_pass(a, det)
        n += m
        if a.loop:
            det, m = asr_pass(a, det)
            n += m
        if not a.loop:
            break
        if not n:
            time.sleep(a.loop)


VAD_CHUNK = 600   # giây âm thanh mỗi lần đưa vào VAD (16 kHz float32 ~38 MB)


def speech_segments(path):
    """Các đoạn có tiếng nói [(bắt đầu, kết thúc) giây] của luồng âm thanh đầu – Silero VAD (đi kèm faster-whisper), chạy CPU.
    Dùng để căn thời gian phụ đề tải trên mạng (app/subfind.py) cho file không có phụ đề tham chiếu."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    opts = VadOptions(threshold=0.5, min_silence_duration_ms=300, speech_pad_ms=100)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                          "-f", "f32le", "-"], stdout=subprocess.PIPE)
    segs, off = [], 0.0
    try:
        while True:
            buf = p.stdout.read(VAD_CHUNK * 16000 * 4)
            if not buf:
                break
            a = np.frombuffer(buf[:len(buf) // 4 * 4], dtype=np.float32)
            for t in get_speech_timestamps(a, opts):
                segs.append((round(off + t["start"] / 16000, 2), round(off + t["end"] / 16000, 2)))
            off += len(a) / 16000
    finally:
        p.stdout.close()
        rc = p.wait()
    if rc != 0 and not segs:
        raise RuntimeError(f"ffmpeg lỗi {rc}")
    return segs, round(off, 2)


def vad_pass(a):
    """Việc app yêu cầu (<out>/vad-want.json: [{id, root_key, rel_path, size, mtime}]) -> <out>/vad/<id>.json. Làm trước nhận diện."""
    try:
        want = json.load(open(os.path.join(a.out, "vad-want.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    roots = dict(x.split("=", 1) for x in a.roots.split(","))
    d = os.path.join(a.out, "vad")
    os.makedirs(d, exist_ok=True)
    n = 0
    for w in want[:a.batch]:
        out = os.path.join(d, f"{w['id']}.json")
        try:
            old = json.load(open(out, encoding="utf-8"))
            if (old.get("size"), old.get("mtime")) == (w.get("size"), w.get("mtime")):
                continue
        except (OSError, ValueError):
            pass
        root = roots.get(w["root_key"])
        if not root or not os.path.isdir(root) or not os.listdir(root):
            continue
        t0 = time.time()
        try:
            segs, dur = speech_segments(os.path.join(root, w["rel_path"]))
            res = {"size": w.get("size"), "mtime": w.get("mtime"), "dur": dur, "speech": segs}
        except Exception as e:  # noqa
            res = {"size": w.get("size"), "mtime": w.get("mtime"), "error": str(e)[:200]}
        with open(out + ".tmp", "w", encoding="utf-8") as fo:
            json.dump(res, fo)
        os.replace(out + ".tmp", out)
        log(f"VAD {w['rel_path'][-60:]}: {len(res.get('speech') or [])} đoạn nói, {time.time() - t0:.0f}s")
        n += 1
    return n


# ---------- giai đoạn 4: chép lời (Whisper) cho phim không có phụ đề nào để dịch ----------
ASR_MAX_CHARS = 84     # một câu phụ đề tối đa ~2 dòng
ASR_MAX_SEC = 6.5
ASR_GAP = 1.2


def load_audio(path, track=0):
    """Toàn bộ luồng âm thanh -> mảng 16 kHz mono float32 (2 giờ ~ 460 MB)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-map", f"0:a:{track}", "-ac", "1", "-ar", "16000",
                        "-f", "f32le", "-"], capture_output=True, timeout=3600)
    a = np.frombuffer(r.stdout[:len(r.stdout) // 4 * 4], dtype=np.float32)
    if a.size < 16000 * 60:
        raise RuntimeError(f"không đọc được âm thanh (ffmpeg {r.returncode}: {r.stderr.decode('utf-8', 'ignore')[-200:]})")
    return a


def asr_lang(model, a):
    """Ngôn ngữ chính: nghe thử 5 đoạn 30 giây ở 20–80% phim, lấy đa số."""
    tops = []
    for x in (0.2, 0.35, 0.5, 0.65, 0.8):
        i = int(a.size * x)
        lang, prob, _ = model.detect_language(a[i:i + 16000 * CLIP])
        if prob > 0.5:
            tops.append(lang)
    return max(set(tops), key=tops.count) if tops else None


def words_to_cues(segments):
    """Các đoạn Whisper (có mốc từng từ) -> câu phụ đề ngắn [(bắt đầu, kết thúc, chữ)]. Bỏ đoạn nghi ảo giác
    (tiếng ồn/nhạc bị chép thành chữ) và câu lặp lại liên tục."""
    cues, cur = [], []

    def flush():
        if cur:
            text = "".join(w.word for w in cur).strip()
            if text:
                cues.append([round(cur[0].start, 2), round(cur[-1].end, 2), text])
            cur.clear()
    for seg in segments:
        if seg.no_speech_prob > 0.6 and seg.avg_logprob < -1.0 or seg.compression_ratio > 2.6:
            flush()
            continue
        for w in (seg.words or []):
            if cur:
                text = "".join(x.word for x in cur).strip()
                if (w.start - cur[-1].end > ASR_GAP or w.end - cur[0].start > ASR_MAX_SEC
                        or len(text) + len(w.word) > ASR_MAX_CHARS
                        or (text[-1:] in ".?!。？！" and len(text) >= 20)):
                    flush()
            cur.append(w)
    flush()   # đoạn Whisper hay cắt giữa câu: nối qua đoạn, ngắt theo khoảng lặng/độ dài/dấu câu
    out, rep = [], 0
    for c in cues:
        rep = rep + 1 if out and out[-1][2] == c[2] else 0
        if rep < 2:
            out.append(c)
    return out


def asr_pass(a, det):
    """Việc app yêu cầu (<out>/asr-want.json: [{id, root_key, rel_path, size, mtime}]) -> <out>/asr/<id>.json
    {size, mtime, lang, dur, cues: [[a, b, chữ]]} hoặc {error}. Mỗi lượt 1 phim (≈ 20–60 phút CPU) để không chắn
    phim mới tải về. Trả (bộ nhận diện, số phim đã làm)."""
    try:
        want = json.load(open(os.path.join(a.out, "asr-want.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return det, 0
    roots = dict(x.split("=", 1) for x in a.roots.split(","))
    d = os.path.join(a.out, "asr")
    os.makedirs(d, exist_ok=True)
    for w in want:
        out = os.path.join(d, f"{w['id']}.json")
        try:
            old = json.load(open(out, encoding="utf-8"))
            if (old.get("size"), old.get("mtime")) == (w.get("size"), w.get("mtime")):
                continue
        except (OSError, ValueError):
            pass
        root = roots.get(w["root_key"])
        if not root or not os.path.isdir(root) or not os.listdir(root):
            continue   # NAS tạm mất: không ghi gì
        det = det or Detector(a.threads)
        t0 = time.time()
        log(f"ASR bắt đầu {w['rel_path'][-70:]}")
        try:
            audio = load_audio(os.path.join(root, w["rel_path"]), int(w.get("track") or 0))
            lang = asr_lang(det.m, audio)
            segs, info = det.m.transcribe(audio, language=lang, task="transcribe", beam_size=5, vad_filter=True,
                                          word_timestamps=True, condition_on_previous_text=False)
            cues = words_to_cues(segs)
            res = {"size": w.get("size"), "mtime": w.get("mtime"), "lang": lang or info.language,
                   "dur": round(audio.size / 16000, 1), "cues": cues, "sec": round(time.time() - t0)}
        except Exception as e:  # noqa
            res = {"size": w.get("size"), "mtime": w.get("mtime"), "error": str(e)[:300], "sec": round(time.time() - t0)}
        with open(out + ".tmp", "w", encoding="utf-8") as fo:
            json.dump(res, fo, ensure_ascii=False)
        os.replace(out + ".tmp", out)
        log(f"ASR {w['rel_path'][-60:]}: {res.get('lang')} {len(res.get('cues') or [])} câu"
            f"{' LỖI ' + res['error'] if res.get('error') else ''}, {res['sec']}s")
        return det, 1
    return det, 0


def run_pass(a, det):
    """Một lượt: phim lẻ mới tải về trước nhất, rồi phim bộ. Trả (bộ nhận diện, số nhóm đã kiểm tra)."""
    roots = dict(x.split("=", 1) for x in a.roots.split(","))
    os.makedirs(a.out, exist_ok=True)
    res_path = os.path.join(a.out, "results.jsonl")
    done = {}
    if os.path.exists(res_path):
        for line in open(res_path, encoding="utf-8"):
            try:
                r = json.loads(line)
                done[r["id"]] = (r["size"], r["mtime"])
            except (ValueError, KeyError):
                pass
    files = [f for f in load(a.db, a.title) if done.get(f["id"]) != (f["size"], f["mtime"])]
    groups = defaultdict(list)
    for f in files:
        if time.time() - FAILED.get(sig(f), 0) > 86400:
            groups[sig(f)].append(f)
    glist = sorted(groups.values(), key=lambda g: (g[0]["kind"] != "movie",
                                                   -max(f["added_at"] or 0 for f in g) if g[0]["kind"] == "movie" else -len(g)))
    if a.limit:
        glist = glist[:a.limit]
    if a.loop:
        glist = glist[:a.batch]   # lượt ngắn: phim lẻ mới tải về không phải chờ cả lượt quét phim bộ
    if not glist:
        return det, 0
    if not a.loop:
        log(f"{len(files)} file cần kiểm tra, {len(glist)} nhóm")
    for root in roots.values():
        if not os.path.isdir(root) or not os.listdir(root):
            if a.loop:   # NAS tạm mất (Xpen tắt/lỗi): chờ, không đánh dấu gì
                log(f"Gốc NAS {root} trống/không đọc được – chờ")
                return det, 0
            sys.exit(f"Gốc NAS {root} trống/không đọc được – dừng")
    det = det or Detector(a.threads)
    out = open(res_path, "a", encoding="utf-8")

    def emit(f, r, by):
        out.write(json.dumps({"id": f["id"], "size": f["size"], "mtime": f["mtime"], "verdict": verdict(r), "by": by,
                              "audio": r["audio"], "burn": r.get("burn"), "at": int(time.time())}, ensure_ascii=False) + "\n")
        out.flush()

    stats = defaultdict(int)
    for gi, g in enumerate(glist):
        name = g[0]["title_vi"] or g[0]["title_en"]
        picks = [g[len(g) // 3], g[(2 * len(g)) // 3]] if len(g) > 1 else [g[0]]
        tested = {}
        for f in picks:
            p = os.path.join(roots[f["root_key"]], f["rel_path"])
            try:
                tested[f["id"]] = det.check(p, f)
            except Exception as e:  # noqa
                log("lỗi", f["rel_path"], e)
        if not tested:
            FAILED[sig(g[0])] = time.time()
            continue
        vs = {verdict(r) for r in tested.values()}
        if len(vs) > 1:  # lệch nhau: thử từng file còn lại (tối đa 40)
            for f in g[:40]:
                if f["id"] not in tested:
                    try:
                        tested[f["id"]] = det.check(os.path.join(roots[f["root_key"]], f["rel_path"]), f)
                    except Exception as e:  # noqa
                        log("lỗi", f["rel_path"], e)
        for f in g:
            if f["id"] in tested:
                emit(f, tested[f["id"]], None)
            elif len(vs) == 1:
                rep = next(iter(tested))
                emit(f, tested[rep], rep)
        stats[next(iter(vs)) if len(vs) == 1 else "mixed"] += len(g)
        r0 = next(iter(tested.values()))
        log(f"[{gi + 1}/{len(glist)}] {name} ({len(g)} file): {'/'.join(sorted(vs))}"
            f" audio={[(x['i'], x['top'], x['vi']) for x in r0['audio']]} burn={(r0.get('burn') or {}).get('pos')}"
            f" {(r0.get('burn') or {}).get('sample') or ''} {r0['sec']}s")
    out.close()
    log("xong", dict(stats))
    return det, len(glist)


if __name__ == "__main__":
    main()
