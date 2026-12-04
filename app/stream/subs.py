"""Phụ đề -> WebVTT (file rời .srt/.ass/.vtt hoặc phụ đề chữ nhúng trong MKV). Có cache."""
import os
import re
import subprocess
import tempfile
import threading

from .. import config

CLEAN_VER = 1  # đổi số này khi sửa bộ lọc -> cache phụ đề cũ tự bỏ

# Dòng quảng cáo/ghi công của nhóm sub, web phim (xoá cả dòng; cue chỉ còn rỗng thì bỏ cue)
_AD = re.compile(r"""(?ix)
    \b[\w-]{2,}\.(?:org|com|net|vn|tv|info|xyz|me|io|top|club|cc|biz)\b   # tên miền
  | \bwww\b | \btv1k\b | \bltta | thuyetminh | phudeviet | subscene | vietsub | opensubtitles | \bjenka
  | sưu\s+tầm\s+và\s+chia\s+sẻ | đang\s+xem\s+(?:phim\s+)?(?:tại|trên) | ủng\s+hộ\s+kinh\s+phí
  | hân\s+hạnh\s+mang\s+(?:đến|tới)
  | ^\W*(?:biên\s+dịch|dịch\s+bởi|nhóm\s+dịch|người\s+dịch|dịch\s+thuật|hiệu\s+đính|phụ\s+đề|chỉnh\s+sửa|timing
          |sub(?:bed|titles?)?\s+by|translated\s+by|synced|ripped\s+by)\b\s*[:\-&]""")
# Chỉ xoá khi đi cùng một dòng quảng cáo ở trên trong cùng cue (câu nối tiếp của lời quảng cáo)
_AD_TAIL = re.compile(r"""(?ix) mang\s+(?:đến|tới)\s+bạn | đang\s+xem\s+phim | cảm\s+ơn\s+các\s+bạn | ủng\s+hộ | liên\s+hệ
  | copyright | all\s+rights | độc\s+quyền | \b0\d{2,3}[.\s]\d{2,3}[.\s]\d{2,3}[.\s]?\d{0,3}\b""")
_TAG = re.compile(r"<[^>]*>|\{\\[^}]*\}|_i_")


def _plain(line):
    return _TAG.sub("", line).strip()


def clean_vtt(text: str) -> str:
    """Bỏ dòng quảng cáo (TV1K, LTTAgo.org, phudeviet.org, "Biên dịch: ..."); giữ nguyên lời thoại chung cue."""
    blocks = re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    out = []
    for b in blocks:
        lines = b.split("\n")
        t = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if t is None:
            out.append(b)
            continue
        head, body = lines[:t + 1], lines[t + 1:]
        hit = [bool(_AD.search(_plain(l))) for l in body]
        if not any(hit):
            out.append(b)
            continue
        keep = [l for l, h in zip(body, hit) if not h and not _AD_TAIL.search(_plain(l))
                and re.search(r"\w", _plain(l))]
        if keep:
            out.append("\n".join(head + keep))
    return "\n\n".join(out).rstrip("\n") + "\n"


def _finish(tmp, out):
    """Lọc quảng cáo rồi đưa file tạm vào cache."""
    with open(tmp, encoding="utf-8", errors="replace") as fh:
        txt = clean_vtt(fh.read())
    with open(tmp, "w", encoding="utf-8") as fo:
        fo.write(txt)
    os.replace(tmp, out)


_pending = set()
_errors = {}
_lock = threading.Lock()


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            txt = raw.decode(enc)
            if enc == "utf-16" and not raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                raise UnicodeError
            return txt
        except UnicodeError:
            continue
    for enc in ("cp1258", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _cache_path(f, idx):
    d = os.path.join(config.settings.cache_dir, "subs")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{f['id']}_{idx}_{f.get('mtime') or 0}_c{CLEAN_VER}.vtt")


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode(errors="ignore")[-300:])


