"""GĐ C: đầu não chạy ở máy KHÔNG mount nguồn cloud (.178 chưa có rclone).
Yêu cầu: /cloud trống/không có -> KHÔNG xoá chỉ mục cloud, KHÔNG ghi chặn file/tạm dừng nguồn, KHÔNG tìm nguồn
(yêu cầu chờ nguyên trạng), dọn thư viện hoãn, quản trị "tìm lại nguồn" báo 503 mà không ghi đè ứng viên cũ.
Dịch (Ollama) tắt: không đánh dấu gì, việc dịch còn nguyên chờ máy có Ollama."""
import json

import pytest

from app import config, db
from app.library import cloud, libclean, translate

SRC_REL = ("TV1K1", "Movies/X/Phim Giu Lai (2020) {tmdb-999999801}")


@pytest.fixture
def seeded(admin, monkeypatch, tmp_path):
    """Chỉ mục cloud có sẵn (như lúc home làm đầu não) + gốc cloud TRỐNG (như .178)."""
    root = tmp_path / "cloud"
    root.mkdir()
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    with db.tx():
        db.x("DELETE FROM cloud_items WHERE tmdb_id=999999801")
        db.x("INSERT INTO cloud_items(source,rel,kind,year,tmdb_id,label,seen_at) VALUES(?,?,?,?,?,?,?)",
             (*SRC_REL, "movie", 2020, 999999801, "Phim Giu Lai (2020) {tmdb-999999801}", db.now()))
    prev = db.get_setting("cloud_sources") or {}
    db.set_setting("cloud_sources", {**prev, "updated": db.now() - 10, "tried": db.now() - 10})
    db.set_setting("cloud_blocked", {})
    yield root
    db.x("DELETE FROM cloud_items WHERE tmdb_id=999999801")


def counts():
    return {s: db.q1("SELECT COUNT(*) FROM cloud_items WHERE source=?", (s,))[0] for s in cloud.SOURCES}


@pytest.mark.parametrize("layout", ["missing", "empty_root", "empty_source_dirs"])
def test_index_kept_when_cloud_not_mounted(seeded, layout, tmp_path, monkeypatch):
    if layout == "missing":
        monkeypatch.setattr(config.settings, "cloud_root", str(tmp_path / "khong-co"))
    elif layout == "empty_source_dirs":  # autofs/rclone tạo sẵn thư mục mount nhưng chưa mount
        for s in cloud.SOURCES:
            (seeded / s).mkdir()
    before = counts()
    updated = db.get_setting("cloud_sources")["updated"]
    assert before["TV1K1"] >= 1
    assert cloud.mounted() is False
    cloud.index_refresh()
    assert counts() == before                                    # không xoá chỉ mục nguồn nào
    st = db.get_setting("cloud_sources")
    assert st["updated"] == updated                              # không coi là "đã làm mới"
    assert len(st["errors"]) == len(cloud.SOURCES)


def test_partial_mount_only_refreshes_mounted_source(seeded):
    (seeded / "LTTA_New").mkdir()
    (seeded / "LTTA_New" / "Phim Moi (2024)").mkdir()
    before = counts()
    assert cloud.mounted() is True and cloud.mounted("LTTA_New") and not cloud.mounted("TV1K1")
    cloud.index_refresh()
    after = counts()
    assert after["TV1K1"] == before["TV1K1"]                     # nguồn chưa mount: giữ nguyên
    assert after["LTTA_New"] == 1


