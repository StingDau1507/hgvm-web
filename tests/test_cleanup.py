"""Dọn phim đã xem: chấm độ hiếm (ưu tiên tiếng Việt), lịch dọn, thùng rác do dịch vụ host làm (thư mục tạm, không đụng NAS)."""
import json
import os
import sqlite3
import sys
import time

import pytest

from conftest import DATA, ROOT
from test_api import title_by_name

sys.path.insert(0, os.path.join(ROOT, "tools"))
import import_runner  # noqa: E402

DUNE = 693134
FETCH = os.path.join(DATA, "import", "fetch")


def sql(q, p=()):
    c = sqlite3.connect(os.path.join(DATA, "hgvm.db"), timeout=10)
    c.row_factory = sqlite3.Row
    try:
        r = c.execute(q, p).fetchall()
        c.commit()
        return r
    finally:
        c.close()


def cand(source, vi):
    return {"source": source, "rel": f"MOVIES/Dune Part Two (2024) {source}", "exact": True, "score": 50,
            "vi": {"ok": vi}}


@pytest.fixture(scope="module")
def setup(admin):
    t = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    uid = sql("SELECT id FROM users WHERE username='vuminh'")[0][0]
    old = int(time.time()) - 30 * 86400
    sql("UPDATE files SET added_at=? WHERE title_id=?", (old + 600, t["id"]))
    sql("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,title,source,rel,category,dest_name,files,status,created_at,updated_at,finished_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (f"movie:{DUNE}", "movie", DUNE, "Dune", "TV1K1", "Movies/x", "Hot", "Dune {tmdb-693134}", "[]", "done", old, old, old))
    sql("""INSERT INTO requests(user_id,kind,tmdb_id,title,status,title_id,candidates,resolved_at,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (uid, "movie", DUNE, "Dune", "available", t["id"], json.dumps([cand("TV1K1", True), cand("LTTA_2024", True), cand("LTTA_New", False)]),
         old, old, old))
    now = int(time.time())
    sql("INSERT OR REPLACE INTO settings(key,value) VALUES('cloud_sources', ?)", (json.dumps({"updated": now}),))
    for s in ("TV1K1", "LTTA_2024", "LTTA_New"):
        sql("INSERT OR IGNORE INTO cloud_items(source,rel,kind,tmdb_id,label,seen_at) VALUES(?,?,?,?,?,?)",
            (s, f"MOVIES/Dune Part Two (2024) {s}", "movie", DUNE, "Dune", now))
    # mọi lượt xem/tiến độ của Dune từ các test trước: coi như đã xem xong 20 ngày trước
    sql("UPDATE plays SET started_at=?, last_seen=? WHERE title_id=?", (now - 20 * 86400, now - 20 * 86400, t["id"]))
    sql("DELETE FROM progress WHERE title_id=?", (t["id"],))
    sql("INSERT INTO progress(user_id,title_id,episode_id,position,duration,finished,updated_at) VALUES(?,?,?,?,?,?,?)",
        (uid, t["id"], "", 7000, 7200, 1, now - 20 * 86400))
    os.makedirs(FETCH, exist_ok=True)
    yield t, uid
    sql("UPDATE titles SET keep=0 WHERE id=?", (t["id"],))


def item(d, tid):
    return next(i for i in d["items"] if i.get("title_id") == tid)


def runner_heartbeat(items=None):
    with open(os.path.join(FETCH, "cleanup-state.json"), "w") as f:
        json.dump({"heartbeat": int(time.time()), "items": items or {}}, f)


def test_rarity_vietnamese_first(admin, setup):
    t, _ = setup
    d = admin.post("/api/admin/cleanup", {"settings": {"enabled": True, "keep_days": 14, "notice_days": 3}}).json()
    i = item(d, t["id"])
    assert i["state"] == "scheduled" and i["rarity"]["count"] == 2 and i["rarity"]["vi"], i  # 2 nguồn có tiếng Việt
    assert i["rarity"]["main"] == ["TV1K1"]
    # chỉ 1 nguồn có tiếng Việt nhưng là cloud chính TV1K1 -> vẫn dọn được
    sql("UPDATE requests SET candidates=? WHERE tmdb_id=?", (json.dumps([cand("TV1K1", True), cand("LTTA_New", False), cand("LTTA_2024", False)]), DUNE))
    i = item(admin.get("/api/admin/cleanup").json(), t["id"])
    assert i["state"] == "scheduled" and i["rarity"]["count"] == 1, i
    # nhiều nguồn tiếng Việt nhưng chỉ ở cloud thuê LTTA -> giữ vĩnh viễn
    sql("UPDATE requests SET candidates=? WHERE tmdb_id=?", (json.dumps([cand("TV1K1", False), cand("LTTA_New", True), cand("LTTA_2024", True)]), DUNE))
    i = item(admin.get("/api/admin/cleanup").json(), t["id"])
    assert i["state"] == "rare" and i["rarity"]["count"] == 2 and "cloud thuê" in i["why"], i
    # TV1K1 chỉ có bản không tiếng Việt, bản đang có tiếng Việt -> không tính, giữ
    sql("UPDATE requests SET candidates=? WHERE tmdb_id=?", (json.dumps([cand("TV1K1", False)]), DUNE))
    assert item(admin.get("/api/admin/cleanup").json(), t["id"])["state"] == "scheduled"  # bản đang có cũng không tiếng Việt
    vi0 = sql("SELECT vi_ok FROM titles WHERE id=?", (t["id"],))[0][0]
    sql("UPDATE titles SET vi_ok=1 WHERE id=?", (t["id"],))
    try:
        assert item(admin.get("/api/admin/cleanup").json(), t["id"])["state"] == "rare"
    finally:
        sql("UPDATE titles SET vi_ok=? WHERE id=?", (vi0, t["id"]))
    sql("UPDATE requests SET candidates=? WHERE tmdb_id=?", (json.dumps([cand("TV1K1", True), cand("LTTA_2024", True), cand("LTTA_New", False)]), DUNE))


def test_waiting_and_keep(admin, setup):
    t, uid = setup
    sql("UPDATE progress SET finished=0 WHERE title_id=?", (t["id"],))
    i = item(admin.get("/api/admin/cleanup").json(), t["id"])
    assert i["state"] == "waiting" and i["finished"] == 0, i
    sql("UPDATE progress SET finished=1 WHERE title_id=?", (t["id"],))
    d = admin.post("/api/admin/cleanup", {"keep": t["id"], "value": True}).json()
    assert item(d, t["id"])["state"] == "protected"
    d = admin.post("/api/admin/cleanup", {"keep": t["id"], "value": False}).json()
    assert item(d, t["id"])["state"] == "scheduled"
    # thư viện đã có phim trước khi tải -> không bao giờ dọn
    sql("UPDATE files SET added_at=? WHERE title_id=?", (int(time.time()) - 60 * 86400, t["id"]))
    assert item(admin.get("/api/admin/cleanup").json(), t["id"])["state"] == "protected"
    sql("UPDATE files SET added_at=? WHERE title_id=?", (int(time.time()) - 30 * 86400 + 600, t["id"]))


def test_notice_queue_trash_restore(admin, setup):
    t, _ = setup
    runner_heartbeat()
    admin.post("/api/admin/cleanup", {"settings": {"notice_days": 0}})
    admin.post("/api/admin/cleanup", {"run": True})  # báo trước (notice)
    c = sql("SELECT * FROM cleanups WHERE tmdb_id=? ORDER BY id DESC LIMIT 1", (DUNE,))[0]
    assert c["state"] == "notice"
    admin.post("/api/admin/cleanup", {"run": True})  # tới hạn -> kiểm tra lại nguồn -> chờ duyệt
    c = sql("SELECT * FROM cleanups WHERE id=?", (c["id"],))[0]
    assert c["state"] == "proposed" and c["batch"], dict(c)
    assert not [o for o in json.load(open(os.path.join(FETCH, "cleanup.json")))["ops"] if o["op"] == "trash"]  # chưa duyệt -> chưa làm
    d = admin.post("/api/admin/cleanup", {"decide": c["batch"], "ok": True}).json()
    c = sql("SELECT * FROM cleanups WHERE id=?", (c["id"],))[0]
    assert c["state"] == "queued" and c["approved_by"].startswith("web:"), dict(c)
    q = json.load(open(os.path.join(FETCH, "cleanup.json")))
    op = q["ops"][0]
    assert op["op"] == "trash" and op["tmdb_id"] == DUNE and op["rel_dir"].endswith("{tmdb-693134}") and op["root_key"] == "xpen240"
    # dịch vụ báo đã chuyển vào thùng rác (thư mục thật không bị đụng trong test này)
    runner_heartbeat({str(c["id"]): {"status": "trashed", "at": int(time.time()), "trash": ".hgvm-trash/x"}})
    admin.post("/api/admin/cleanup", {"run": True})
    assert sql("SELECT status FROM titles WHERE id=?", (t["id"],))[0][0] == "missing"
    assert sql("SELECT status FROM requests WHERE tmdb_id=?", (DUNE,))[0][0] == "cleaned"
    assert any(r["status"] == "cleaned" for r in admin.get("/api/requests").json()["items"])
    d = admin.get("/api/admin/cleanup").json()
    assert d["history"][0]["state"] == "trashed" and d["freed"] > 0
    # khôi phục -> file vẫn còn (test không chuyển thật) -> phim bật lại, được đánh dấu giữ
    admin.post("/api/admin/cleanup", {"restore": c["id"]})
    assert json.load(open(os.path.join(FETCH, "cleanup.json")))["ops"][0]["op"] == "restore"
    runner_heartbeat({str(c["id"]): {"status": "restored", "at": int(time.time())}})
    admin.post("/api/admin/cleanup", {"run": True})
    assert sql("SELECT status, keep FROM titles WHERE id=?", (t["id"],))[0][:] == ("active", 1)
    assert sql("SELECT status FROM requests WHERE tmdb_id=?", (DUNE,))[0][0] == "available"
    assert admin.get(f"/api/titles/{t['id']}").status_code == 200


# ---------- dịch vụ trên host: thùng rác (thư mục tạm) ----------
class FakeRunner:
    proc = None

    class fetcher:
        phase = "idle"


def make_cleaner(tmp_path, ops, trash_days=7):
    root = tmp_path / "xpen240"
    film = root / "Movies" / "Chieu-Rap" / "Film A (2024) {tmdb-111}"
    film.mkdir(parents=True)
    (film / "a.mkv").write_bytes(b"x" * 10)
    (root / "Movies" / "Chieu-Rap" / "Khac (2020) {tmdb-222}").mkdir()
    data = tmp_path / "data"
    (data / "fetch").mkdir(parents=True)
    (data / "fetch" / "cleanup.json").write_text(json.dumps({"trash_days": trash_days, "ops": ops}))

    class A:
        pass
    a = A()
    a.data, a.roots = str(data), {"xpen240": str(root)}
    cl = import_runner.Cleaner(FakeRunner(), a)
    cl._busy = lambda: False
    return cl, root, film, data


def test_runner_trash_restore_purge(tmp_path):
    ops = [{"id": 1, "op": "trash", "root_key": "xpen240", "rel_dir": "Movies/Chieu-Rap/Film A (2024) {tmdb-111}", "tmdb_id": 111}]
    cl, root, film, data = make_cleaner(tmp_path, ops)
    cl.tick()
    assert not film.exists() and (root / ".hgvm-trash" / "1-Film A (2024) {tmdb-111}" / "a.mkv").exists()
    assert cl.items["1"]["status"] == "trashed"
    cl.tick()  # không làm lại
    (data / "fetch" / "cleanup.json").write_text(json.dumps({"ops": [dict(ops[0], op="restore")]}))
    cl.last = 0
    cl.tick()
    assert (film / "a.mkv").exists() and cl.items["1"]["status"] == "restored"
    # dọn lại rồi quá hạn thùng rác -> xoá hẳn
    (data / "fetch" / "cleanup.json").write_text(json.dumps({"trash_days": 1, "ops": ops}))
    cl.last = 0
    cl.tick()
    cl.items["1"]["at"] -= 2 * 86400
    cl.last = 0
    cl.tick()
    assert cl.items["1"]["status"] == "purged" and not (root / ".hgvm-trash" / "1-Film A (2024) {tmdb-111}").exists()
    assert (root / "Movies" / "Chieu-Rap" / "Khac (2020) {tmdb-222}").exists()


@pytest.mark.parametrize("rel,tmdb", [
    ("Movies/Chieu-Rap/Film A (2024) {tmdb-111}", 999),        # sai mã
    ("Movies/Chieu-Rap", 111),                                 # cả danh mục
    ("Movies/../Movies/Chieu-Rap/Film A (2024) {tmdb-111}", 111),
    ("Download-new/Film A (2024) {tmdb-111}", 111),            # ngoài Movies/TV_Shows
    ("Movies/.hgvm-trash/Film A (2024) {tmdb-111}", 111),
])
def test_runner_rejects_bad_paths(tmp_path, rel, tmdb):
    cl, root, film, _ = make_cleaner(tmp_path, [{"id": 5, "op": "trash", "root_key": "xpen240", "rel_dir": rel, "tmdb_id": tmdb}])
    cl.tick()
    assert film.exists() and cl.items["5"]["status"] == "error"


def test_runner_waits_when_nas_empty(tmp_path):
    ops = [{"id": 1, "op": "trash", "root_key": "xpen240", "rel_dir": "Movies/Chieu-Rap/Film A (2024) {tmdb-111}", "tmdb_id": 111}]
    cl, root, film, _ = make_cleaner(tmp_path, ops)
    cl.a.roots = {"xpen240": str(tmp_path / "khong-co")}
    cl.tick()
    assert film.exists() and cl.items.get("1", {}).get("status") != "trashed"


def test_vi_from_quality_label_for_old_candidates(admin, setup):
    """Yêu cầu cũ (trước khi có bước kiểm tra tiếng Việt từng file): dùng nhãn chất lượng vi_subs/vi_audio."""
    t, _ = setup
    sql("UPDATE titles SET keep=0 WHERE id=?", (t["id"],))
    old = [{"source": s, "rel": f"MOVIES/Dune Part Two (2024) {s}", "exact": True, "score": 50, "quality": {"vi_subs": v, "vi_audio": False}}
           for s, v in (("TV1K1", True), ("LTTA_2024", True), ("LTTA_New", False))]
    sql("UPDATE requests SET candidates=? WHERE tmdb_id=?", (json.dumps(old), DUNE))
    i = item(admin.get("/api/admin/cleanup").json(), t["id"])
    assert i["rarity"]["count"] == 2 and i["rarity"]["sources"] == ["LTTA_2024", "TV1K1"], i
