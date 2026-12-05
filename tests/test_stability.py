"""Gói ổn định (05/12/2026) – web .178 đứng -> keepalived chk_web lỗi -> VIP chuyển máy.

Nguyên nhân đo được (DB sao chép, container tạm):
 (a) lập chỉ mục cloud: 1 giao dịch DELETE cả nguồn + INSERT lại; cloud_names thiếu chỉ mục item_id -> ON DELETE CASCADE quét cả
     bảng: xoá 2.331 dòng TV1K giữ khoá ghi 13,5 s (LTTA_Meback ~60 s > busy_timeout 30 s -> "database is locked").
 (b) quét nhanh: substr(rel_path,1,?)=? không dùng được chỉ mục -> 11 ms x 22 nghìn thư mục = 9–10 phút CPU mỗi lượt.
 (c) worker API ghi last_seen MỌI lời gọi, ngay trên vòng sự kiện -> chờ khoá = cả web đứng.
 (d) /healthz không đụng DB; loopwatch ghi ngăn xếp khi vòng sự kiện đứng ≥ 1 s.
Các test "repro_*" dựng lại đúng cách làm CŨ để chứng minh test bắt được lỗi; test còn lại kiểm bản sửa.
"""
import asyncio
import logging
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
import time

import pytest
from starlette.requests import Request

from app import config, db, loopwatch, worker_api as wa
from app.library import cloud

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def fresh(monkeypatch):
    d = tempfile.mkdtemp(prefix="hgvm-st-")
    monkeypatch.setattr(config.settings, "data_dir", d)
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.migrate()
    wa.ensure_schema()
    yield d


def _fill_cloud(src, n, names_per=5, start=0):
    rows = []
    for i in range(start, start + n):
        rows.append((f"Phim/Ten {i} (2020)", "movie", 2020, None, f"Ten {i} (2020)", [f"ten {i}", f"name {i}", f"x{i}", f"y{i}", f"z{i}"][:names_per]))
    return rows


# ---------- (b) truy vấn tiền tố dùng chỉ mục ----------
def test_prefix_hi():
    assert db.prefix_hi("Movies/A/") == "Movies/A0"
    assert db.prefix_hi("a") == "b"
    with pytest.raises(ValueError):
        db.prefix_hi("")


def test_prefix_range_equals_substr():
    """Tương đương CHÍNH XÁC với substr trên tên khó: Unicode, ký tự ngay sau '/' ('0'), tên là tiền tố của tên khác."""
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE files(root_key TEXT, rel_path TEXT, UNIQUE(root_key, rel_path))")
    names = ["Movies/A/x.mkv", "Movies/A/y/z.mkv", "Movies/A0/x.mkv", "Movies/A.b/x.mkv", "Movies/A/", "Movies/A",
             "Movies/AB/x.mkv", "Movies/Á/x.mkv", "Movies/Tụ Bảo Tiên Bồn (2024)/a.mkv", "Movies/Tụ Bảo Tiên Bồn (2024) 2/a.mkv",
             "Movies/A/\U0001F600.mkv", "Movies/A/ă.mkv", "Movies/a/x.mkv"]
    c.executemany("INSERT INTO files VALUES('k', ?)", [(n,) for n in names])
    c.execute("INSERT INTO files VALUES('k2', 'Movies/A/x.mkv')")
    for pre in ["Movies/A/", "Movies/A0/", "Movies/Á/", "Movies/Tụ Bảo Tiên Bồn (2024)/", "Movies/", "M"]:
        a = sorted(r[0] for r in c.execute("SELECT rel_path FROM files WHERE root_key='k' AND substr(rel_path,1,?)=?", (len(pre), pre)))
        b = sorted(r[0] for r in c.execute("SELECT rel_path FROM files WHERE root_key='k' AND rel_path>=? AND rel_path<?",
                                          (pre, db.prefix_hi(pre))))
        assert a == b, pre
    plan = " ".join(str(r) for r in c.execute("EXPLAIN QUERY PLAN SELECT 1 FROM files WHERE root_key=? AND rel_path>=? AND rel_path<?",
                                              ("k", "a/", "a0")))
    assert "rel_path>?" in plan or "rel_path>=?" in plan or "rel_path>" in plan   # dùng chỉ mục (root_key, rel_path)


