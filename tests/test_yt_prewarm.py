"""Làm nóng kênh YouTube (05/12/2026): hoãn sau khởi động, giới hạn số kênh làm mới song song – web .178 treo khi
59 kênh x 3 tab yt-dlp chạy cùng lúc lúc khởi động lạnh."""
import time

import pytest

from app import youtube as yt


@pytest.fixture
def fake(monkeypatch):
    chans = [{"channel": f"K{i}"} for i in range(10)]
    started = []
    monkeypatch.setattr(yt.db, "get_setting", lambda k: {f"K{i}": f"UC{i:022d}" for i in range(10)} if k == "yt_channel_ids" else None)
    monkeypatch.setattr(yt.db, "q", lambda *a, **k: chans)
    done = {}
    monkeypatch.setattr(yt, "_cache_get", lambda k: done.get(k))
    monkeypatch.setattr(yt, "_test_done", done, raising=False)
    monkeypatch.setattr(yt, "_channel_loader", lambda cid, name: name)

    def bg(key, fn):  # như _refresh_bg nhưng không chạy luồng: giữ trong _refreshing cho tới khi test xoá
        yt._refreshing.add(key)
        started.append(key)
    monkeypatch.setattr(yt, "_refresh_bg", bg)
    yt._refreshing.clear()
    yield started
    yt._refreshing.clear()


def test_delay_after_start(fake, monkeypatch):
    monkeypatch.setattr(yt, "PREWARM_DELAY", 240)
    monkeypatch.setattr(yt, "_LOADED_AT", time.time() - 10)
    yt.prewarm()
    assert fake == []


def test_parallel_limit_and_progress(fake, monkeypatch):
    monkeypatch.setattr(yt, "PREWARM_DELAY", 240)
    monkeypatch.setattr(yt, "PREWARM_PARALLEL", 2)
    monkeypatch.setattr(yt, "_LOADED_AT", time.time() - 300)
    yt.prewarm()
    assert len(fake) == 2
    yt.prewarm()                       # 2 kênh còn đang chạy -> không mở thêm
    assert len(fake) == 2
    yt._refreshing.discard(fake[0])    # 1 kênh xong (đã vào bộ nhớ đệm) -> mở đúng 1 kênh MỚI
    yt._test_done[fake[0]] = (time.time(), {})
    yt.prewarm()
    assert len(fake) == 3 and len(set(fake)) == 3


def test_disabled(fake, monkeypatch):
    monkeypatch.setattr(yt, "PREWARM_PARALLEL", 0)
    monkeypatch.setattr(yt, "_LOADED_AT", 0)
    yt.prewarm()
    assert fake == []


def test_other_refresh_keys_do_not_count(fake, monkeypatch):
    monkeypatch.setattr(yt, "PREWARM_PARALLEL", 2)
    monkeypatch.setattr(yt, "_LOADED_AT", 0)
    yt._refreshing.update({"s:tim kiem", "p:PLxyz"})   # tìm kiếm / danh sách phát người dùng mở không chiếm chỗ prewarm
    yt.prewarm()
    assert len(fake) == 2