def test_resolve_does_not_block_or_pause_when_not_mounted(seeded, monkeypatch):
    """Đọc cục bộ lỗi vì chưa mount -> không ghi chặn file / tạm dừng nguồn (sẽ khoá oan khi máy có mount làm đầu não)."""
    quota0 = db.get_setting("cloud_quota")
    info = {"title_en": "Phim Giu Lai", "year": 2020, "date": "2020-01-01", "primary": cloud.name_variants("Phim Giu Lai"),
            "alts": set(), "genres": [], "countries": ["US"], "language": "en", "episodes": None}
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: info)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    cands, _ = cloud.resolve("movie", 999999801)               # đọc thư mục lỗi -> chỉ điểm -100, không chặn
    assert [c["source"] for c in cands] == [SRC_REL[0]] and cands[0]["score"] == -100 and not cands[0].get("blocked")
    # đọc thư mục được nhưng đọc file lỗi (vi_check) – đường dẫn tới classify_unreadable
    q = {"files": [], "videos": 1, "size": 10**10, "max_file": 10**10, "res": 1080, "src": "WEB-DL", "codec": "h264",
         "audio": "aac", "vi_audio": False, "hdr": False, "subs": 0, "vi_subs": False, "eps": [], "standard": True}
    monkeypatch.setattr(cloud, "probe", lambda *a, **k: q)
    monkeypatch.setattr(cloud, "vi_check", lambda *a: (_ for _ in ()).throw(OSError("Transport endpoint is not connected")))
    monkeypatch.setattr(cloud, "source_alive", lambda *a, **k: pytest.fail("không được đọc thử nguồn khi chưa mount"))
    cands, _ = cloud.resolve("movie", 999999801)
    assert "chưa mount" in cands[0]["vi"]["how"] and not cands[0].get("blocked")
    assert (db.get_setting("cloud_blocked") or {}) == {}
    assert db.get_setting("cloud_quota") == quota0


def test_runner_reported_quota_still_pauses_when_not_mounted(seeded, monkeypatch):
    """Lỗi do runner (máy CÓ mount, vd home) báo về vẫn được xếp loại như cũ dù đầu não không mount."""
    monkeypatch.setattr(cloud, "source_alive", lambda *a, **k: False)
    what, _ = cloud.classify_unreadable(SRC_REL[0], SRC_REL[1], "không đọc được file")
    assert what == "source" and SRC_REL[0] in cloud.quota_paused()
    db.set_setting("cloud_quota", {})


def test_scheduler_does_not_resolve_when_not_mounted(seeded, monkeypatch):
    started = []
    monkeypatch.setattr(cloud, "resolve_pending", lambda *a, **k: started.append(1))
    monkeypatch.setattr(cloud.threading, "Thread", lambda target, **k: type("T", (), {"start": lambda s: target()})())
    cloud.maybe_refresh()
    assert started == []
    (seeded / "TV1K").mkdir()
    (seeded / "TV1K" / "TV Shows").mkdir()                      # mount lại -> tìm nguồn như cũ
    cloud.maybe_refresh()
    assert started == [1]


def test_libclean_verify_waits_without_probe(seeded, monkeypatch):
    monkeypatch.setattr(cloud, "probe", lambda *a: pytest.fail("không được đọc cloud khi chưa mount"))
    monkeypatch.setattr(libclean, "nas_info", lambda t: {"res": 1080, "eps": set(), "vi": False, "size": 1, "main": 1})
    v = libclean.verify({"kind": "movie", "tmdb_id": 999999801})
    assert v["ok"] is False and v.get("wait") is True and "chưa mount" in v["why"]
    assert (db.get_setting("cloud_blocked") or {}) == {}


def test_admin_resolve_503_keeps_candidates(seeded, admin):
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999801, "title": "Phim Giu Lai", "year": 2020}).status_code == 200
    old = json.dumps([{"source": SRC_REL[0], "rel": SRC_REL[1], "exact": True}])
    db.x("UPDATE requests SET candidates=? WHERE kind='movie' AND tmdb_id=999999801", (old,))
    # máy chủ test chạy tiến trình riêng với cloud_root mặc định (/cloud không có trên máy test)
    r = admin.post("/api/admin/requests/resolve", {"kind": "movie", "tmdb_id": 999999801})
    assert r.status_code == 503
    assert db.q1("SELECT candidates FROM requests WHERE kind='movie' AND tmdb_id=999999801")[0] == old


def test_translate_off_leaves_work_pending(admin, monkeypatch):
    monkeypatch.setattr(config.settings, "translate_url", "")
    monkeypatch.setattr(translate.titles, "normalize_all", lambda: None)
    n0 = db.q1("SELECT COUNT(*) FROM translations")[0]
    todo0 = len(translate._targets())
    monkeypatch.setattr(translate, "translate", lambda *a: pytest.fail("không được gọi dịch khi tắt"))
    translate.run_once()
    assert db.q1("SELECT COUNT(*) FROM translations")[0] == n0  # không ghi "đã thử"/lỗi -> không mất lượt
    assert len(translate._targets()) == todo0                    # việc dịch còn nguyên, chờ máy có Ollama