def test_scanner_has_no_substr_prefix():
    s = (ROOT / "app/library/scanner.py").read_text(encoding="utf-8")
    assert "substr(rel_path" not in s
    assert s.count("db.prefix_hi(") >= 2


def test_prefix_query_speed(fresh):
    """Repro (b): 40 nghìn dòng files – substr chậm hơn truy vấn khoảng hàng trăm lần."""
    c = db.conn()
    c.execute("CREATE TABLE f2(root_key TEXT, rel_path TEXT, UNIQUE(root_key, rel_path))")
    c.executemany("INSERT INTO f2 VALUES('xpen240', ?)", [(f"TV_Shows/Korea/Phim {i}/S01E01.mkv",) for i in range(40000)])
    pre = "TV_Shows/Korea/Phim 39999/"
    t = time.perf_counter()
    for _ in range(20):
        c.execute("SELECT 1 FROM f2 WHERE root_key=? AND substr(rel_path,1,?)=? LIMIT 1", ("xpen240", len(pre), pre)).fetchall()
    old = time.perf_counter() - t
    t = time.perf_counter()
    for _ in range(20):
        c.execute("SELECT 1 FROM f2 WHERE root_key=? AND rel_path>=? AND rel_path<? LIMIT 1", ("xpen240", pre, db.prefix_hi(pre))).fetchall()
    new = time.perf_counter() - t
    assert new * 20 < old, (old, new)


# ---------- (a) chỉ mục cloud ghi theo lô ----------
def test_cloud_names_item_index_migrated(fresh):
    idx = [r[1] for r in db.q("PRAGMA index_list(cloud_names)")]
    assert "cloud_names_item" in idx


def _contents(src):
    out = {}
    for r in db.q("SELECT id, rel, kind, year, tmdb_id, label FROM cloud_items WHERE source=?", (src,)):
        names = sorted(n["name"] for n in db.q("SELECT name FROM cloud_names WHERE item_id=?", (r["id"],)))
        out[r["rel"]] = (r["kind"], r["year"], r["tmdb_id"], r["label"], names)
    return out


def test_index_apply_diff(fresh):
    rows = _fill_cloud("TV1K", 450)
    assert cloud._index_apply("TV1K", rows, 1000, batch=100, pause=0) == (450, 0, 0)
    assert _contents("TV1K") == {r[0]: (r[1], r[2], r[3], r[4], sorted(r[5])) for r in rows}
    # nguồn khác không bị đụng
    cloud._index_apply("TV1K1", _fill_cloud("TV1K1", 10), 1000, pause=0)
    # lần 2: bỏ 50 đầu, đổi 1 phim (mã TMDB), đổi tên 1 phim (thứ tự tên khác KHÔNG tính là đổi), thêm 30
    rows2 = rows[50:] + _fill_cloud("TV1K", 30, start=1000)
    rows2[0] = rows2[0][:3] + (777,) + rows2[0][4:]
    rows2[1] = rows2[1][:5] + (list(reversed(rows2[1][5])),)
    rows2[2] = rows2[2][:5] + (["ten moi"],)
    ins, upd, dele = cloud._index_apply("TV1K", rows2, 2000, batch=64, pause=0)
    assert (ins, upd, dele) == (30, 2, 50)
    assert _contents("TV1K") == {r[0]: (r[1], r[2], r[3], r[4], sorted(r[5])) for r in rows2}
    assert len(_contents("TV1K1")) == 10
    # tên của phim bị bỏ cũng bị xoá (ON DELETE CASCADE)
    assert db.q1("SELECT COUNT(*) FROM cloud_names WHERE item_id NOT IN (SELECT id FROM cloud_items)")[0] == 0
    assert db.q1("SELECT MIN(seen_at) FROM cloud_items WHERE source='TV1K'")[0] == 2000
    # lần 3 không đổi gì -> không thêm/sửa/xoá
    assert cloud._index_apply("TV1K", rows2, 3000, pause=0) == (0, 0, 0)


