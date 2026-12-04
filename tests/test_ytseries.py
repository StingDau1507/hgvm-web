"""Facebook + phim bộ gom từ video YouTube/Facebook (01/12/2026). Chỉ dùng thư viện test / thư mục tạm, không đụng NAS."""
import json
import os
import sys
import time
import types

from conftest import DATA, MEDIA, ROOT

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import import_runner as R  # noqa: E402

VID = "jNQXAC9IVRw"
FB = "10153231379946729"


def _yt_dir():
    return os.path.join(DATA, "import", "yt")


def test_runner_queue_accepts_facebook_and_series(tmp_path):
    d = tmp_path / "data"
    (d / "yt").mkdir(parents=True)
    good = {"dir": "Media/Phim-Bo/Bo A (2024) {tmdb-ser-abc123de}", "season": 1, "episode": 3, "name": "Tập 3"}
    (d / "yt" / "queue.json").write_text(json.dumps({"jobs": [
        {"id": 1, "yt_id": FB, "kind": "video", "alt": VID},
        {"id": 2, "yt_id": "123", "kind": "video"},                                            # mã lạ
        {"id": 3, "yt_id": VID, "kind": "video", "series": dict(good, dir="Media/Video/x {tmdb-ser-abc123de}")},   # đích ngoài Phim-Bo
        {"id": 4, "yt_id": VID, "kind": "video", "series": dict(good, dir="Media/Phim-Bo/../../etc {tmdb-ser-abc123de}")},
        {"id": 5, "yt_id": VID, "kind": "video", "alt": "../x", "series": good}]}))
    a = types.SimpleNamespace(data=str(d), media_root=str(tmp_path / "Media"), python=sys.executable, ffprobe="ffprobe",
                              min_free_gb=0, node="", yt_cookies="")
    q = R.YtFetcher(None, a).load_queue()
    assert [j["id"] for j in q] == ["1", "5"]
    assert q[0]["alt"] == VID and q[0]["series"] is None
    assert q[1]["alt"] is None and q[1]["series"]["episode"] == 3
    assert R.vid_url(FB).startswith("https://www.facebook.com/") and R.vid_site(VID) == "yt"


def test_runner_tries_alt_source(tmp_path, monkeypatch):
    """Nguồn chính lỗi (bị xoá) -> tự tải nguồn thay thế; cả hai lỗi -> báo lỗi gộp."""
    a = types.SimpleNamespace(data=str(tmp_path), media_root=str(tmp_path / "Media"), python=sys.executable, ffprobe="ffprobe",
                              min_free_gb=0, node="", yt_cookies="", yt_sources="")
    y = R.YtFetcher(None, a)
    tried = []

    def fake(j, slot, js, vid, staging):
        tried.append(vid)
        if vid == VID:
            raise RuntimeError("Video unavailable. This video has been removed")
        js.update(status="done")
    monkeypatch.setattr(y, "_fetch", fake)
    y.jobs["9"] = {}
    y._run({"id": "9", "yt_id": VID, "alt": FB, "kind": "video"}, y.slots[0])
    assert tried == [VID, FB] and y.jobs["9"]["status"] == "done"
    monkeypatch.setattr(y, "_fetch", lambda *x: (_ for _ in ()).throw(RuntimeError("hỏng")))
    y.jobs["10"] = {}
    y._run({"id": "10", "yt_id": VID, "alt": FB, "kind": "video"}, y.slots[0])
    assert y.jobs["10"]["status"] == "error" and "YouTube: hỏng" in y.jobs["10"]["error"] and "Facebook: hỏng" in y.jobs["10"]["error"]


