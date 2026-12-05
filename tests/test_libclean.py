"""Giữ Xpen dưới ngưỡng: chuyển phim sang Xpen kia khi còn chỗ, chỉ dọn khi cả hai gần đầy, mọi việc chờ duyệt,
phim bị dọn giữ chờ (vẫn xem được) rồi mới xoá hẳn. Chạy trong tiến trình test với ổ/cloud giả; phần dịch vụ host dùng thư mục tạm."""
import json
import os
import sqlite3
import sys
import time

import pytest

from conftest import DATA, ROOT
from test_api import title_by_name

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import import_runner  # noqa: E402
from app.library import cleanup, cloud, libclean  # noqa: E402

NOW = int(time.time())
TB = 10**12


def sql(q, p=()):
    c = sqlite3.connect(os.path.join(DATA, "hgvm.db"), timeout=10)
    c.row_factory = sqlite3.Row
    try:
        r = c.execute(q, p).fetchall()
        c.commit()
        return r
    finally:
        c.close()


@pytest.fixture
def lib(admin, monkeypatch):
    film = dict(sql("SELECT * FROM titles WHERE id=?", (title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"],))[0])
    cloy = dict(sql("SELECT * FROM titles WHERE id=?", (title_by_name(admin, "Hạ Cánh Nơi Anh")["id"],))[0])
    assert film["root_key"] == "xpen240" and cloy["root_key"] == "xpen250"
    files0 = {t["id"]: [dict(r) for r in sql("SELECT id, root_key, status, missing_since FROM files WHERE title_id=?", (t["id"],))]
              for t in (film, cloy)}
    old = NOW - 400 * 86400
    sql("INSERT OR REPLACE INTO settings(key,value) VALUES('watch_history_since', ?)", (str(old),))
    sql("INSERT OR REPLACE INTO settings(key,value) VALUES('cloud_sources', ?)", (f'{{"updated": {NOW}}}',))
    for t in (film, cloy):
        sql("UPDATE files SET added_at=? WHERE title_id=?", (old, t["id"]))
        sql("UPDATE plays SET started_at=?, last_seen=?, ended_at=? WHERE title_id=?", (old, old, old, t["id"]))
        sql("UPDATE progress SET updated_at=? WHERE title_id=?", (old, t["id"]))
        sql("DELETE FROM watchlist WHERE title_id=?", (t["id"],))
        sql("UPDATE titles SET keep=0, moved_from=NULL WHERE id=?", (t["id"],))
        sql("INSERT OR REPLACE INTO cloud_items(source,rel,kind,tmdb_id,label,seen_at) VALUES(?,?,?,?,?,?)",
            ("TV1K1" if t["kind"] == "movie" else "TV1K", f"X/{t['title_en']} {{tmdb-{t['tmdb_id']}}}", t["kind"], t["tmdb_id"], "x", NOW))
    eps = sorted({f"S{r[0]:02d}E{r[1]:02d}" for r in sql("""SELECT e.season, e.episode FROM files f JOIN episodes e ON e.id=f.episode_id
                                                            WHERE f.title_id=? AND f.status='active'""", (cloy["id"],))})

    class Fake:
        disks = {"xpen240": (100 * TB, 40 * TB), "xpen250": (100 * TB, 81 * TB)}
        sizes = {}

    def probe(src, rel):
        vids = [{"rel": f"{e}.mkv", "size": 10**9, "ep": e} for e in (eps if src == "TV1K" else ["film"])]
        return {"files": vids, "videos": len(vids), "size": 10**15, "max_file": 10**15, "res": 2160, "eps": eps}

    real_pool, real_move = libclean.pool, libclean.move_pool

    def sized(fn):  # dung lượng giả (phim test chỉ vài MB) để tính ngưỡng theo TB
        def w(rk):
            return [{**dict(r), "size": Fake.sizes[r["id"]]} for r in fn(rk) if r["id"] in Fake.sizes]
        return w

    monkeypatch.setattr(libclean, "disk", lambda rk: Fake.disks.get(rk))
    monkeypatch.setattr(cloud, "mounted", lambda source=None: True)  # cloud giả (probe giả) = đang mount
    monkeypatch.setattr(libclean, "pool", sized(real_pool))
    monkeypatch.setattr(libclean, "move_pool", sized(real_move))
    real_wait = libclean.ltta_waiting
    Fake.real_wait = staticmethod(real_wait)
    monkeypatch.setattr(libclean, "ltta_waiting", lambda: 0)  # DB test có yêu cầu LTTA từ test khác
    monkeypatch.setattr(libclean, "ongoing", lambda t: False)
    monkeypatch.setattr(libclean, "read_ok", lambda path, sz, timeout=60: (True, None))
    monkeypatch.setattr(libclean, "_exists_on", lambda rk, rel: False)
    monkeypatch.setattr(cloud, "probe", probe)
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True})
    monkeypatch.setattr(cloud, "quota_paused", lambda: {})
    monkeypatch.setattr(cleanup, "runner_alive", lambda: True)
    from app import config
    monkeypatch.setattr(config.settings, "roots", {"xpen240": "/tmp/hgvm-media/xpen240", "xpen250": "/tmp/hgvm-media/xpen250"})
    sql("DELETE FROM cleanups WHERE scope='lib'")
    sql("DELETE FROM clean_batches WHERE scope='lib'")
    yield film, cloy, Fake
    sql("DELETE FROM cleanups WHERE scope='lib'")
    sql("DELETE FROM clean_batches WHERE scope='lib'")
    sql("DELETE FROM settings WHERE key='watch_history_since'")
    for t in (film, cloy):
        for f in files0[t["id"]]:
            sql("UPDATE files SET root_key=?, status=?, missing_since=?, added_at=? WHERE id=?",
                (f["root_key"], f["status"], f["missing_since"], NOW, f["id"]))
        sql("""UPDATE titles SET root_key=?, rel_dir=?, status='active', missing_since=NULL, moved_from=NULL, moved_at=NULL, keep=0
               WHERE id=?""", (t["root_key"], t["rel_dir"], t["id"]))
        sql("DELETE FROM cloud_items WHERE tmdb_id=? AND source IN ('TV1K','TV1K1')", (t["tmdb_id"],))


def rows(*ids):
    return {r["title_id"]: dict(r) for r in sql("SELECT * FROM cleanups WHERE scope='lib' AND title_id IN (%s)" % ",".join("?" * len(ids)), ids)}


def one(cid):
    return sql("SELECT * FROM cleanups WHERE id=?", (cid,))[0]


def ops():
    cleanup.export()
    return json.load(open(os.path.join(DATA, "import", "fetch", "cleanup.json")))["ops"]


def test_pick_fewest():
    c = [{"id": i, "size": s} for i, s in enumerate([1, 2, 3, 10, 50])]
    got, rest = libclean.pick_fewest(c, 9)
    assert [x["size"] for x in got] == [10] and rest < 0   # 1 phim nhỏ nhất đủ bù
    got, rest = libclean.pick_fewest(c, 60)
    assert [x["size"] for x in got] == [50, 10]
    got, rest = libclean.pick_fewest(c, 60, cap=20)        # ổ nhận chỉ còn 20
    assert sum(x["size"] for x in got) <= 20 and rest > 0
    got, _ = libclean.pick_fewest(c, 9, ok=lambda x: x["size"] != 10)
    assert [x["size"] for x in got] == [50]


def test_full_disk_moves_to_other_xpen_after_approval(lib):
    film, cloy, fake = lib
    fake.sizes = {cloy["id"]: 7 * TB}
    libclean.run()
    r = rows(cloy["id"])[cloy["id"]]
    assert r["action"] == "move" and r["state"] == "proposed" and r["src_root"] == "xpen250" and r["dest_root"] == "xpen240"
    assert not [o for o in ops() if o["op"] == "move"]          # chưa duyệt -> chưa làm gì
    libclean.run()                                              # đang chờ duyệt -> không đề xuất thêm
    assert len(sql("SELECT * FROM clean_batches WHERE scope='lib' AND state='proposed'")) == 1
    assert "CHUYỂN sang xpen240" in sql("SELECT text FROM clean_batches WHERE id=?", (r["batch"],))[0][0]
    assert "Đã duyệt" in libclean.decide(r["batch"], True, "test")
    o = [o for o in ops() if o["op"] == "move"]
    assert o and o[0]["src_root"] == "xpen250" and o[0]["dst_root"] == "xpen240" and o[0]["rel_dir"] == cloy["rel_dir"]
    # dịch vụ host chép xong -> đổi đường dẫn trong DB (giữ id file) -> cho xoá bản cũ -> xong
    assert libclean.sync_item(one(r["id"]), {"status": "copied"})
    t = sql("SELECT * FROM titles WHERE id=?", (cloy["id"],))[0]
    assert t["root_key"] == "xpen240" and t["moved_from"] == "xpen250"
    assert {x["root_key"] for x in sql("SELECT root_key FROM files WHERE title_id=?", (cloy["id"],))} == {"xpen240"}
    libclean.step()
    assert [o for o in ops() if o["op"] == "delete_src"]
    libclean.sync_item(one(r["id"]), {"status": "src_deleted"})
    assert one(r["id"])["state"] == "moved"


def test_moves_wait_for_ltta_downloads(lib, monkeypatch):
    film, cloy, fake = lib
    fake.sizes = {cloy["id"]: 7 * TB}
    libclean.run()
    bid = rows(cloy["id"])[cloy["id"]]["batch"]
    # có yêu cầu chỉ có nguồn ở LTTA chưa tải -> huỷ đề xuất chuyển đang chờ, không đề xuất lại, không dọn thay
    cand = json.dumps([{"source": "LTTA_2024", "rel": "x", "exact": True}])
    rid = sql("""INSERT INTO requests(user_id,kind,tmdb_id,title,status,candidates,backlog,created_at,updated_at)
                 VALUES(1,'movie',999001,'LTTA x','pending',?,1,?,?) RETURNING id""", (cand, NOW, NOW))[0][0]
    try:
        assert fake.real_wait() >= 1
        monkeypatch.setattr(libclean, "ltta_waiting", fake.real_wait)
        libclean.run()
        assert sql("SELECT state FROM clean_batches WHERE id=?", (bid,))[0][0] == "cancelled"
        assert rows(cloy["id"])[cloy["id"]]["state"] == "cancelled"
        assert sql("SELECT COUNT(*) FROM clean_batches WHERE scope='lib' AND state='proposed'")[0][0] == 0
        assert "LTTA" in libclean._state["message"]
    finally:
        sql("DELETE FROM requests WHERE id=?", (rid,))
    monkeypatch.setattr(libclean, "ltta_waiting", lambda: 0)
    libclean.run()  # tải LTTA xong -> đề xuất lại (huỷ không phải từ chối)
    assert sql("SELECT COUNT(*) FROM cleanups WHERE title_id=? AND state='proposed'", (cloy["id"],))[0][0] == 1


def test_both_full_cleans_fewest_hold_then_purge(lib):
    film, cloy, fake = lib
    fake.disks = {"xpen240": (100 * TB, 81 * TB), "xpen250": (100 * TB, 79 * TB)}
    fake.sizes = {film["id"]: 7 * TB, cloy["id"]: 2 * TB}
    libclean.run()
    it = rows(film["id"], cloy["id"])
    assert list(it) == [film["id"]] and it[film["id"]]["action"] == "clean"   # ít phim nhất: 1 phim 7 TB đủ bù 6 TB
    r = it[film["id"]]
    assert r["dest_root"] is None   # ổ kia cũng gần đầy -> giữ chờ tại chỗ
    libclean.decide(r["batch"], True, "test")
    r = one(r["id"])
    assert r["state"] == "held" and r["hold_until"] > NOW + 13 * 86400
    assert sql("SELECT status FROM titles WHERE id=?", (film["id"],))[0][0] == "active"   # vẫn xem được
    # hết hạn giữ chờ, không ai xem -> kiểm tra lại TV1K -> xoá hẳn
    sql("UPDATE cleanups SET hold_until=? WHERE id=?", (NOW - 1, r["id"]))
    libclean.purge_checks()
    assert [o for o in ops() if o["op"] == "purge" and o["rel_dir"] == film["rel_dir"]]
    libclean.sync_item(one(r["id"]), {"status": "purged"})
    assert sql("SELECT status FROM titles WHERE id=?", (film["id"],))[0][0] == "missing"


def test_clean_held_on_other_xpen_when_room(lib):
    film, cloy, fake = lib
    fake.disks = {"xpen240": (100 * TB, 81 * TB), "xpen250": (100 * TB, 72 * TB)}  # 250 > 70% (không nhận chuyển) nhưng < 78%
    fake.sizes = {film["id"]: 5 * TB}
    libclean.run()
    r = rows(film["id"])[film["id"]]
    assert r["action"] == "clean" and r["dest_root"] == "xpen250"
    libclean.decide(r["batch"], True, "test")
    assert [o for o in ops() if o["op"] == "move" and o["dst_root"] == "xpen250"]
    libclean.sync_item(one(r["id"]), {"status": "copied"})
    libclean.step()
    libclean.sync_item(one(r["id"]), {"status": "src_deleted"})
    r = one(r["id"])
    assert r["state"] == "held" and r["root_key"] == "xpen250"
    assert sql("SELECT root_key, status FROM titles WHERE id=?", (film["id"],))[0][:] == ("xpen250", "active")


def test_watched_during_hold_is_kept(lib):
    film, cloy, fake = lib
    fake.disks = {"xpen240": (100 * TB, 81 * TB), "xpen250": (100 * TB, 79 * TB)}
    fake.sizes = {film["id"]: 7 * TB}
    libclean.run()
    r = rows(film["id"])[film["id"]]
    libclean.decide(r["batch"], True, "test")
    t = int(time.time()) + 5
    sql("INSERT INTO plays(user_id,title_id,started_at,last_seen,ended_at) VALUES(1,?,?,?,?)", (film["id"], t, t, t + 1))
    try:
        libclean.step()
        assert one(r["id"])["state"] == "kept"
    finally:
        sql("DELETE FROM plays WHERE title_id=? AND started_at=?", (film["id"], t))


def test_moved_titles_cleaned_first_without_idle_rule(lib):
    film, cloy, fake = lib
    fake.disks = {"xpen240": (100 * TB, 81 * TB), "xpen250": (100 * TB, 79 * TB)}
    fake.sizes = {film["id"]: 9 * TB, cloy["id"]: 7 * TB}
    # Hạ Cánh Nơi Anh từng được chuyển sang xpen240, mới có người xem 10 ngày trước
    sql("UPDATE titles SET root_key='xpen240', moved_from='xpen250' WHERE id=?", (cloy["id"],))
    sql("UPDATE files SET root_key='xpen240' WHERE title_id=?", (cloy["id"],))
    sql("INSERT INTO plays(user_id,title_id,started_at,last_seen,ended_at) VALUES(1,?,?,?,?)",
        (cloy["id"], NOW - 864000, NOW - 864000, NOW - 864000))
    try:
        libclean.run()
        it = rows(film["id"], cloy["id"])
        assert list(it) == [cloy["id"]] and it[cloy["id"]]["action"] == "clean" and "dọn trước" in it[cloy["id"]]["reason"]
    finally:
        sql("DELETE FROM plays WHERE title_id=? AND started_at=?", (cloy["id"], NOW - 864000))


@pytest.fixture
def same_disk(lib):
    """Cả hai phim trên xpen240 (phim bộ đặt cạnh, không phải phim chuyển sang), bản 1080p, điểm TMDB bình thường."""
    film, cloy, fake = lib
    fake.disks = {"xpen240": (100 * TB, 81 * TB), "xpen250": (100 * TB, 79 * TB)}
    keep = {t["id"]: (t["rating"], t["vote_count"]) for t in (film, cloy)}
    w0 = [dict(r) for r in sql("SELECT f.id, f.width FROM files f WHERE f.title_id IN (?,?)", (film["id"], cloy["id"]))]
    sql("UPDATE titles SET root_key='xpen240' WHERE id=?", (cloy["id"],))
    sql("UPDATE files SET root_key='xpen240' WHERE title_id=?", (cloy["id"],))
    sql("UPDATE files SET width=1920 WHERE title_id IN (?,?)", (film["id"], cloy["id"]))
    sql("UPDATE titles SET rating=6.8, vote_count=500 WHERE id IN (?,?)", (film["id"], cloy["id"]))
    yield film, cloy, fake
    for tid, (r, v) in keep.items():
        sql("UPDATE titles SET rating=?, vote_count=? WHERE id=?", (r, v, tid))
    for f in w0:
        sql("UPDATE files SET width=? WHERE id=?", (f["width"], f["id"]))
    sql("DELETE FROM settings WHERE key='chart_hot'")


def test_low_rated_or_low_quality_cleaned_first_without_idle_rule(same_disk):
    film, cloy, fake = same_disk
    fake.sizes = {film["id"]: 7 * TB, cloy["id"]: 9 * TB}   # bình thường sẽ chọn phim 7 TB (nhỏ nhất đủ bù 6 TB)
    sql("UPDATE titles SET rating=4.2, vote_count=300 WHERE id=?", (cloy["id"],))
    t = NOW - 5 * 86400   # mới có người xem 5 ngày trước: điểm thấp thì không cần chờ 180 ngày
    sql("INSERT INTO plays(user_id,title_id,started_at,last_seen,ended_at) VALUES(1,?,?,?,?)", (cloy["id"], t, t, t))
    try:
        libclean.run()
        it = rows(film["id"], cloy["id"])
        assert list(it) == [cloy["id"]] and "điểm TMDB thấp (4.2)" in it[cloy["id"]]["reason"]
    finally:
        sql("DELETE FROM plays WHERE title_id=? AND started_at=?", (cloy["id"], t))
    sql("DELETE FROM cleanups WHERE scope='lib'")
    sql("DELETE FROM clean_batches WHERE scope='lib'")
    sql("UPDATE titles SET rating=6.8 WHERE id=?", (cloy["id"],))
    sql("UPDATE files SET width=720 WHERE title_id=?", (cloy["id"],))   # bản dưới 720p
    libclean.run()
    it = rows(film["id"], cloy["id"])
    assert list(it) == [cloy["id"]] and "chất lượng thấp (720 px)" in it[cloy["id"]]["reason"]


def test_hot_and_classic_cleaned_last(same_disk):
    film, cloy, fake = same_disk
    fake.sizes = {film["id"]: 7 * TB, cloy["id"]: 9 * TB}
    sql("UPDATE titles SET rating=8.4, vote_count=12000 WHERE id=?", (film["id"],))   # bất hủ
    libclean.run()
    it = rows(film["id"], cloy["id"])
    assert list(it) == [cloy["id"]]
    sql("DELETE FROM cleanups WHERE scope='lib'")
    sql("DELETE FROM clean_batches WHERE scope='lib'")
    sql("UPDATE titles SET rating=6.8, vote_count=500 WHERE id=?", (film["id"],))
    sql("INSERT OR REPLACE INTO settings(key,value) VALUES('chart_hot', ?)", (json.dumps({f"tv:{cloy['tmdb_id']}": NOW - 100 * 86400}),))
    fake.sizes = {film["id"]: 9 * TB, cloy["id"]: 7 * TB}
    libclean.run()
    assert list(rows(film["id"], cloy["id"])) == [film["id"]]   # phim bộ hot 100 ngày trước -> để sau
    sql("DELETE FROM cleanups WHERE scope='lib'")
    sql("DELETE FROM clean_batches WHERE scope='lib'")
    fake.sizes = {film["id"]: 2 * TB, cloy["id"]: 7 * TB}      # phim thường không đủ -> mới tới phim hot
    libclean.run()
    it = rows(film["id"], cloy["id"])
    assert set(it) == {film["id"], cloy["id"]} and "phim hot trên nền tảng, dọn sau cùng" in it[cloy["id"]]["reason"]


def test_rejected_not_proposed_again(lib):
    film, cloy, fake = lib
    fake.sizes = {cloy["id"]: 7 * TB}
    libclean.run()
    r = rows(cloy["id"])[cloy["id"]]
    assert "Đã từ chối" in libclean.decide(r["batch"], False, "test")
    libclean.run()
    assert sql("SELECT COUNT(*) FROM cleanups WHERE title_id=? AND scope='lib'", (cloy["id"],))[0][0] == 1


def test_below_threshold_or_disk_unreadable_does_nothing(lib):
    film, cloy, fake = lib
    fake.sizes = {film["id"]: 7 * TB, cloy["id"]: 7 * TB}
    fake.disks = {"xpen240": (100 * TB, 40 * TB), "xpen250": (100 * TB, 79 * TB)}
    libclean.run()
    assert rows(film["id"], cloy["id"]) == {}
    fake.disks = {}
    libclean.run()
    assert rows(film["id"], cloy["id"]) == {} and "không đọc được ổ" in libclean._state["message"]


def test_admin_overview_and_settings(admin, lib):
    d = admin.get("/api/admin/cleanup").json()
    s = d["settings"]
    assert s["hi_pct"] == 80 and s["lo_pct"] == 75 and s["move_max_pct"] == 70 and s["hold_days"] == 14
    assert "batches" in d["lib"] and d["lib"]["disks"]
    assert admin.post("/api/admin/cleanup", {"settings": {"hi_pct": 70, "lo_pct": 75}}).status_code == 400


# ---------- dịch vụ trên host: chuyển phim giữa 2 ổ (thư mục tạm) ----------
def test_runner_move_delete_src_purge(tmp_path):
    a, b = tmp_path / "xpen250", tmp_path / "xpen240"
    rel = "TV_Shows/Korea/Part-04/Show (2019) {tmdb-89604}"
    (a / rel / "S01").mkdir(parents=True)
    (a / rel / "S01" / "e1.mkv").write_bytes(b"x" * 5000)
    (a / rel / "e1.vi.vtt").write_text("WEBVTT")
    (b / "TV_Shows" / "x").mkdir(parents=True)
    data = tmp_path / "data"
    (data / "fetch").mkdir(parents=True)

    class A:
        pass
    ar = A()
    ar.data, ar.roots, ar.min_free_gb, ar.bwlimit = str(data), {"xpen250": str(a), "xpen240": str(b)}, 0, ""

    class R:
        proc = None

        class fetcher:
            phase = "idle"
    cl = import_runner.Cleaner(R(), ar)
    cl._busy = lambda: False

    def tick(o):
        (data / "fetch" / "cleanup.json").write_text(json.dumps({"ops": o}))
        cl.last = 0
        cl.tick()

    mv = {"id": 9, "op": "move", "src_root": "xpen250", "dst_root": "xpen240", "rel_dir": rel, "tmdb_id": 89604, "size": 5006}
    tick([mv])
    assert cl.mover, cl.items
    cl.mover[1].wait(30)
    tick([mv])
    assert cl.items["9"]["status"] == "copied", cl.items
    assert (b / rel / "S01" / "e1.mkv").read_bytes() == b"x" * 5000 and (a / rel).exists()   # bản cũ chưa xoá
    tick([{**mv, "op": "delete_src"}])
    assert cl.items["9"]["status"] == "src_deleted" and not (a / rel).exists() and (b / rel / "e1.vi.vtt").exists()
    tick([{"id": 9, "op": "purge", "root_key": "xpen240", "rel_dir": rel, "tmdb_id": 89604}])
    assert cl.items["9"]["status"] == "purged" and not (b / rel).exists() and (b / "TV_Shows" / "x").exists()
    # sai mã tmdb -> từ chối
    (a / rel).mkdir(parents=True)
    tick([{**mv, "id": 10, "tmdb_id": 1}])
    assert cl.items["10"]["status"] == "error"