def _max_write_wait(fn, timeout=0.5):
    """Chạy fn ở luồng nền; luồng chính ghi liên tục (như handler trên vòng sự kiện) với busy_timeout = timeout.
    Trả (chờ lâu nhất, số lần 'database is locked')."""
    path = db.db_path()
    done = threading.Event()
    err = []

    def bg():
        try:
            fn()
        except Exception as e:  # noqa
            err.append(e)
        finally:
            done.set()
    c = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    c.execute("CREATE TABLE IF NOT EXISTS ping(t REAL)")
    th = threading.Thread(target=bg)
    th.start()
    worst, locked = 0.0, 0
    while not done.is_set():
        t = time.perf_counter()
        try:
            c.execute("INSERT INTO ping VALUES(?)", (t,))
        except sqlite3.OperationalError as e:
            assert "locked" in str(e)
            locked += 1
        worst = max(worst, time.perf_counter() - t)
        time.sleep(0.01)
    th.join()
    assert not err, err
    return worst, locked


def _old_index_refresh(src, rows, now):
    """Cách làm CŨ (trước gói ổn định): một giao dịch xoá cả nguồn rồi chèn lại."""
    with db.tx():
        db.x("DELETE FROM cloud_items WHERE source=?", (src,))
        for rel, kind, year, tid, label, names in rows:
            iid = db.x("INSERT INTO cloud_items(source,rel,kind,year,tmdb_id,label,seen_at) VALUES(?,?,?,?,?,?,?)",
                       (src, rel, kind, year, tid, label, now)).lastrowid
            db.conn().executemany("INSERT INTO cloud_names(item_id,name) VALUES(?,?)", [(iid, n) for n in names])


def test_repro_database_locked_old_cloud_index(fresh):
    """Repro (a): không có chỉ mục item_id + một giao dịch lớn -> lệnh ghi khác chờ quá busy_timeout -> 'database is locked'."""
    db.x("DROP INDEX cloud_names_item")
    _old_index_refresh("TV1K", _fill_cloud("TV1K", 3000), 1)
    _old_index_refresh("X", _fill_cloud("X", 6000, start=10000), 1)    # cloud_names lớn như thật (~45 nghìn dòng)
    worst, locked = _max_write_wait(lambda: _old_index_refresh("TV1K", _fill_cloud("TV1K", 3000), 2))
    assert locked >= 1 or worst >= 0.5, (worst, locked)


def test_cloud_index_new_never_blocks_writers(fresh):
    """Bản sửa: cùng dữ liệu, lô nhỏ + chỉ mục -> lệnh ghi khác không bao giờ chờ quá 0,5 s, không 'locked'."""
    cloud._index_apply("TV1K", _fill_cloud("TV1K", 3000), 1, pause=0)
    cloud._index_apply("X", _fill_cloud("X", 6000, start=10000), 1, pause=0)
    rows = _fill_cloud("TV1K", 2500, start=500) + _fill_cloud("TV1K", 600, start=5000)   # bỏ 500, thêm 600
    worst, locked = _max_write_wait(lambda: cloud._index_apply("TV1K", rows, 2, batch=200, pause=0.01))
    assert locked == 0 and worst < 0.5, (worst, locked)


def test_index_refresh_uses_batches():
    s = (ROOT / "app/library/cloud.py").read_text(encoding="utf-8")
    body = s[s.index("def index_refresh():"):s.index("def index_status():")]
    assert 'DELETE FROM cloud_items WHERE source=?' not in body          # hết xoá cả nguồn trong 1 giao dịch
    assert "_index_apply(src, rows, db.now())" in body
    assert "time.sleep(INDEX_PAUSE)" in body