def test_runner_series_merge_sandbox(tmp_path):
    """Gom: đổi tên video + phụ đề vào thư mục bộ, phần còn lại cất .goc; tập đã có / đường dẫn lạ -> lỗi, không ghi đè."""
    root = tmp_path / "nas"
    src = root / "Media" / "Video" / f"Bo A tap 1 (2024) {{tmdb-fb-{FB}}}"
    src.mkdir(parents=True)
    (src / "[Bo A tap 1] {720p} {WEB-DL}.mp4").write_bytes(b"v" * 100)
    (src / "[Bo A tap 1] {720p} {WEB-DL}.vtt").write_text("WEBVTT")
    (src / "poster.jpg").write_bytes(b"jpg")
    (src / "info.json").write_text("{}")
    data = tmp_path / "data"
    (data / "yt").mkdir(parents=True)
    a = types.SimpleNamespace(data=str(data), media_root=str(root / "Media"), roots={"xpen240": str(root)})
    runner = types.SimpleNamespace(yt=types.SimpleNamespace(slots=[], load_queue=lambda: []))
    w = R.YtSeries(runner, a)
    sdir = "Media/Phim-Bo/Bo A (2024) {tmdb-ser-abc123de}"
    op = {"id": 1, "root_key": "xpen240", "from": f"Media/Video/{src.name}", "vid": FB,
          "series": {"dir": sdir, "season": 1, "episode": 1, "name": "Bo A tap 1", "title": "Bo A", "year": 2024}}
    bad = dict(op, id=2, **{"from": "Movies/x {tmdb-fb-" + FB + "}"})
    R.write_json(str(data / "yt" / "series.json"), {"ops": [bad, op]})
    w.tick()
    assert w.items["2"]["status"] == "error"
    it = w.items["1"]
    assert it["status"] == "moved", it
    dst = root / sdir
    names = sorted(os.listdir(dst))
    assert "[Bo A tap 1] - S01E01 - {720p} {WEB-DL}.mp4" in names and "[Bo A tap 1] - S01E01 - {720p} {WEB-DL}.vtt" in names
    assert json.load(open(dst / "info.json"))["media_type"] == "tv" and (dst / "poster.jpg").exists()
    assert not src.exists() and (dst / ".goc" / src.name / "info.json").exists()   # không xoá gì
    assert it["files"][f"{op['from']}/[Bo A tap 1] {{720p}} {{WEB-DL}}.mp4"] == f"{sdir}/[Bo A tap 1] - S01E01 - {{720p}} {{WEB-DL}}.mp4"
    # tập 1 đã có -> video khác gom vào cùng số tập bị từ chối, nguồn giữ nguyên
    src2 = root / "Media" / "Video" / f"Khac (2024) {{tmdb-yt-{VID}}}"
    src2.mkdir()
    (src2 / "[Khac] {1080p} {WEB-DL}.mp4").write_bytes(b"x")
    R.write_json(str(data / "yt" / "series.json"), {"ops": [dict(op, id=3, vid=VID, **{"from": f"Media/Video/{src2.name}"})]})
    w.last = 0
    w.tick()
    assert w.items["3"]["status"] == "error" and (src2 / "[Khac] {1080p} {WEB-DL}.mp4").exists()


def test_app_gather_series_end_to_end(admin):
    """Website: gom video đã tải -> runner (thật, trên thư viện test) -> đổi đường dẫn DB giữ mã file -> quét thành phim bộ có tập."""
    from app import db
    zoo = next(x for x in admin.get("/api/search?yt=1&q=").json()["items"] if x["yt"] == VID)
    root = os.path.join(MEDIA, "xpen240")
    name = f"Me at the zoo (2005) {{tmdb-yt-{VID}}}"
    src = os.path.join(root, "Media", "Video", name)
    assert os.path.isdir(src)
    fid = db.q1("SELECT id FROM files WHERE title_id=? AND status='active'", (zoo["id"],))["id"]
    r = admin.post("/api/admin/yt/series", {"ids": [zoo["id"]], "name": "Sở thú tập 1"})
    assert r.status_code == 200, r.text
    sid = r.json()["series_id"]
    assert r.json()["episodes"][0]["episode"] == 1          # "tập 1" trong tên bộ không ảnh hưởng; video không có số -> tập 1
    assert admin.post("/api/admin/yt/series", {"ids": [zoo["id"]], "series_id": sid}).status_code == 400   # đã đang gom
    ops = json.load(open(os.path.join(_yt_dir(), "series.json")))["ops"]
    op = next(o for o in ops if o["vid"] == VID)
    s = db.q1("SELECT * FROM yt_series WHERE id=?", (sid,))
    sdir = os.path.join(root, s["rel_dir"])
    a = types.SimpleNamespace(data=os.path.join(DATA, "import"), media_root=os.path.join(root, "Media"), roots={"xpen240": root})
    runner = types.SimpleNamespace(yt=types.SimpleNamespace(slots=[], load_queue=lambda: []))
    try:
        R.YtSeries(runner, a).tick()
        assert not os.path.exists(src) and os.path.isdir(sdir)
        assert admin.post("/api/admin/yt/sync").status_code == 200
        assert db.q1("SELECT rel_path FROM files WHERE id=?", (fid,))["rel_path"].startswith(s["rel_dir"] + "/")   # giữ mã file
        assert db.q1("SELECT status FROM titles WHERE id=?", (zoo["id"],))["status"] == "hidden"
        t = None
        for _ in range(60):   # chờ lượt quét nền của máy chủ
            t = db.q1("SELECT id FROM titles WHERE kind='tv' AND ext_id=?", ("ser-" + s["code"],))
            if t and db.q1("SELECT 1 FROM files WHERE id=? AND title_id=?", (fid, t["id"])):
                break
            time.sleep(0.5)
        assert t, "bộ quét chưa nhận thư mục phim bộ"
        assert admin.post("/api/admin/yt/sync").status_code == 200
        d = admin.get(f"/api/titles/{t['id']}").json()
        eps = [e for se in d["seasons"] for e in se["episodes"]]
        assert d["kind"] == "tv" and len(eps) == 1 and eps[0]["episode"] == 1 and eps[0]["name"].lower() == "me at the zoo"
        lst = admin.get("/api/admin/yt/series").json()["items"]
        assert next(x for x in lst if x["id"] == sid)["episodes"][0]["state"] == "moved"
        # video đã thành tập -> tìm lại trên YouTube vẫn báo "đã có" (mở bộ phim), không tải lại
        from app import youtube
        assert youtube._mark([{"yt_id": VID, "duration": 19}])[0]["available"] == t["id"]
        # Media/Video vẫn là phim lẻ, Phim-Bo không bị coi là phim lẻ
        assert not db.q1("SELECT 1 FROM titles WHERE kind='movie' AND rel_dir LIKE 'Media/Phim-Bo/%' AND status='active'")
    finally:
        # trả thư viện test về như cũ
        goc = os.path.join(sdir, ".goc", name)
        if os.path.isdir(goc):
            for f in os.listdir(sdir):
                p = os.path.join(sdir, f)
                if os.path.isfile(p) and " - S01E01 - " in f:
                    os.rename(p, os.path.join(goc, "[Me at the zoo]" + f.split(" - S01E01 -", 1)[1]))
            os.rename(goc, src)
            for f in os.listdir(sdir):
                p = os.path.join(sdir, f)
                if os.path.isfile(p):
                    os.remove(p)
            os.rmdir(os.path.join(sdir, ".goc"))
            os.rmdir(sdir)
            if not os.listdir(os.path.dirname(sdir)):
                os.rmdir(os.path.dirname(sdir))
        old = s["rel_dir"] + "/"
        for f in db.q("SELECT id, rel_path FROM files WHERE substr(rel_path,1,?)=?", (len(old), old)):
            stem = os.path.basename(f["rel_path"]).split(" - S01E01 -", 1)
            db.x("UPDATE files SET rel_path=?, title_id=?, episode_id=NULL, status='active' WHERE id=?",
                 (f"Media/Video/{name}/[Me at the zoo]{stem[1]}" if len(stem) > 1 else f["rel_path"], zoo["id"], f["id"]))
        db.x("UPDATE titles SET status='active' WHERE id=?", (zoo["id"],))
        db.x("DELETE FROM titles WHERE ext_id=?", ("ser-" + s["code"],))
        db.x("DELETE FROM yt_series_eps WHERE series_id=?", (sid,))
        db.x("DELETE FROM yt_series WHERE id=?", (sid,))
        R.write_json(os.path.join(_yt_dir(), "series.json"), {"ops": []})
        R.write_json(os.path.join(_yt_dir(), "series-state.json"), {"items": {}})


