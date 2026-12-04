"""Phim tải từ AIOStreams: Vietsub dính trên hình / thuyết minh không nhãn được ghi nhận sau khi nhập; việc phim bộ đang
chọn nguồn từng tập mà máy chủ khởi động lại thì được tìm lại (tự động) hoặc báo lỗi (thành viên tự chọn)."""
import json
import os
import sys
import time

from conftest import ROOT
from test_api import title_by_name
from test_libclean import sql

sys.path.insert(0, ROOT)
from app.library import aio_fetch  # noqa: E402

NOW = int(time.time())


def add_job(t, status, files, auto=0):
    sql("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,title,source,rel,category,dest_name,files,auto,status,created_at,updated_at,finished_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (f"{t['kind']}:{t['tmdb_id']}", t["kind"], t["tmdb_id"], t["title_en"], aio_fetch.SOURCE, "tmdb:x", "Main", "x",
         json.dumps(files), auto, status, NOW - 100, NOW, NOW if status == "done" else None))
    return sql("SELECT MAX(id) FROM fetch_jobs")[0][0]


def test_burned_vietsub_marked(admin):
    tid = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"]
    t = dict(sql("SELECT * FROM titles WHERE id=?", (tid,))[0])
    old = [dict(r) for r in sql("SELECT id, added_at, vi_audio, vi_sub, vi_burn FROM files WHERE title_id=?", (tid,))]
    jid = add_job(t, "done", [{"rel": "Inside Out 2 (2024) Vietsub.mkv", "size": 0, "ep": None, "url": "https://x/i.m3u8", "hls": True}])
    try:
        sql("UPDATE files SET added_at=?, vi_burn=NULL, vi_sub=0 WHERE title_id=?", (NOW, tid))
        assert aio_fetch.mark_burned() >= 1
        rows = sql("SELECT vi_burn, vi_sub FROM files WHERE title_id=? AND status='active'", (tid,))
        assert all(r["vi_burn"] == "sub" and r["vi_sub"] == 1 for r in rows)
        files = admin.get(f"/api/titles/{tid}").json()["files"]
        assert files and all(f["has_vi_sub"] for f in files)
        assert aio_fetch.mark_burned() == 0  # đã ghi thì thôi
    finally:
        sql("DELETE FROM fetch_jobs WHERE id=?", (jid,))
        for f in old:
            sql("UPDATE files SET added_at=?, vi_audio=?, vi_sub=?, vi_burn=? WHERE id=?",
                (f["added_at"], f["vi_audio"], f["vi_sub"], f["vi_burn"], f["id"]))


def test_explicit_hint_and_old_files_untouched(admin):
    tid = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"]
    t = dict(sql("SELECT * FROM titles WHERE id=?", (tid,))[0])
    jid = add_job(t, "done", [{"rel": "Inside.Out.2.1080p.mkv", "size": 1, "ep": None, "url": "https://x/a.mkv", "vi": "tm"}])
    try:  # file có trước việc tải (added_at cũ) -> không phải file vừa tải, không gắn nhãn
        assert aio_fetch.mark_burned() == 0
    finally:
        sql("DELETE FROM fetch_jobs WHERE id=?", (jid,))


def test_recover_preparing(admin, monkeypatch):
    cloy = dict(sql("SELECT * FROM titles WHERE id=?", (title_by_name(admin, "Hạ Cánh Nơi Anh")["id"],))[0])
    a = add_job(cloy, "preparing", [], auto=1)
    m = add_job(cloy, "preparing", [], auto=0)
    called = []
    monkeypatch.setattr(aio_fetch, "auto_job", lambda k, i: called.append((k, i)))
    try:
        assert aio_fetch.recover(delay=0) == 2
        for _ in range(50):
            if called:
                break
            time.sleep(0.05)
        st = {r["id"]: r for r in sql("SELECT id, status, error FROM fetch_jobs WHERE id IN (?,?)", (a, m))}
        assert st[a]["status"] == "error" and "tự tìm lại" in st[a]["error"]
        assert st[m]["status"] == "error" and "chọn lại" in st[m]["error"]
        assert called == [("tv", cloy["tmdb_id"])]
    finally:
        sql("DELETE FROM fetch_jobs WHERE id IN (?,?)", (a, m))


def test_failed_aio_request_requeued(admin):
    """28/11: yêu cầu kẹt "Đã duyệt" sau khi việc tải AIOStreams lỗi -> về "Chờ" để tìm nguồn lại; lỗi ≥ 3 lần thì thôi."""
    t = {"kind": "movie", "tmdb_id": 990001, "title_en": "Fake"}
    uid = sql("SELECT MIN(id) FROM users")[0][0]
    sql("INSERT INTO requests(user_id,kind,tmdb_id,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        (uid, "movie", 990001, "Fake", "approved", NOW, NOW))
    jobs = []
    try:
        jobs.append(add_job(t, "error", []))
        assert aio_fetch.requeue_failed() == 0  # lỗi mới xảy ra: đợi 30 phút
        sql("UPDATE fetch_jobs SET updated_at=? WHERE id=?", (NOW - 3600, jobs[0]))
        assert aio_fetch.requeue_failed() == 1
        assert sql("SELECT status FROM requests WHERE tmdb_id=990001")[0][0] == "pending"
        # lỗi lần thứ 3 trong 7 ngày -> không đưa về nữa
        sql("UPDATE requests SET status='approved' WHERE tmdb_id=990001")
        jobs += [add_job(t, "error", []), add_job(t, "error", [])]
        sql("UPDATE fetch_jobs SET updated_at=? WHERE req_key='movie:990001'", (NOW - 3600,))
        assert aio_fetch.requeue_failed() == 0
    finally:
        sql("DELETE FROM requests WHERE tmdb_id=990001")
        sql("DELETE FROM fetch_jobs WHERE req_key='movie:990001'")