# ---------- (c) worker API: last_seen ghi thưa ----------
def _req(tok, ip="192.168.88.242"):
    return Request({"type": "http", "method": "POST", "path": "/api/worker/claim", "headers": [(b"authorization", f"Bearer {tok}".encode())],
                    "client": (ip, 5555), "query_string": b""})


def test_worker_last_seen_throttled(fresh, monkeypatch):
    tok = wa.create_worker("home", {"yt": True})
    writes = []
    real_x = db.x

    def spy(sql, params=()):
        if sql.startswith("UPDATE workers SET last_seen_at"):
            writes.append(params)
        return real_x(sql, params)
    monkeypatch.setattr(db, "x", spy)
    t = [10_000]
    monkeypatch.setattr(db, "now", lambda: t[0])
    wa._worker(_req(tok))                 # lần đầu: ghi
    for _ in range(20):                   # 20 lời gọi trong 29 s: không ghi
        t[0] += 1
        wa._worker(_req(tok))
    assert len(writes) == 1
    wa._worker(_req(tok, "192.168.88.243"))   # đổi IP: ghi ngay
    assert len(writes) == 2
    t[0] += wa.SEEN_EVERY                 # đủ 30 s: ghi
    wa._worker(_req(tok, "192.168.88.243"))
    assert len(writes) == 3
    r = db.q1("SELECT last_seen_at, last_ip FROM workers WHERE name='home'")
    assert (r["last_seen_at"], r["last_ip"]) == (t[0], "192.168.88.243")


# ---------- (d) healthz + loopwatch ----------
def test_healthz_never_touches_db(fresh, monkeypatch):
    from app import main

    def boom(*a, **k):
        raise AssertionError("healthz không được đụng DB")
    monkeypatch.setattr(db, "conn", boom)
    req = Request({"type": "http", "method": "GET", "path": "/healthz", "headers": [], "client": ("192.168.88.5", 1), "query_string": b""})
    r = asyncio.run(main.health(req))
    assert r.status_code == 200 and b'"ok":true' in r.body.replace(b" ", b"")
    assert b"lag_ms" in r.body
    req = Request({"type": "http", "method": "GET", "path": "/healthz", "headers": [], "client": ("8.8.8.8", 1), "query_string": b""})
    r = asyncio.run(main.health(req))
    assert r.body.replace(b" ", b"") == b'{"ok":true}'           # ngoài mạng nhà: không lộ số liệu


def test_loopwatch_logs_blocking_stack(monkeypatch, caplog):
    """Repro (d): một handler chặn vòng sự kiện 1,5 s -> loopwatch ghi WARNING kèm tên hàm đang chặn."""
    monkeypatch.setattr(loopwatch, "STALL", 0.5)
    monkeypatch.setattr(loopwatch, "CHECK", 0.1)
    monkeypatch.setitem(loopwatch._state, "thread", None)
    monkeypatch.setitem(loopwatch._state, "stalls", 0)

    def handler_ghi_db_cho_khoa():
        time.sleep(1.5)       # như db.x() chờ khoá ghi trên vòng sự kiện

    async def main_():
        stop = loopwatch.start(asyncio.get_running_loop())
        await asyncio.sleep(0.3)
        handler_ghi_db_cho_khoa()
        await asyncio.sleep(0.5)
        stop.set()
    with caplog.at_level(logging.WARNING, logger="hgvm.loopwatch"):
        asyncio.run(main_())
    text = caplog.text
    assert "vòng sự kiện đứng" in text and "handler_ghi_db_cho_khoa" in text
    assert re.search(r"chạy lại sau 1\.\d s", text)
    assert loopwatch.lag_ms()["stalls"] == 1 and loopwatch.lag_ms()["max_lag_ms"] >= 1400