def test_admin_series_validation(admin):
    assert admin.post("/api/admin/yt/series", {"ids": []}).status_code == 400
    assert admin.post("/api/admin/yt/series", {"ids": ["khong-co"], "name": "x"}).status_code == 400
    assert admin.post("/api/admin/yt/series/999999/episode", {"url": "https://youtu.be/" + VID}).status_code == 404
    assert admin.get("/api/admin/yt/series").status_code == 200


def test_facebook_ids_and_urls():
    from app import youtube as Y
    assert Y.vid_ok(FB) and Y.vid_ok(VID) and not Y.vid_ok("12345") and not Y.vid_ok("../etc/passwd")
    assert Y.ext_id(FB) == "fb-" + FB and Y.ext_id(VID) == "yt-" + VID
    for u in ("https://www.facebook.com/watch/?v=1", "https://fb.watch/abcDEF/", "https://m.facebook.com/reel/123",
              "facebook.com/page/videos/123"):
        assert Y.RE_FB_URL.search(u), u
    assert not Y.RE_FB_URL.search("https://youtu.be/" + VID)
    from app import yt_series as S
    assert S.ep_number("Phim X - Tập 12 | abc") == 12 and S.ep_number("EP.03 hay") == 3 and S.ep_number("Không có số") is None


def test_playlist_in_video_becomes_series(admin):
    """Lưu danh sách phát vào mục Video = 1 phim bộ: tập = vị trí; video đã tải lẻ trong Media/Video -> gom vào bộ;
    video bị chặn / đã xoá -> tập trống chờ link Facebook; lưu lại lần sau không tạo trùng."""
    from app import db, yt_series as S, youtube as Y
    zoo = next(x for x in admin.get("/api/search?yt=1&q=").json()["items"] if x["yt"] == VID)
    pid = "PLtestseries0001"
    entries = [{"id": "AAAAAAAAAA1", "title": "Phim X tập 1"}, {"id": "BBBBBBBBBB2", "title": "[Deleted video]"},
               {"id": "CCCCCCCCCC3", "title": "Phim X tập 3"}, {"id": VID, "title": "Me at the zoo"}]
    items = [{"yt_id": "AAAAAAAAAA1", "title": "Phim X tập 1", "duration": 60},
             {"yt_id": "CCCCCCCCCC3", "title": "Phim X tập 3", "duration": 60, "skip": "blocked"},
             {"yt_id": VID, "title": "Me at the zoo", "duration": 19, "available": zoo["id"]}]
    sid = None
    try:
        sid, todo, gaps = S.plan_playlist("thử", pid, "Phim X", entries, items)
        assert len(gaps) == 2
        eps = {r["episode"]: dict(r) for r in db.q("SELECT * FROM yt_series_eps WHERE series_id=?", (sid,))}
        assert list(todo) == ["AAAAAAAAAA1"] and eps[1]["state"] == "download"
        assert eps[2]["state"] == "error" and "Facebook" in eps[2]["error"]          # đã xoá -> tập trống
        assert eps[3]["state"] == "error" and "chặn" in eps[3]["error"]              # bị chặn -> tập trống
        assert eps[4]["state"] == "queued" and eps[4]["src_title_id"] == zoo["id"]   # đã tải lẻ -> gom
        ops = json.load(open(os.path.join(_yt_dir(), "series.json")))["ops"]
        assert any(o["vid"] == VID and o["series"]["episode"] == 4 for o in ops)
        # lưu lại: không tạo tập trùng, cùng bộ
        sid2, todo2, gaps2 = S.plan_playlist("thử", pid, "Phim X", entries, items)
        assert sid2 == sid and todo2 == {} and gaps2 == [] and db.q1("SELECT COUNT(*) n FROM yt_series_eps WHERE series_id=?", (sid,))["n"] == 4
        # tập trống -> dòng LỖI trong Quản trị → YouTube; dán link Facebook ngay tại dòng đó -> tải vào đúng tập
        uid = db.q1("SELECT id FROM users WHERE username='vuminh'")["id"]
        S.gap_requests({"id": uid}, gaps, "kênh thử", "Phim X", None)
        e = db.q1("SELECT * FROM yt_series_eps WHERE id=?", (eps[2]["id"],))
        row = next(x for x in admin.get("/api/admin/yt").json()["items"] if x["id"] == e["request_id"])
        assert row["status"] == "error" and row["can_alt"] and "Facebook" in row["error"]
        assert admin.post(f"/api/admin/yt/requests/{row['id']}/alt", {"url": ""}).status_code == 400
        r = admin.post(f"/api/admin/yt/requests/{row['id']}/alt", {"url": FB})
        assert r.status_code == 200 and r.json()["site"] == "fb", r.text
        assert admin.post(f"/api/admin/yt/requests/{row['id']}/alt", {"url": FB}).status_code == 400   # không còn lỗi
        e = db.q1("SELECT * FROM yt_series_eps WHERE id=?", (eps[2]["id"],))
        rq = db.q1("SELECT * FROM yt_requests WHERE id=?", (e["request_id"],))
        assert e["state"] == "download" and e["alt_vid"] == FB and rq["alt_id"] == FB and rq["status"] == "approved" and rq["series_ep"] == e["id"]
        job = next(j for j in json.load(open(os.path.join(_yt_dir(), "queue.json")))["jobs"] if j["id"] == rq["id"])
        assert job["alt"] == FB and job["series"]["episode"] == 2 and job["series"]["dir"].startswith("Media/Phim-Bo/Phim X ")
    finally:
        if sid:
            db.x("DELETE FROM yt_requests WHERE series_ep IN (SELECT id FROM yt_series_eps WHERE series_id=?)", (sid,))
            db.x("DELETE FROM yt_series_eps WHERE series_id=?", (sid,))
            db.x("DELETE FROM yt_series WHERE id=?", (sid,))
        S.export()
        Y.export_queue()


