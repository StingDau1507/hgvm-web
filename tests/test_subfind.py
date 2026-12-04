"""Phụ đề Việt cộng đồng (SubDL/OpenSubtitles giả cục bộ): tìm, tải, kiểm tiếng Việt, căn thời gian theo phụ đề Anh/đoạn có tiếng,
hết lượt -> tạm nghỉ nguồn, web/app hiện "Tiếng Việt · cộng đồng" thay bản dịch máy."""
import io
import json
import os
import random
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import MEDIA, ROOT
from test_api import title_by_name
from test_libclean import sql

sys.path.insert(0, ROOT)
from app import subfind, subsync  # noqa: E402
from app.stream import subs as subs_mod  # noqa: E402


def _timeline(n=200, seed=1):
    rnd = random.Random(seed)
    t, out = 3.0, []
    for _ in range(n):
        t += rnd.uniform(0.2, 6.0)
        d = rnd.uniform(0.8, 4.0)
        out.append((round(t, 3), round(t + d, 3)))
        t += d
    return out


def _srt(cues, text):
    def ts(x):
        ms = int(round(x * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i + 1}\n{ts(a)} --> {ts(b)}\n{text(i)}\n\n" for i, (a, b) in enumerate(cues)).encode()


VI = lambda i: f"Xin chào, đây là câu thoại số {i}"   # noqa: E731
EN = lambda i: f"Hello, this is line {i}"   # noqa: E731


def test_sync_recovers_shift_scale_and_cut():
    ref = _timeline(300)
    for s, o in ((1.0, 0.0), (1.0, 12.4), (25 / 23.976, -31.0)):
        cues = [((a - o) / s, (b - o) / s) for a, b in ref]
        r = subsync.fit(cues, ref)
        assert r["ok"], r
        _, s2, o2 = r["parts"][0]
        assert abs(s2 - s) < 1e-6 and abs(o2 - o) < 0.2
    # bản cắt khác: nửa sau lệch thêm 8 giây
    cues = [(a, b) if i < 150 else (a - 8, b - 8) for i, (a, b) in enumerate(ref)]
    r = subsync.fit(cues, ref)
    assert r["ok"] and len(r["parts"]) == 2 and abs(r["parts"][1][2] - 8) < 0.2
    out = subsync.apply([(a, b, "x") for a, b in cues], r["parts"])
    assert abs(out[200][0] - ref[200][0]) < 0.2 and abs(out[10][0] - ref[10][0]) < 0.2
    # phụ đề phim khác -> không nhận
    assert not subsync.fit(_timeline(300, seed=7), ref)["ok"]
    vtt = subsync.to_vtt([(1.5, 2.25, "Chào")])
    assert subsync.parse(vtt) == [(1.5, 2.25, "Chào")]


def test_members_pick_episode_and_hash(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Show.S01E01.srt", b"1")
        z.writestr("Show.S01E02.srt", b"2")
        z.writestr("readme.txt", b"x")
    got = subfind.members(buf.getvalue(), 2)
    assert [n for n, _ in got] == ["Show.S01E02.srt"]
    assert subfind.members(b"1\n00:00:01,000 --> 00:00:02,000\nx\n", None)[0][0] == "sub.srt"
    p = tmp_path / "v.bin"
    p.write_bytes(bytes(range(256)) * 1024)
    h = subfind.moviehash(str(p))
    assert len(h) == 16 and h == subfind.moviehash(str(p))


REF = _timeline(200, seed=3)
SHIFT = 5.0
STATE = {"subdl_limit": False, "calls": []}


def _zip(name, data):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, data)
    return buf.getvalue()


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        STATE["calls"].append(self.path)
        if self.path.startswith("/api/v1/subtitles"):
            if "api_key=KEYSUBDL1" not in self.path:
                return self._send(403, json.dumps({"status": False, "error": "not_authorized"}).encode())
            if "type=movie" in self.path:
                subs = [{"language": "VI", "url": "/subtitle/en-wrong.zip", "release_name": "Inside.Out.2.WEB", "name": "a"},
                        {"language": "VI", "url": "/subtitle/vi-good.zip", "release_name": "Inside.Out.2.1080p.WEB-DL", "name": "b"}]
            else:
                subs = [{"language": "VI", "url": "/subtitle/season.zip", "release_name": "CLOY.S01", "name": "c", "season": 1,
                         "episode": None, "episode_from": None, "episode_end": 0, "full_season": True}]
            return self._send(200, json.dumps({"status": True, "subtitles": subs}).encode())
        if self.path.startswith("/subtitle/"):
            if STATE["subdl_limit"]:
                return self._send(429, json.dumps({"error": "daily_limit"}).encode())
            shifted = [(a + SHIFT, b + SHIFT) for a, b in REF]   # bản phụ đề chậm hơn phim 5 giây
            if "en-wrong" in self.path:   # ghi là tiếng Việt nhưng thực ra tiếng Anh -> bỏ
                return self._send(200, _zip("x.srt", _srt(REF, EN)))
            if "vi-good" in self.path:
                return self._send(200, _zip("Inside.Out.2.vi.srt", _srt(shifted, VI)))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("CLOY.S01E01.srt", _srt(shifted, VI))
                z.writestr("CLOY.S01E02.srt", _srt(_timeline(200, seed=9), VI))
            return self._send(200, buf.getvalue())
        self._send(404, b"{}")

    def _send(self, code, b):
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setattr(subfind, "SUBDL_API", base + "/api/v1/")
    monkeypatch.setattr(subfind, "SUBDL_DL", base)
    monkeypatch.setattr(subfind, "GAP", 0)
    from app import config
    monkeypatch.setattr(config.settings, "roots", {k: os.path.join(MEDIA, k) for k in ("xpen240", "xpen250")})
    STATE.update(subdl_limit=False, calls=[])
    subfind.status["pause"].clear()
    import shutil
    shutil.rmtree(os.path.join(config.settings.data_dir, "subs", "find"), ignore_errors=True)
    yield
    srv.shutdown()


def test_find_flow(admin, fake):
    subfind.ensure_schema()
    from app import config
    mv = dict(sql("SELECT * FROM files WHERE title_id=? AND status='active' LIMIT 1",
                  (title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"],))[0])
    ep = dict(sql("""SELECT f.* FROM files f JOIN episodes e ON e.id=f.episode_id WHERE f.title_id=? AND e.season=1 AND e.episode=1""",
                  (title_by_name(admin, "Hạ Cánh Nơi Anh")["id"],))[0])
    rel = os.path.join(os.path.dirname(mv["rel_path"]), "find.en.srt")
    with open(os.path.join(MEDIA, mv["root_key"], rel), "wb") as fh:
        fh.write(_srt(REF, EN))
    old = subfind.db.get_setting("subfind")
    vad = os.path.join(config.settings.data_dir, "vi-detect", "vad", f"{ep['id']}.json")
    try:
        sql("DELETE FROM sub_finds")
        sql("UPDATE files SET subs=?, vi_probe='none', vi_audio=0, vi_sub=0 WHERE id=?",
            (json.dumps(json.loads(mv["subs"]) + [{"kind": "file", "rel": rel, "lang": "en", "forced": False, "fmt": "srt"}]), mv["id"]))
        sql("UPDATE files SET vi_probe='none', vi_audio=0, vi_sub=0 WHERE id=?", (ep["id"],))
        # khoá nhập qua Cài đặt, trang chỉ thấy dạng che
        assert admin.post("/api/admin/subfind", json={"subdl_key": "KEYSUBDL1"}).json()
        ov = admin.get("/api/admin/subfind").json()
        assert ov["subdl_key"] and "KEYSUBDL1" not in json.dumps(ov)
        assert subfind.enqueue() >= 2 and subfind.enqueue() == 0
        # phim lẻ trước: bản đầu là tiếng Anh -> bỏ, bản sau tiếng Việt lệch 5 giây -> căn theo phụ đề Anh
        assert subfind.run_one()
        s = dict(sql("SELECT * FROM sub_finds WHERE file_id=?", (mv["id"],))[0])
        assert s["state"] == "done" and s["provider"] == "subdl", s
        det = json.loads(s["detail"])
        assert det["ref"] == "en" and abs(det["parts"][0][2] + SHIFT) < 0.2
        cues = subsync.parse(open(subfind.comm_path(mv["id"]), encoding="utf-8").read())
        assert abs(cues[0][0] - REF[0][0]) < 0.2 and "câu thoại số 0" in cues[0][2]
        # web/app: "Tiếng Việt · cộng đồng" ở cuối, thay bản dịch máy
        fr = dict(sql("SELECT * FROM files WHERE id=?", (mv["id"],))[0])
        allsubs = subs_mod.all_subs(fr)
        assert allsubs[-1]["kind"] == "comm" and not any(x["kind"] == "gen" for x in allsubs)
        st, p = subs_mod.get_vtt(fr, allsubs, len(allsubs) - 1)
        assert st == "ready"
        from app.stream.api import _sub_list
        assert _sub_list(allsubs)[-1]["label"] == "Tiếng Việt · cộng đồng"
        # tập phim bộ không có phụ đề Anh: chờ dò tiếng nói (yêu cầu gửi cho tools/videtect)
        sql("UPDATE sub_finds SET state='done' WHERE file_id<>? AND file_id<>?", (mv["id"], ep["id"]))
        assert subfind.run_one()
        s = dict(sql("SELECT * FROM sub_finds WHERE file_id=?", (ep["id"],))[0])
        assert s["state"] == "wait_ref", s
        want = json.load(open(os.path.join(config.settings.data_dir, "vi-detect", "vad-want.json")))
        assert any(w["id"] == ep["id"] for w in want)
        os.makedirs(os.path.dirname(vad), exist_ok=True)
        json.dump({"size": ep["size"], "mtime": ep["mtime"], "speech": REF}, open(vad, "w"))
        sql("UPDATE sub_finds SET next_at=0 WHERE file_id=?", (ep["id"],))
        assert subfind.run_one()
        s = dict(sql("SELECT * FROM sub_finds WHERE file_id=?", (ep["id"],))[0])
        assert s["state"] == "done" and json.loads(s["detail"])["ref"] == "vad", s
        # quản trị báo bản sai -> bỏ bản đó, tìm lại (gói cả mùa đã có trong bộ đệm, không tải lại)
        assert admin.post(f"/api/admin/subfind/item/{ep['id']}", json={"action": "reject"}).json()
        s = dict(sql("SELECT * FROM sub_finds WHERE file_id=?", (ep["id"],))[0])
        assert s["state"] == "queued" and json.loads(s["detail"])["rejected"] and not os.path.exists(subfind.comm_path(ep["id"]))
        n_dl = sum(1 for c in STATE["calls"] if c.startswith("/subtitle/"))
        assert subfind.run_one()
        assert dict(sql("SELECT state FROM sub_finds WHERE file_id=?", (ep["id"],))[0])["state"] == "notfound"
        assert sum(1 for c in STATE["calls"] if c.startswith("/subtitle/")) == n_dl
        # hết lượt tải ngày -> nghỉ SubDL, việc giữ nguyên chờ
        import shutil
        shutil.rmtree(os.path.join(config.settings.data_dir, "subs", "find", "dl"), ignore_errors=True)
        STATE["subdl_limit"] = True
        sql("UPDATE sub_finds SET state='queued', detail=NULL WHERE file_id=?", (ep["id"],))
        assert subfind.run_one() is False
        assert subfind.status["pause"]["subdl"] > subfind.time.time() + 3600
        assert dict(sql("SELECT state FROM sub_finds WHERE file_id=?", (ep["id"],))[0])["state"] == "queued"
    finally:
        # bộ đệm phụ đề Anh của file (cùng chỉ số với phụ đề test_subtr thêm vào sau) -> xoá
        cp = subs_mod._cache_path(mv, len(json.loads(mv["subs"])))
        if os.path.exists(cp):
            os.remove(cp)
        sql("DELETE FROM sub_finds")
        subfind.db.set_setting("subfind", old or {})
        for p in (subfind.comm_path(mv["id"]), subfind.comm_path(ep["id"]), os.path.join(MEDIA, mv["root_key"], rel), vad):
            if os.path.exists(p):
                os.remove(p)
        sql("UPDATE files SET subs=?, vi_probe=NULL, vi_audio=?, vi_sub=? WHERE id=?", (mv["subs"], mv["vi_audio"], mv["vi_sub"], mv["id"]))
        sql("UPDATE files SET vi_probe=NULL, vi_audio=?, vi_sub=? WHERE id=?", (ep["vi_audio"], ep["vi_sub"], ep["id"]))
