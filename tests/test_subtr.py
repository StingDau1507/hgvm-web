"""Phụ đề Việt dịch máy (Gemini): nhiều khoá xoay vòng, hết lượt -> tạm dừng rồi dịch tiếp đúng chỗ dở, phụ đề mới hiện cho web/app.
Dùng máy chủ Gemini giả cục bộ (không gọi Google)."""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import MEDIA, ROOT
from test_api import title_by_name
from test_libclean import sql

sys.path.insert(0, ROOT)
from app import subtr  # noqa: E402
from app.stream import subs as subs_mod  # noqa: E402

KEY_OK = "AIzaSyOK" + "x" * 31
KEY_DAY = "AIzaSyDAY" + "y" * 30
CALLS = []
MODE = {}
BUSY = set()   # mô hình đang quá tải (503)
DROP = []      # bỏ sót câu có số thứ tự này (một lần)


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        key = self.headers.get("x-goog-api-key")
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        CALLS.append(key)
        mode = MODE.get(key, "ok")
        if self.path.split("/models/")[1].split(":")[0] in BUSY:
            return self._send(503, {"error": {"code": 503, "message": "This model is currently experiencing high demand.", "status": "UNAVAILABLE"}})
        if mode == "day":
            return self._send(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                 "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "40s"}]}})
        if mode == "invalid":
            return self._send(400, {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}})
        user = d["contents"][0]["parts"][0]["text"]
        arr = json.loads(user[user.rindex('[{"i"'):])
        out = [{"i": x["i"], "t": f"Câu tiếng Việt số {x['i']} được dịch"} for x in arr if not (DROP and x["i"] == DROP[0])]
        if DROP and any(x["i"] == DROP[0] for x in arr):
            DROP.pop()
        self._send(200, {"candidates": [{"content": {"parts": [{"text": json.dumps(out, ensure_ascii=False)}]}}]})

    def _send(self, code, js):
        b = json.dumps(js).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_gemini(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HGVM_GEMINI_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(subtr, "MIN_GAP", 0)
    from app import config
    monkeypatch.setattr(config.settings, "roots", {k: os.path.join(MEDIA, k) for k in ("xpen240", "xpen250")})
    CALLS.clear()
    MODE.clear()
    BUSY.clear()
    DROP.clear()
    subtr._key_state.clear()
    subtr.status.update(pause_until=None, message=None)
    yield
    srv.shutdown()


def test_helpers():
    cues = subtr.parse_vtt("WEBVTT\n\nNOTE x\n\n1\n00:00:01.000 --> 00:00:02.000\n<i>Hello</i>\nthere\n\n00:00:03.000 --> 00:00:04.000\n\n")
    assert cues == [("00:00:01.000 --> 00:00:02.000", ["Hello", "there"])]
    got = subtr._check_chunk('```json\n[{"i": 0, "t": "Xin chào"}, {"i": 1, "t": "Tạm biệt"}]\n```', [0, 1])
    assert got == {0: "Xin chào", 1: "Tạm biệt"}
    with pytest.raises(subtr.Partial) as e:
        subtr._check_chunk('[{"i": 0, "t": "Xin chào"}, {"i": 1, "t": "Một"}, {"i": 2, "t": ""}]', [0, 1, 2])
    assert e.value.got == {0: "Xin chào", 1: "Một"} and e.value.miss == [2]
    with pytest.raises(ValueError):
        subtr._check_chunk('[{"i": 0, "t": "Xin chào"}]', [0, 1, 2])
    subs = [{"kind": "emb", "i": 0, "lang": "eng", "title": "English SDH", "codec": "subrip"},
            {"kind": "emb", "i": 1, "lang": "eng", "forced": True, "codec": "subrip"},
            {"kind": "emb", "i": 2, "lang": "eng", "codec": "hdmv_pgs_subtitle"},
            {"kind": "emb", "i": 3, "lang": "eng", "title": "English", "codec": "subrip"}]
    assert subtr.en_source(subs) == 3
    assert subtr.en_source(subs[:3]) == 0
    assert subtr.en_source(subs[1:3]) is None
    t = subtr._pt_midnight(time.time())
    assert 0 < t - time.time() <= 86400 + 120


def _setup_file(admin):
    tid = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"]
    f = dict(sql("SELECT * FROM files WHERE title_id=? AND status='active' LIMIT 1", (tid,))[0])
    rel = os.path.join(os.path.dirname(f["rel_path"]), "test.en.srt")
    with open(os.path.join(MEDIA, f["root_key"], rel), "w") as fh:
        for n in range(320):   # 3 đoạn (150 + 150 + 20 câu)
            fh.write(f"{n + 1}\n00:{n // 60:02d}:{n % 60:02d},000 --> 00:{n // 60:02d}:{n % 60:02d},900\nLine {n}\n\n")
    subs = json.loads(f["subs"] or "[]") + [{"kind": "file", "rel": rel, "lang": "en", "forced": False, "fmt": "srt"}]
    sql("UPDATE files SET subs=?, vi_probe='none', vi_audio=0, vi_sub=0 WHERE id=?", (json.dumps(subs), f["id"]))
    sql("UPDATE files SET vi_probe=NULL WHERE id<>?", (f["id"],))
    return f, rel


def test_translate_rotate_pause_resume(admin, fake_gemini):
    f, rel = _setup_file(admin)
    old_cfg = subtr.db.get_setting("subtr")
    try:
        sql("DELETE FROM sub_jobs")
        # nhập khoá qua API cài đặt (nhiều khoá một lần, khoá sai dạng bị bỏ)
        r = admin.post("/api/admin/subtr", json={"add_keys": f"API key: \"{KEY_DAY}\"\n{KEY_OK}, x\u00e9u-12345678901234567890\n{KEY_OK}"}).json()
        assert r["added"] == 2 and r["skipped"] == 2 and "ký tự lạ" in r["bad"][0] and r["tested"] == 2
        e = admin.post("/api/admin/subtr", json={"add_keys": KEY_OK})
        assert e.status_code == 400 and "đã có" in e.json()["error"]
        # dạng khoá mới (dài hơn, có dấu chấm) vẫn nhận
        assert subtr.RE_KEY.fullmatch("AQ.Ab8RN6" + "k" * 60)
        ov = admin.get("/api/admin/subtr").json()
        assert len(ov["keys"]) == 2 and all(KEY_OK not in json.dumps(k) for k in ov["keys"])   # trang chỉ thấy khoá che
        assert subtr.enqueue() == 1 and subtr.enqueue() == 0
        j = dict(sql("SELECT * FROM sub_jobs WHERE file_id=?", (f["id"],))[0])
        # khoá 1 hết lượt ngày, khoá 2 dùng được -> xoay sang khoá 2
        MODE[KEY_DAY] = "day"
        calls = {"n": 0}

        def stop_after_first_chunk():   # dừng giữa chừng (vd. tắt máy chủ) sau đoạn đầu
            calls["n"] += 1
            return calls["n"] > 1
        assert subtr.run_job(j, stop_after_first_chunk) == "paused"
        kid_day = next(k["id"] for k in subtr.cfg()["keys"] if k["key"] == KEY_DAY)
        assert subtr._key_state[f"{kid_day}|{subtr.cfg()['models'][0]}"]["until"] > time.time() + 3600   # nghỉ tới nửa đêm giờ Thái Bình Dương
        work = json.load(open(subtr._work_path(f["id"])))
        assert len(work["vi"]) == 150
        # khoá còn lại cũng hết lượt -> tạm dừng, không mất tiến độ
        MODE[KEY_OK] = "day"
        assert subtr.run_job(j) == "paused" and subtr.status["pause_until"]
        assert len(json.load(open(subtr._work_path(f["id"])))["vi"]) == 150
        # có lượt lại -> dịch tiếp phần còn lại (2 đoạn), không dịch lại đoạn đầu
        MODE[KEY_OK] = "ok"
        subtr._key_state.clear()
        MODE[KEY_DAY] = "ok"
        CALLS.clear()
        DROP.append(200)   # mô hình bỏ sót 1 câu -> chỉ gửi lại câu đó
        assert subtr.run_job(j) == "done"
        assert len(CALLS) == 3
        out = open(subtr.gen_path(f["id"]), encoding="utf-8").read()
        assert out.startswith("WEBVTT") and "Câu tiếng Việt số 319 được dịch" in out and "05:19.000 -->" in out
        assert not os.path.exists(subtr._work_path(f["id"]))
        sql("UPDATE sub_jobs SET state='done' WHERE id=?", (j["id"],))
        # web/app thấy thêm phụ đề "dịch máy" ở cuối danh sách, phục vụ được
        fr = dict(sql("SELECT * FROM files WHERE id=?", (f["id"],))[0])
        allsubs = subs_mod.all_subs(fr)
        assert allsubs[-1]["kind"] == "gen"
        st, p = subs_mod.get_vtt(fr, allsubs, len(allsubs) - 1)
        assert st == "ready" and "được dịch" in open(p, encoding="utf-8").read()
        from app.stream.api import _sub_list
        assert _sub_list(allsubs)[-1]["label"] == "Tiếng Việt · dịch máy"
        tid = fr["title_id"]
        d = admin.get(f"/api/titles/{tid}").json()
        assert any(x.get("vi_machine") for x in d["files"])
        # khoá hỏng -> đánh dấu hỏng
        MODE[KEY_OK] = "invalid"
        kid_ok = next(k["id"] for k in subtr.cfg()["keys"] if k["key"] == KEY_OK)
        assert subtr.test_key(kid_ok)["ok"] is False
        assert subtr._key_state[kid_ok]["until"] == -1
    finally:
        sql("DELETE FROM sub_jobs")
        subtr.db.set_setting("subtr", old_cfg)
        for p in (subtr.gen_path(f["id"]), os.path.join(MEDIA, f["root_key"], rel)):
            if os.path.exists(p):
                os.remove(p)
        sql("UPDATE files SET subs=?, vi_probe=NULL, vi_audio=?, vi_sub=? WHERE id=?", (f["subs"], f["vi_audio"], f["vi_sub"], f["id"]))


def test_model_fallback(fake_gemini, monkeypatch):
    """Mô hình đầu quá tải (503) -> dùng mô hình sau; 2.5 Flash cũ (Google ngừng cấp) tự đổi sang mặc định mới."""
    monkeypatch.setattr(subtr, "cfg", lambda: {"enabled": True, "model": "a", "models": ["gemini-3.5-flash", "gemini-3.5-flash-lite"],
                                               "keys": [{"id": "k1", "key": KEY_OK}]})
    BUSY.add("gemini-3.5-flash")
    (k, m), _ = subtr._pick_key()
    assert m == "gemini-3.5-flash"
    with pytest.raises(subtr.QuotaError):
        subtr.gemini(k, m, "s", '[{"i": 0, "t": "Hi"}]')
    (k, m), _ = subtr._pick_key()
    assert m == "gemini-3.5-flash-lite"
    assert "Câu tiếng Việt" in subtr.gemini(k, m, "s", '[{"i": 0, "t": "Hi"}]')
    # không trả lời (quá thời gian chờ) cũng coi như quá tải, không làm hỏng việc dịch
    url = os.environ["HGVM_GEMINI_URL"]
    monkeypatch.setenv("HGVM_GEMINI_URL", "http://127.0.0.1:9")
    with pytest.raises(subtr.QuotaError):
        subtr.gemini(k, "gemini-x", "s", "[]", timeout=2)
    assert subtr._key_state["k1|gemini-x"]["until"] > time.time() + 60
    monkeypatch.setenv("HGVM_GEMINI_URL", url)
    r = subtr.test_key("k1")
    assert r["ok"] and r["model"] == "gemini-3.5-flash-lite"


def test_old_default_model_replaced():
    old = subtr.db.get_setting("subtr")
    try:
        subtr.db.set_setting("subtr", {"model": "gemini-2.5-flash", "keys": []})
        assert subtr.cfg()["models"] == ["gemini-3-flash-preview", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    finally:
        subtr.db.set_setting("subtr", old)


def test_movies_first_newest_first(admin):
    """30/11: phim lẻ tải về trước (mới nhất trước), hết phim lẻ mới dịch phim bộ – kể cả bộ đang có người xem."""
    mv = [dict(r) for r in sql("""SELECT f.id, f.title_id, f.added_at FROM files f JOIN titles t ON t.id=f.title_id
                                  WHERE t.kind='movie' AND f.status='active' LIMIT 2""")]
    tv = dict(sql("""SELECT f.id, f.title_id FROM files f JOIN titles t ON t.id=f.title_id
                     WHERE t.kind='tv' AND f.status='active' LIMIT 1""")[0])
    now = int(time.time())
    try:
        sql("DELETE FROM sub_jobs")
        sql("UPDATE files SET added_at=? WHERE id=?", (now - 86400, mv[0]["id"]))
        sql("UPDATE files SET added_at=? WHERE id=?", (now - 60, mv[1]["id"]))   # vừa tải về
        for f in (tv, mv[0], mv[1]):
            sql("INSERT INTO sub_jobs(file_id,title_id,src_idx,state,created_at,updated_at) VALUES(?,?,0,'queued',?,?)",
                (f["id"], f["title_id"], now, now))
        sql("INSERT OR REPLACE INTO progress(user_id,title_id,episode_id,position,duration,finished,updated_at) VALUES(1,?,'',10,100,0,?)",
            (tv["title_id"], now))
        order = []
        while (j := subtr._next_job()):
            order.append(j["file_id"])
        assert order == [mv[1]["id"], mv[0]["id"], tv["id"]]
    finally:
        sql("DELETE FROM sub_jobs")
        sql("DELETE FROM progress WHERE title_id=? AND position=10", (tv["title_id"],))
        for f in mv:
            sql("UPDATE files SET added_at=? WHERE id=?", (f["added_at"], f["id"]))


def test_check_chunk_tolerates_control_chars():
    """30/11: Gemini để ký tự tab/xuống dòng thật trong chuỗi JSON -> trước đây việc dịch lỗi "Invalid control character"."""
    got = subtr._check_chunk('[{"i": 0, "t": "Xin\tchào"}, {"i": 1, "t": "Dòng một\nDòng hai"}]', [0, 1])
    assert got[0].startswith("Xin") and "Dòng hai" in got[1]


def test_asr_transcript_translated(admin, fake_gemini):
    """Giai đoạn 4 (04/12/2026): phim lẻ không có phụ đề nào để dịch, không tìm được phụ đề cộng đồng -> nhờ videtect chép lời
    (asr-want.json), chép xong -> dịch bản chép lời thành phụ đề "dịch máy"."""
    tid = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"]
    f = dict(sql("SELECT * FROM files WHERE title_id=? AND status='active' LIMIT 1", (tid,))[0])
    old_cfg = subtr.db.get_setting("subtr")
    asr = os.path.join(subtr._asr_dir(), f"{f['id']}.json")
    want_p = os.path.join(os.path.dirname(subtr._asr_dir()), "asr-want.json")
    try:
        sql("DELETE FROM sub_jobs")
        sql("DELETE FROM sub_finds")
        sql("UPDATE files SET vi_probe=NULL WHERE id<>?", (f["id"],))
        sql("UPDATE files SET subs='[]', vi_probe='none', vi_audio=0, vi_sub=0 WHERE id=?", (f["id"],))
        assert admin.post("/api/admin/subtr", json={"add_keys": KEY_OK}).status_code == 200
        assert subtr.enqueue_asr() == 0 and not os.path.exists(want_p) or json.load(open(want_p)) == []  # chưa tìm phụ đề cộng đồng
        now = int(time.time())
        sql("INSERT INTO sub_finds(file_id,title_id,state,created_at,updated_at) VALUES(?,?,'notfound',?,?)", (f["id"], tid, now, now))
        assert subtr.enqueue_asr() == 0
        assert [w["id"] for w in json.load(open(want_p))] == [f["id"]]
        os.makedirs(subtr._asr_dir(), exist_ok=True)
        json.dump({"size": f["size"], "mtime": f["mtime"], "lang": "ko",
                   "cues": [[n * 2.0, n * 2.0 + 1.5, f"대사 {n} 이것은 아주 긴 문장입니다 정말로 아주 길어서 두 줄로 나눠야 합니다"] for n in range(40)]},
                  open(asr, "w"), ensure_ascii=False)
        assert subtr.enqueue_asr() == 1 and json.load(open(want_p)) == []
        j = dict(sql("SELECT * FROM sub_jobs WHERE file_id=?", (f["id"],))[0])
        assert j["src_idx"] == subtr.ASR_SRC and j["state"] == "queued"
        cues = subtr._source_cues(f, subtr.ASR_SRC)
        assert cues[1][0] == "00:00:02.000 --> 00:00:03.500" and len(cues[1][1]) == 2
        assert subtr.run_job(j) == "done"
        out = open(subtr.gen_path(f["id"]), encoding="utf-8").read()
        assert "00:01:18.000 --> 00:01:19.500\nCâu tiếng Việt số 39 được dịch" in out
        # tiếng nói hoá ra là tiếng Việt -> không dịch
        sql("DELETE FROM sub_jobs")
        json.dump({"size": f["size"], "mtime": f["mtime"], "lang": "vi", "cues": []}, open(asr, "w"))
        assert subtr.enqueue_asr() == 0
        assert sql("SELECT state, error FROM sub_jobs WHERE file_id=?", (f["id"],))[0]["error"] == "Tiếng nói là tiếng Việt"
        # cả phim là tiếng Việt -> đánh dấu có thuyết minh, không dịch
        sql("DELETE FROM sub_jobs")
        json.dump({"size": f["size"], "mtime": f["mtime"], "lang": "vi", "cues": [[n, n + 0.5, "câu"] for n in range(60)]}, open(asr, "w"))
        assert subtr.enqueue_asr() == 0 and not sql("SELECT 1 FROM sub_jobs WHERE file_id=?", (f["id"],))
        r = sql("SELECT vi_burn, vi_audio FROM files WHERE id=?", (f["id"],))[0]
        assert (r["vi_burn"], r["vi_audio"]) == ("tm", 1)
        sql("UPDATE files SET vi_burn=? WHERE id=?", (f["vi_burn"], f["id"]))
    finally:
        sql("DELETE FROM sub_jobs")
        sql("DELETE FROM sub_finds")
        subtr.db.set_setting("subtr", old_cfg)
        for p in (subtr.gen_path(f["id"]), asr, want_p):
            if os.path.exists(p):
                os.remove(p)
        sql("UPDATE files SET subs=?, vi_probe=NULL, vi_audio=?, vi_sub=? WHERE id=?", (f["subs"], f["vi_audio"], f["vi_sub"], f["id"]))