def test_admin_alt_for_standalone_blocked_video(admin):
    """Video lẻ bị chặn bản quyền (tự từ chối) vẫn hiện ở Quản trị; dán link Facebook -> tải lại, xong khi bản Facebook có trên web."""
    from app import db, youtube as Y
    uid = db.q1("SELECT id FROM users WHERE username='vuminh'")["id"]
    now = db.now()
    rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,status,error,decided_by,created_at,updated_at)
                  VALUES(?, 'video', 'ZZZZZZZZZZ9', 'bị chặn', 'rejected', 'Bị chặn ở Việt Nam (bản quyền) – không tải được', 'tự động', ?, ?)""",
               (uid, now, now)).lastrowid
    try:
        row = next(x for x in admin.get("/api/admin/yt").json()["items"] if x["id"] == rid)
        assert row["can_alt"]
        assert admin.post(f"/api/admin/yt/requests/{rid}/alt", {"url": "https://youtu.be/ZZZZZZZZZZ9"}).status_code == 400   # trùng
        assert admin.post(f"/api/admin/yt/requests/{rid}/alt", {"url": FB}).status_code == 200
        job = next(j for j in json.load(open(os.path.join(_yt_dir(), "queue.json")))["jobs"] if j["id"] == rid)
        assert job["yt_id"] == "ZZZZZZZZZZ9" and job["alt"] == FB and "series" not in job
    finally:
        db.x("DELETE FROM yt_requests WHERE id=?", (rid,))
        Y.export_queue()


def test_fb_title_and_long_video_limits():
    """01/12/2026: tiêu đề Facebook gọn ("Tên (Mùa 1-3)"), mục Video nhận video tới 24 giờ, runner làm gọn giống app."""
    from app import youtube
    t = ("1.2M views · 7.6K reactions | Mùa 1 - Mùa 3 | Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự Hạ Bình Sinh… | Mễ Lạc Review")
    d = "Mùa 1 - Mùa 3 | Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự\n\nHạ Bình Sinh khi còn làm tạp dịch…"
    want = "Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự (Mùa 1-3)"
    assert youtube.fb_title(t, d, "Mễ Lạc Review") == want
    assert R.fb_title(t, d, "Mễ Lạc Review") == want
    assert youtube.fb_title("25K views · 300 reactions | Cười lăn lộn #funny", "", "") == "Cười lăn lộn"
    assert youtube.fb_title("Video by Trang X", "", "Trang X") == "Video của Trang X"
    h = 3600
    assert not youtube.too_long(13.5 * h, "video") and youtube.too_long(13.5 * h, "music")
    assert youtube.too_long(25 * h, "video") and not youtube.too_long(3 * h, "karaoke")


def test_fb_title_age_tag_season():
    from app import youtube
    t = "720K views · 3K reactions | [16+] Mùa 7 - Mùa 9 | Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự (Nội dung…) Hạ Bình Sinh… | Mễ Lạc Review"
    d = "[16+] Mùa 7 - Mùa 9 | Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự\n(Nội dung giải trí hư cấu…)"
    want = "Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự (Mùa 7-9)"
    assert youtube.fb_title(t, d, "Mễ Lạc Review") == want == R.fb_title(t, d, "Mễ Lạc Review")
    assert youtube.fb_title("[FULL] Phần 2 | Phim A", "", "") == "Phim A (Phần 2)"


def test_series_reorder_and_rename(admin):
    """01/12/2026: sắp lại thứ tự tập (Mùa 4-6 bị gom thành tập 1) + đổi tên bộ giữ dấu ":" – runner đổi chéo tên file, không ghi đè."""
    from app import db, yt_series
    root = os.path.join(MEDIA, "xpen240")
    rel = "Media/Phim-Bo/Thu Sap Lai (2026) {tmdb-ser-abcd1234}"
    d = os.path.join(root, rel)
    os.makedirs(d)
    files = {"[A Mùa 4-6] - S01E01 - {720p} {WEB-DL}.mp4": b"46", "[A Mùa 4-6] - S01E01 - {720p} {WEB-DL}.vi.vtt": b"v46",
             "[A Mùa 1-3] - S01E02 - {720p} {WEB-DL}.mp4": b"13", "[A Mùa 7-9] - S01E03 - {720p} {WEB-DL}.mp4": b"79"}
    for f, b in files.items():
        open(os.path.join(d, f), "wb").write(b)
    R.write_json(os.path.join(d, "info.json"), {"title_vi": "Thu Sap Lai", "title_en": "Thu Sap Lai", "media_type": "tv", "source": "online"})
    now = db.now()
    sid = db.x("INSERT INTO yt_series(code,name,year,root_key,rel_dir,who,created_at) VALUES('abcd1234','Thu Sap Lai',2026,'xpen240',?,'t',?)",
               (rel, now)).lastrowid
    e = [db.x("""INSERT INTO yt_series_eps(series_id,season,episode,name,src_vid,state,created_at,updated_at)
                 VALUES(?,1,?,?,?,'moved',?,?)""", (sid, n, nm, v, now, now)).lastrowid
         for n, nm, v in ((1, "A (Mùa 4-6)", "1000000000004"), (2, "A (Mùa 1-3)", "1000000000001"), (3, "A (Mùa 7-9)", "1000000000007"))]
    fid = "f_testrenum1"
    anyt = db.q1("SELECT id FROM titles LIMIT 1")["id"]
    db.x("INSERT INTO files(id,title_id,root_key,rel_path,size,mtime,added_at,status) VALUES(?,?,?,?,?,?,?,'active')",
         (fid, anyt, "xpen240", rel + "/[A Mùa 1-3] - S01E02 - {720p} {WEB-DL}.mp4", 2, now, now))
    db.x("INSERT INTO files(id,title_id,root_key,rel_path,size,mtime,added_at,status) VALUES(?,?,?,?,?,?,?,'active')",
         (fid + "b", anyt, "xpen240", rel + "/[A Mùa 4-6] - S01E01 - {720p} {WEB-DL}.mp4", 2, now, now))   # đổi chéo với file trên
    a = types.SimpleNamespace(data=os.path.join(DATA, "import"), media_root=os.path.join(root, "Media"), roots={"xpen240": root})
    runner = types.SimpleNamespace(yt=types.SimpleNamespace(slots=[], load_queue=lambda: []))
    try:
        u = f"/api/admin/yt/series/{sid}/order"
        assert admin.post(u, {"ids": [e[0], e[0], e[1]]}).status_code == 400
        r = admin.post(u, {"ids": [e[1], e[0], e[2]], "name": "A: Bộ Thử!"})
        assert r.status_code == 200 and r.json()["moves"] == 2, r.text
        assert admin.post(u, {"name": "khác"}).status_code == 400   # đang chờ runner
        R.YtSeries(runner, a).tick()
        got = sorted(os.listdir(d))
        assert "[A Mùa 1-3] - S01E01 - {720p} {WEB-DL}.mp4" in got and "[A Mùa 4-6] - S01E02 - {720p} {WEB-DL}.vi.vtt" in got
        assert "[A Mùa 7-9] - S01E03 - {720p} {WEB-DL}.mp4" in got and not [f for f in got if f.startswith(".renum")]
        assert open(os.path.join(d, "[A Mùa 1-3] - S01E01 - {720p} {WEB-DL}.mp4"), "rb").read() == b"13"
        assert R.read_json(os.path.join(d, "info.json"))["title_vi"] == "A: Bộ Thử!"
        yt_series.sync()
        assert db.q1("SELECT rel_path FROM files WHERE id=?", (fid,))["rel_path"].endswith("[A Mùa 1-3] - S01E01 - {720p} {WEB-DL}.mp4")
        assert db.q1("SELECT rel_path FROM files WHERE id=?", (fid + "b",))["rel_path"].endswith("[A Mùa 4-6] - S01E02 - {720p} {WEB-DL}.mp4")
        eps = {r["name"]: r["episode"] for r in db.q("SELECT name, episode FROM yt_series_eps WHERE series_id=?", (sid,))}
        assert eps == {"A (Mùa 1-3)": 1, "A (Mùa 4-6)": 2, "A (Mùa 7-9)": 3}
        assert db.q1("SELECT name FROM yt_series WHERE id=?", (sid,))["name"] == "A: Bộ Thử!"
        assert db.q1("SELECT state FROM yt_series_ops WHERE series_id=?", (sid,))["state"] == "done"
        # gom: "Mùa N" quyết định thứ tự
        assert yt_series.part_number("Tụ Bảo (Mùa 4-6)") == 4 and yt_series.part_number("x") is None
        assert yt_series.display_name("Tụ Bảo: Tạp {x}") == "Tụ Bảo: Tạp x"
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
        db.x("DELETE FROM files WHERE id IN (?,?)", (fid, fid + "b"))
        db.x("DELETE FROM yt_series_ops WHERE series_id=?", (sid,))
        db.x("DELETE FROM yt_series_eps WHERE series_id=?", (sid,))
        db.x("DELETE FROM yt_series WHERE id=?", (sid,))
        db.x("DELETE FROM titles WHERE ext_id='ser-abcd1234'")
        R.write_json(os.path.join(_yt_dir(), "series.json"), {"ops": []})
        R.write_json(os.path.join(_yt_dir(), "series-state.json"), {"items": {}})


def test_ep_name_and_genre():
    from app import yt_series
    from app.library import genres
    s = "Tụ Bảo Tiên Bồn: Tạp Linh Căn Mới Là BOSS Thật Sự"
    assert yt_series.ep_name(s + " (Mùa 1-3)", s) == "Mùa 1-3"
    assert yt_series.ep_name("Tụ Bảo Tiên Bồn Tạp Linh Căn Mới Là BOSS Thật Sự Mùa 13", s) == "Mùa 13"
    assert yt_series.ep_name("Phim A - Tập 5: Gặp lại", "Phim A") == "Tập 5: Gặp lại"
    assert yt_series.ep_name("Phim Ab tập 2", "Phim A") == "Phim Ab tập 2"   # không cắt giữa chữ
    assert yt_series.ep_name(s, s) == s and yt_series.ep_name("Khác", s) == "Khác"
    assert genres.normalize(["Phim bộ"]) == [] and genres.normalize(["Phim Hành Động"]) == ["Hành Động"]


def test_series_manual_rename_relink(admin, monkeypatch):
    """01/12/2026: người dùng tự đổi tên file trên NAS (S01E02 -> S01E40, S01E03 -> S01E02) -> DB ghép theo dung lượng,
    giữ mã file/mã tập (lịch sử xem), đổi số tập ở bộ và ở tập."""
    from app import db, yt_series
    from app.config import settings
    root = os.path.join(MEDIA, "xpen240")
    monkeypatch.setattr(settings, "roots", {"xpen240": root})
    rel = "Media/Phim-Bo/Thu Doi Ten (2026) {tmdb-ser-abcd5678}"
    d = os.path.join(root, rel)
    os.makedirs(d)
    now = db.now()
    tid = "t_testrelink"
    db.x("INSERT INTO titles(id,kind,title_vi,title_en,year,ext_id,status,added_at,updated_at) VALUES(?,'tv','B','B',2026,'ser-abcd5678','active',?,?)",
         (tid, now, now))
    sid = db.x("INSERT INTO yt_series(code,name,year,root_key,rel_dir,title_id,who,created_at) VALUES('abcd5678','B',2026,'xpen240',?,?,'t',?)",
               (rel, tid, now)).lastrowid
    old = {1: ("[B Mùa 1] - S01E01 - {720p} {WEB-DL}.mp4", b"1"), 2: ("[B Mùa 40] - S01E02 - {720p} {WEB-DL}.mp4", b"40" * 5),
           3: ("[B Phần 2] - S01E03 - {720p} {WEB-DL}.mp4", b"2" * 3)}
    for n, (f, b) in old.items():
        db.x("INSERT INTO episodes(id,title_id,season,episode,name,added_at) VALUES(?,?,1,?,?,?)", (f"e_rl{n}", tid, n, f"tên {n}", now))
        db.x("INSERT INTO files(id,title_id,episode_id,root_key,rel_path,size,mtime,added_at,status) VALUES(?,?,?,?,?,?,?,?,'active')",
             (f"f_rl{n}", tid, f"e_rl{n}", "xpen240", rel + "/" + f, len(b), now, now))
        db.x("""INSERT INTO yt_series_eps(series_id,season,episode,name,src_vid,state,created_at,updated_at)
                VALUES(?,1,?,?,?,'moved',?,?)""", (sid, n, f"tên {n}", f"10000000000{n}", now, now))
    new = {"[B Mùa 1] - S01E01 - {720p} {WEB-DL}.mp4": b"1", "[B Mùa 40] - S01E40 - {720p} {WEB-DL}.mp4": b"40" * 5,
           "[B Phần 2] - S01E02 - {720p} {WEB-DL}.mp4": b"2" * 3}
    try:
        for f, b in new.items():
            open(os.path.join(d, f), "wb").write(b)
        assert yt_series.relink(db.q1("SELECT * FROM yt_series WHERE id=?", (sid,))) is True
        f = {r["id"]: (r["rel_path"].rsplit("/", 1)[1], r["episode_id"]) for r in db.q("SELECT * FROM files WHERE title_id=?", (tid,))}
        assert f["f_rl2"] == ("[B Mùa 40] - S01E40 - {720p} {WEB-DL}.mp4", "e_rl2") and f["f_rl3"][0].startswith("[B Phần 2] - S01E02")
        assert {r["id"]: r["episode"] for r in db.q("SELECT * FROM episodes WHERE title_id=?", (tid,))} == {"e_rl1": 1, "e_rl2": 40, "e_rl3": 2}
        assert {r["name"]: r["episode"] for r in db.q("SELECT * FROM yt_series_eps WHERE series_id=?", (sid,))} == {"tên 1": 1, "tên 2": 40, "tên 3": 2}
        assert yt_series.relink(db.q1("SELECT * FROM yt_series WHERE id=?", (sid,))) is False   # lần sau: không còn gì
        for x in os.listdir(d):   # thư mục trống (NAS lỗi) -> không đụng DB
            os.remove(os.path.join(d, x))
        assert yt_series.relink(db.q1("SELECT * FROM yt_series WHERE id=?", (sid,))) is False
        # tên tập: bỏ tên bộ + phần phụ đề dài, giữ "Mùa/Phần N"
        s = "Tro Tàn Cửu Châu"
        assert yt_series.ep_name("Tro Tàn Cửu Châu Ta Xuyên Không Về Cổ Đại Dùng Kiến Thức Hiện Đại Xoay Chuyển Càn Khôn (Mùa 39)", s) == "Mùa 39"
        assert yt_series.ep_name("Tro Tàn Cửu Châu: Ta Xuyên Không Về Cổ Đại Dùng Kiến Thức Hiện Đại Xoay Chuyển Càn Khôn (Phần 2 (91 Tập))", s) == "Phần 2 (91 Tập)"
        assert yt_series.ep_name("Tro Tàn Cửu Châu (Mùa 1 (Up Lại))", s) == "Mùa 1 (Up Lại"   # ngắn: giữ như cũ
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
        db.x("DELETE FROM files WHERE title_id=?", (tid,))
        db.x("DELETE FROM episodes WHERE title_id=?", (tid,))
        db.x("DELETE FROM yt_series_eps WHERE series_id=?", (sid,))
        db.x("DELETE FROM yt_series WHERE id=?", (sid,))
        db.x("DELETE FROM titles WHERE id=?", (tid,))


def test_series_ids_reused_after_delete(tmp_path):
    """01/12/2026: xoá bộ rồi gom lại -> mã việc (yt_series_eps.id / r<op>) dùng lại; kết quả cũ của runner không được tính."""
    a = types.SimpleNamespace(data=str(tmp_path), media_root=None, roots={})
    os.makedirs(tmp_path / "yt")
    R.write_json(str(tmp_path / "yt" / "series-state.json"), {"items": {"10": {"status": "moved", "at": R.now() - 50},
                                                                      "11": {"status": "moved", "at": R.now()},
                                                                      "r2": {"status": "done", "at": R.now() - 50}}})
    R.write_json(str(tmp_path / "yt" / "series.json"), {"ops": [{"id": 10, "created": R.now() - 10}, {"id": 11, "created": R.now() - 10}],
                                                        "renum": [{"id": "r2", "created": R.now() - 10}]})
    ys = R.YtSeries(types.SimpleNamespace(), a)
    done = []
    ys._merge = lambda sid, op: done.append(sid)
    ys._renum = lambda rid, op: done.append(rid)
    ys.tick()
    assert done == ["10", "r2"]   # 11: đã gom sau khi việc được tạo -> bỏ qua


def test_runner_bot_wall_tries_other_route_then_requeues(tmp_path, monkeypatch):
    """02/12/2026: đường FPT bị YouTube chặn bot -> thử đường khác; mọi đường bị chặn -> trả việc về hàng đợi, luồng nghỉ."""
    a = types.SimpleNamespace(data=str(tmp_path), media_root=str(tmp_path / "Media"), python=sys.executable, ffprobe="ffprobe",
                              min_free_gb=0, node="", yt_cookies="", yt_sources="10.0.0.1,10.0.0.2,10.0.0.3")
    y = R.YtFetcher(None, a)
    bot = b"ERROR: [youtube] x: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies for the authentication."
    blocked = {"10.0.0.1"}
    used = []

    def fake_ytdlp(slot, args, log=None, timeout=0, src=None):
        src = src or slot.src
        used.append(src)
        if src in blocked:
            return 1, b"", bot
        raise RuntimeError("đã tới bước lấy thông tin qua đường khác")   # dừng sớm: không tải thật
    monkeypatch.setattr(y, "_ytdlp", fake_ytdlp)
    y.jobs["1"] = {}
    y._run({"id": "1", "yt_id": VID, "kind": "music"}, y.slots[0])
    assert used == ["10.0.0.1", "10.0.0.2"] and y.slots[0].pause_until > time.time() and y.slots[1].pause_until == 0
    # mọi đường bị chặn -> không báo lỗi, trả về hàng đợi
    blocked.update({"10.0.0.2", "10.0.0.3"})
    for s in y.slots:
        s.pause_until = 0
    used.clear()
    y.jobs["2"] = {"status": "downloading"}
    y._run({"id": "2", "yt_id": VID, "kind": "music"}, y.slots[0])
    assert used == ["10.0.0.1", "10.0.0.2", "10.0.0.3"] and y.jobs["2"]["status"] == "queued"
    assert all(s.pause_until > time.time() for s in y.slots)
    # lỗi khác (bị chặn bản quyền) vẫn là lỗi, không đổi đường
    for s in y.slots:
        s.pause_until = 0
    monkeypatch.setattr(y, "_ytdlp", lambda *x, **k: (1, b"", b"ERROR: Video unavailable. legal complaint"))
    y.jobs["3"] = {}
    y._run({"id": "3", "yt_id": VID, "kind": "music"}, y.slots[0])
    assert y.jobs["3"]["status"] == "error" and all(s.pause_until == 0 for s in y.slots)


def test_runner_route_gone_is_paused_not_error(tmp_path, monkeypatch):
    """04/12/2026: IP nguồn bị gỡ khỏi máy (Errno 99) -> không đánh lỗi hàng loạt; đường nghỉ, việc về hàng đợi.
    Khởi động: địa chỉ không có trên máy thì bỏ luồng đó."""
    a = types.SimpleNamespace(data=str(tmp_path), media_root=str(tmp_path / "Media"), python=sys.executable, ffprobe="ffprobe",
                              min_free_gb=0, node="", yt_cookies="", yt_sources="127.0.0.1,10.255.255.254")
    y = R.YtFetcher(None, a)
    assert [s.src for s in y.slots] == ["127.0.0.1"]
    err = b"ERROR: [youtube] x: Unable to download API page: [Errno 99] Cannot assign requested address"
    monkeypatch.setattr(y, "_ytdlp", lambda *x, **k: (1, b"", err))
    y.jobs["1"] = {"status": "downloading"}
    y._run({"id": "1", "yt_id": VID, "kind": "music"}, y.slots[0])
    assert y.jobs["1"]["status"] == "queued" and y.slots[0].pause_until > time.time()