def _convert_file(src_abs, fmt, out):
    raw = open(src_abs, "rb").read()
    text = _decode(raw)
    if fmt == "vtt":
        if not text.lstrip().startswith("WEBVTT"):
            text = "WEBVTT\n\n" + text
        tmp = out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fo:
            fo.write(text)
        _finish(tmp, out)
        return
    with tempfile.NamedTemporaryFile("w", suffix="." + fmt, delete=False, encoding="utf-8") as t:
        t.write(text)
        tmp_in = t.name
    try:
        _run([config.settings.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", tmp_in, "-f", "webvtt", out + ".tmp"])
        _finish(out + ".tmp", out)
    finally:
        os.unlink(tmp_in)


def _extract_embedded(video_abs, i, out):
    _extract_group(video_abs, [(i, out)])


def _extract_group(video_abs, items):
    """Tách nhiều phụ đề nhúng trong MỘT lượt đọc file (mỗi lượt = đọc cả file trên NAS).
    items: [(chỉ số phụ đề trong file, đường dẫn cache)]. Lỗi cả nhóm -> thử lại từng cái để cô lập bản hỏng."""
    try:
        cmd = [config.settings.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", video_abs]
        for i, out in items:
            cmd += ["-map", f"0:s:{i}", "-f", "webvtt", out + ".tmp"]
        try:
            _run(cmd)
            for _, out in items:
                _finish(out + ".tmp", out)
        except Exception as e:  # noqa
            if len(items) == 1:
                _errors[items[0][1]] = str(e)
            else:
                for i, out in items:
                    if not os.path.exists(out):
                        try:
                            _run(cmd[:8] + ["-map", f"0:s:{i}", "-f", "webvtt", out + ".tmp"])
                            _finish(out + ".tmp", out)
                        except Exception as e2:  # noqa
                            _errors[out] = str(e2)
    finally:
        with _lock:
            for _, out in items:
                _pending.discard(out)


def _start_embedded(f, subs, want=None):
    """Bắt đầu tách (nền) mọi phụ đề nhúng dạng chữ chưa có cache của file, gộp một lượt; luôn gồm `want`."""
    root = config.settings.roots[f["root_key"]]
    items = []
    with _lock:
        for n, s in enumerate(subs):
            if s.get("kind") != "emb" or (n != want and s.get("text") is False):
                continue
            out = _cache_path(f, n)
            if out in _pending or out in _errors or os.path.exists(out):
                continue
            _pending.add(out)
            items.append((s["i"], out))
    if items:
        threading.Thread(target=_extract_group, args=(os.path.join(root, f["rel_path"]), items), daemon=True).start()


def prefetch(f, subs):
    """Gọi khi mở phim: tách sẵn phụ đề nhúng để app/trình duyệt không phải chờ."""
    try:
        _start_embedded(f, subs)
    except Exception:  # noqa
        pass


def all_subs(f):
    """Phụ đề của file + phụ đề Việt dịch máy (app/subtr.py, nằm cuối danh sách để chỉ số các phụ đề cũ không đổi)."""
    import json
    from .. import db
    subs = json.loads(f["subs"] or "[]") if isinstance(f["subs"], str) else list(f["subs"] or [])
    # đã chép ra NAS cạnh video và scanner đã liệt kê như phụ đề rời (app/subnas.py) -> không thêm bản trong <data> nữa
    try:
        on_nas = {r["kind"] for r in db.q("SELECT kind FROM sub_nas WHERE file_id=? AND state='linked'", (f["id"],))}
    except Exception:  # noqa – bảng chưa có
        on_nas = set()
    if "comm" in on_nas:
        return subs
    try:   # phụ đề người dịch tải trên mạng (app/subfind.py) -> thay cho bản dịch máy
        comm = db.q1("SELECT 1 FROM sub_finds WHERE file_id=? AND state='done'", (f["id"],))
    except Exception:  # noqa – bảng chưa có
        comm = None
    if comm and os.path.exists(os.path.join(config.settings.data_dir, "subs", "comm", f"{f['id']}.vi.vtt")):
        subs.append({"kind": "comm", "lang": "vi", "title": "cộng đồng", "forced": False})
        return subs
    try:
        done = db.q1("SELECT 1 FROM sub_jobs WHERE file_id=? AND state='done'", (f["id"],))
    except Exception:  # noqa – bảng chưa có (dịch vụ TV khởi động trước khi web tạo bảng)
        done = None
    if done and "gen" not in on_nas and os.path.exists(os.path.join(config.settings.data_dir, "subs", "gen", f"{f['id']}.vi.vtt")):
        subs.append({"kind": "gen", "lang": "vi", "title": "dịch máy", "forced": False})
    return subs


def get_vtt(f, subs, idx):
    """Trả về ('ready', path) | ('pending', None) | ('error', msg)."""
    if idx < 0 or idx >= len(subs):
        return "error", "Không có phụ đề này"
    s = subs[idx]
    if s["kind"] in ("gen", "comm"):
        p = os.path.join(config.settings.data_dir, "subs", s["kind"], f"{f['id']}.vi.vtt")
        return ("ready", p) if os.path.exists(p) else ("error", "Không còn bản phụ đề này")
    out = _cache_path(f, idx)
    if os.path.exists(out):
        return "ready", out
    if out in _errors:
        return "error", _errors[out]
    root = config.settings.roots[f["root_key"]]
    if s["kind"] == "file":
        src = os.path.normpath(os.path.join(root, s["rel"]))
        if not src.startswith(os.path.normpath(root) + os.sep):
            return "error", "Đường dẫn phụ đề không hợp lệ"
        try:
            _convert_file(src, s.get("fmt", "srt"), out)
            return "ready", out
        except Exception as e:  # noqa
            return "error", f"Không đọc được phụ đề: {str(e)[:150]}"
    with _lock:
        if out in _pending:
            return "pending", None
    _start_embedded(f, subs, want=idx)
    return "pending", None
