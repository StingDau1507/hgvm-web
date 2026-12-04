"""Phim lẻ dưới 720p: tìm bản ≥ 720p chắc chắn đúng phim trên cloud, không kém tiếng Việt hơn -> tạo việc tải thay."""
import sys

from conftest import ROOT
from test_api import title_by_name
from test_libclean import sql

sys.path.insert(0, ROOT)
from app import config  # noqa: E402
from app.library import cloud  # noqa: E402


def cand(src, res, score=50):
    return {"source": src, "rel": f"X/{src}", "exact": True, "score": score, "quality": {"res": res}}


def test_lowres_upgrade(admin, monkeypatch):
    tid = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"]
    old = [dict(r) for r in sql("SELECT id, width, duration, vi_audio, vi_sub, vi_checked_at FROM files WHERE title_id=?", (tid,))]
    t0 = dict(sql("SELECT res_checked_at, res_note FROM titles WHERE id=?", (tid,))[0])
    sql("UPDATE titles SET res_checked_at=? WHERE status='active' AND kind='movie' AND id<>?", (cloud.db.now(), tid))
    sql("UPDATE titles SET res_checked_at=NULL WHERE id=?", (tid,))
    sql("UPDATE files SET width=640, duration=6000, vi_audio=1, vi_sub=0, vi_checked_at=1 WHERE title_id=?", (tid,))
    reads = {"TV1K": {"audio": False, "sub": True, "duration": 6010},      # chỉ phụ đề: kém hơn bản thuyết minh đang có
             "LTTA_2024": {"audio": True, "duration": 6020}}
    monkeypatch.setattr(cloud, "resolve", lambda *a, **k: ([cand("TV1K", 1080, 90), cand("TV1K1", 480, 80), cand("LTTA_2024", 720)], None))
    monkeypatch.setattr(cloud, "vi_check", lambda k, i, src, rel: reads[src])
    monkeypatch.setattr(cloud, "quota_paused", lambda: {})
    made = []
    monkeypatch.setattr(cloud, "create_job", lambda *a, **k: made.append((a, k)) or 4242)
    monkeypatch.setattr(config.settings, "cloud_auto", True)
    try:
        assert cloud.lowres_step() is True
        (a, k), = made
        assert a[2] == "LTTA_2024" and k["replace"] and k["upgrade"] == 3
        note = sql("SELECT res_note FROM titles WHERE id=?", (tid,))[0][0]
        assert "#4242" in note and "720p" in note
        assert cloud.lowres_step() is False   # vừa dò: 14 ngày sau mới dò lại
        assert cloud.upgrade_stats()["lowres"] >= 1
    finally:
        sql("UPDATE titles SET res_checked_at=NULL, res_note=NULL WHERE res_note IS NULL OR id<>?", (tid,))
        sql("UPDATE titles SET res_checked_at=?, res_note=? WHERE id=?", (t0["res_checked_at"], t0["res_note"], tid))
        for f in old:
            sql("UPDATE files SET width=?, duration=?, vi_audio=?, vi_sub=?, vi_checked_at=? WHERE id=?",
                (f["width"], f["duration"], f["vi_audio"], f["vi_sub"], f["vi_checked_at"], f["id"]))
