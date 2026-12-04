"""Phần YouTube: yêu cầu -> duyệt -> hàng đợi runner -> runner báo xong -> quét -> "Đã có" ở danh mục YouTube."""
import json
import os
import shutil
import subprocess
import sys
import time

from conftest import DATA, MEDIA, ROOT

VID = "jNQXAC9IVRw"


def _yt_dir():
    return os.path.join(DATA, "import", "yt")


def test_yt_request_validation(admin):
    r = admin.post("/api/yt/requests", {"yt_id": "bad id", "kind": "video", "title": "x"})
    assert r.status_code == 400
    r = admin.post("/api/yt/requests", {"yt_id": VID, "kind": "abc", "title": "x"})
    assert r.status_code == 400
    r = admin.post("/api/yt/requests", {"yt_id": VID, "kind": "music", "title": "Dài", "duration": 5 * 3600})
    assert r.status_code == 400 and "4 giờ" in r.json()["error"]
    r = admin.post("/api/yt/requests", {"yt_id": VID, "kind": "video", "title": "Dài", "duration": 25 * 3600})
    assert r.status_code == 400 and "24 giờ" in r.json()["error"]
    assert admin.get("/api/yt/search?q=").json()["items"] == []


def test_yt_categories_exist(admin):
    from app import db  # noqa – chỉ để chắc module import được
    cats = admin.get("/api/admin/categories").json()
    slugs = {c["slug"] for c in (cats.get("categories") or cats.get("items") or [])}
    assert {"youtube-video", "am-nhac"} <= slugs


def test_yt_flow_request_approve_runner_ready(admin):
    r = admin.post("/api/yt/requests", {"yt_id": VID, "kind": "video", "title": "Me at the zoo", "channel": "jawed", "duration": 20 * 60})
    assert r.status_code == 200, r.text
    assert r.json()["auto"] is False   # > 15 phút -> chờ duyệt
    # trùng -> từ chối
    assert admin.post("/api/yt/requests", {"yt_id": VID, "kind": "video", "title": "Me at the zoo"}).status_code == 400
    mine = admin.get("/api/yt/requests").json()["items"]
    req = next(x for x in mine if x["yt_id"] == VID)
    assert req["status"] == "pending" and req["thumb"].startswith("https://i.ytimg.com/")

    lst = admin.get("/api/admin/yt").json()
    assert any(x["id"] == req["id"] for x in lst["items"]) and lst["counts"].get("pending", 0) >= 1
    assert admin.post(f"/api/admin/yt/{req['id']}", {"action": "approve"}).json()["changed"] == 1
    q = json.load(open(os.path.join(_yt_dir(), "queue.json")))
    job = next(j for j in q["jobs"] if j["id"] == req["id"])
    assert job["yt_id"] == VID and job["kind"] == "video" and job["gen"] > 0

    # runner (giả): đặt thư mục đã tải vào Media/Video + báo xong
    dest = os.path.join(MEDIA, "xpen240", "Media", "Video", f"Me at the zoo (2005) {{tmdb-yt-{VID}}}")
    shutil.rmtree(os.path.join(MEDIA, "xpen240", "Media"), ignore_errors=True)
    os.makedirs(dest)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25", "-f", "lavfi", "-i", "sine=f=440",
                    "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    os.path.join(dest, "[Me at the zoo] {360p} {WEB-DL}.mp4")], check=True)
    json.dump({"tmdb_id": "yt-" + VID, "title_vi": "Me at the zoo", "title_en": "Me at the zoo", "year": 2005,
               "overview": "Video đầu tiên trên YouTube.", "genres": ["YouTube"], "channel": "jawed"},
              open(os.path.join(dest, "info.json"), "w"), ensure_ascii=False)
    host_path = dest  # runner ghi đường dẫn host; ở test gốc host = gốc thư viện
    st = {"heartbeat": int(time.time()), "jobs": {str(req["id"]): {"gen": job["gen"], "status": "done", "progress": 100, "path": host_path}}}
    json.dump(st, open(os.path.join(_yt_dir(), "state.json"), "w"))
    status = None
    for _ in range(100):
        assert admin.post("/api/admin/yt/sync").status_code == 200
        it = next(x for x in admin.get("/api/yt/requests").json()["items"] if x["id"] == req["id"])
        status = it["status"]
        if status == "ready":
            break
        time.sleep(0.3)
    assert status == "ready", it
    t = admin.get(f"/api/titles/{it['title_id']}").json()
    title = t.get("title") or t
    assert title["name_en"] == "Me at the zoo"
    from app import db as _db  # noqa
    # video nằm trong danh mục YouTube – Video (danh mục này không hiện trong danh sách danh mục Phim lẻ)
    assert _db.q1("SELECT c.slug FROM titles t JOIN categories c ON c.id=t.category_id WHERE t.id=?", (it["title_id"],))["slug"] == "youtube-video"
    # đã có -> không nhận yêu cầu lại, tìm kiếm báo "Đã có"
    assert admin.post("/api/yt/requests", {"yt_id": VID, "kind": "music", "title": "x"}).status_code == 400


def test_yt_reject_and_cancel(admin):
    vid = "dQw4w9WgXcQ"
    assert admin.post("/api/yt/requests", {"yt_id": vid, "kind": "music", "title": "Never Gonna Give You Up"}).status_code == 200
    req = next(x for x in admin.get("/api/yt/requests").json()["items"] if x["yt_id"] == vid)
    assert req["status"] == "pending"   # không rõ thời lượng -> chờ duyệt
    assert admin.delete(f"/api/yt/requests/{req['id']}").status_code == 200   # huỷ khi còn chờ duyệt
    assert admin.post("/api/yt/requests", {"yt_id": vid, "kind": "music", "title": "Never Gonna Give You Up"}).status_code == 200
    req = next(x for x in admin.get("/api/yt/requests").json()["items"] if x["yt_id"] == vid)
    assert admin.post(f"/api/admin/yt/{req['id']}", {"action": "reject"}).json()["changed"] == 1
    q = json.load(open(os.path.join(_yt_dir(), "queue.json")))
    assert all(j["id"] != req["id"] for j in q["jobs"])
    assert admin.delete(f"/api/yt/requests/{req['id']}").status_code == 400  # đã từ chối -> không huỷ được


def test_runner_yt_validates_queue(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import types
    import import_runner as R
    d = tmp_path / "data"
    (d / "yt").mkdir(parents=True)
    (d / "yt" / "queue.json").write_text(json.dumps({"jobs": [
        {"id": 1, "yt_id": "../../etc/xx", "kind": "video"}, {"id": 2, "yt_id": VID, "kind": "bad"},
        {"id": "x", "yt_id": VID, "kind": "video"}, {"id": 3, "yt_id": VID, "kind": "music", "gen": 7}]}))
    a = types.SimpleNamespace(data=str(d), media_root=str(tmp_path / "Media"), python=sys.executable, ffprobe="ffprobe",
                              min_free_gb=0, node="", yt_cookies="")
    y = R.YtFetcher(None, a)
    assert y.load_queue() == [{"id": "3", "yt_id": VID, "kind": "music", "gen": 7, "alt": None, "series": None}]
    assert R.yt_clean('a/b\\c: "d" (2020) {x} [y]') == "a b c d 2020 x y"
    assert R.yt_clean("...") == "YouTube"


def test_ai_music_detection_and_ranking():
    from app.youtube import ai_reason, rank
    for t in ["LỐI VỀ ĐẤT MẸ/ NGHE LÀ GHIỀN/ TRÌNH BÀY CA SĨ SUNO AI", "Em Là Vợ Anh | Nhạc AI Suno Ballad", "#NhacAI",
              "NỘI DUNG SỬ DỤNG YẾU TỐ AI.", "Bolero giọng AI cực ngọt", "Tình ca (AI)", "Ai Cho Tôi Tình Yêu | Cover by AI"]:
        assert ai_reason(t), t
    # "ai" = người nào: không được nhầm
    for t in ["Ai Lên Xứ Hoa Đào - Hoàng Oanh", "AI CHO TÔI TÌNH YÊU - TUẤN VŨ", "Hát cho ai nghe - Quang Lê",
              "Biết Ai Mà Mong", "Lời bài hát ai đó", "Ai về sông Tương"]:
        assert not ai_reason(t), t
    items = [{"title": "a", "channel": "K1", "ai": "suno"}, {"title": "b", "channel": "K1", "ai": None},
             {"title": "c", "channel": "Ca Sĩ - Topic", "ai": None, "official": True}, {"title": "d", "channel": "K2", "ai": None}]
    out = rank(items)
    assert [x["title"] for x in out] == ["c", "d", "b", "a"] and out[2]["ai_channel"]


def test_yt_save_needs_approval_unless_staff_self_approve(admin):
    r = admin.post("/api/yt/requests", {"yt_id": "AAAAAAAAAA1", "kind": "music", "title": "Bài ngắn - Ca sĩ", "duration": 240}).json()
    assert r["auto"] is False and r["status"] == "pending"   # bài ngắn cũng phải chờ duyệt
    q = json.load(open(os.path.join(_yt_dir(), "queue.json")))
    assert all(j["yt_id"] != "AAAAAAAAAA1" for j in q["jobs"])
    r = admin.post("/api/yt/requests", {"yt_id": "AAAAAAAAAA2", "kind": "music", "title": "Bài khác", "duration": 200, "self_approve": True}).json()
    assert r["auto"] is True and r["status"] == "approved"   # quản trị tự lưu = đã duyệt
    for v in ("AAAAAAAAAA1", "AAAAAAAAAA2"):
        it = next(x for x in admin.get("/api/admin/yt?scope=all").json()["items"] if x["yt_id"] == v)
        admin.post(f"/api/admin/yt/{it['id']}", {"action": "reject"})


def test_yt_cookies_upload_never_returns_content(admin):
    from conftest import DATA as D
    assert admin.post("/api/admin/yt/cookies", {"text": "hello world"}).status_code == 400
    secret = "SECRETVALUE123"
    txt = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t%d\tSAPISID\t%s\n.evil.com\tTRUE\t/\tTRUE\t0\tX\tY\n" % (int(time.time()) + 86400, secret)
    r = admin.post("/api/admin/yt/cookies", {"text": txt})
    assert r.status_code == 200 and secret not in r.text
    info = admin.get("/api/admin/yt/cookies").json()
    assert info["present"] and info["login"] and info["count"] == 1 and secret not in json.dumps(info)
    p = os.path.join(D, "yt-cookies.txt")
    assert oct(os.stat(p).st_mode & 0o777) == "0o600" and "evil.com" not in open(p).read()
    assert admin.delete("/api/admin/yt/cookies").json()["present"] is False


def test_yt_popular_and_play_invalid(admin):
    d = admin.get("/api/admin/yt/popular?days=7").json()
    assert "items" in d and d["rule"]["plays"] >= 1
    assert admin.post("/api/play", {"yt": "../etc/passwd"}).status_code == 400
    assert admin.post("/api/admin/yt/save", {"yt_id": "bad", "kind": "music"}).status_code == 400


def test_ytcookies_merge_back_and_generation(tmp_path):
    from app import ytcookies as yc
    p = str(tmp_path / "yt-cookies.txt")
    fut = int(time.time()) + 86400
    line = lambda name, val: f".youtube.com\tTRUE\t/\tTRUE\t{fut}\t{name}\t{val}"
    assert yc.save_upload(p, "rác") == 0 and not os.path.exists(p)
    assert yc.save_upload(p, "\n".join([line("SAPISID", "a1"), line("PREF", "x"), ".evil.com\tTRUE\t/\tTRUE\t0\tX\tY"])) == 2
    used = str(tmp_path / "used.txt")
    gen = yc.checkout(p, used)
    assert gen
    # yt-dlp ghi bản sao theo kiểu của nó (không có dòng gen) với cookie đã xoay vòng
    open(used, "w").write("# Netscape HTTP Cookie File\n" + line("SAPISID", "a2") + "\n" + line("SID", "s2") + "\n")
    assert yc.merge_back(p, used, gen) is True
    _, cur = yc.parse(open(p).read())
    vals = {k[2]: v.split("\t")[6] for k, v in cur.items()}
    assert vals == {"SAPISID": "a2", "PREF": "x", "SID": "s2"} and yc.read_gen(p) == gen
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    assert yc.get_status(p).get("refreshed_at")
    # bản sao mất cookie đăng nhập (bị đăng xuất) -> không ghi đè
    open(used, "w").write(line("PREF", "y") + "\n")
    assert yc.merge_back(p, used, gen) is False
    # quản trị tải file mới (thế hệ mới) trong lúc yt-dlp đang chạy -> không ghi cookie cũ vào
    gen_old = yc.checkout(p, used)
    yc.save_upload(p, line("SAPISID", "new"))
    open(used, "w").write(line("SAPISID", "old") + "\n")
    assert yc.merge_back(p, used, gen_old) is False
    assert "new" in open(p).read() and "old" not in open(p).read()
    # nhận dạng lỗi cookie
    assert yc.classify("WARNING: The provided YouTube account cookies are no longer valid")
    assert yc.classify("ERROR: Sign in to confirm you’re not a bot")
    assert yc.classify("ERROR: Sign in to confirm your age") is None
    yc.report_run(p, gen, "Login details are needed", False, "runner")
    assert yc.get_status(p)["ok"] is False


def test_yt_cookie_status_in_admin(admin):
    from conftest import DATA as D
    from app import ytcookies as yc
    fut = int(time.time()) + 86400
    assert admin.post("/api/admin/yt/cookies", {"text": f".youtube.com\tTRUE\t/\tTRUE\t{fut}\tSAPISID\tzz"}).status_code == 200
    p = os.path.join(D, "yt-cookies.txt")
    yc.set_status(p, ok=False, error="Cookie không còn đăng nhập", checked_at=int(time.time()))
    info = admin.get("/api/admin/yt/cookies").json()
    assert info["ok"] is False and "đăng nhập" in info["error"] and "zz" not in json.dumps(info)
    assert admin.delete("/api/admin/yt/cookies").json()["present"] is False
    assert not os.path.exists(yc.status_path(p))


def test_yt_play_direct_live(admin):
    """Phát thẳng từ YouTube (cần mạng): chỉ chạy khi HGVM_YT_LIVE=1."""
    import pytest
    if os.environ.get("HGVM_YT_LIVE") != "1":
        pytest.skip("cần mạng – đặt HGVM_YT_LIVE=1")
    t0 = time.time()
    r = admin.post("/api/play", {"yt": "kJQP7kiw5Fk", "caps": {"hevc": False, "secure": True, "mse": True, "maxh": 1080}})
    assert r.status_code == 200, r.text
    d = r.json()
    print("thời gian mở:", round(time.time() - t0, 1), "giây", d["mode"], d["codecs"], d["height"])
    assert d["sid"] and d["codecs"] and "mp4a" in d["codecs"] and d["duration"] > 10
    assert not os.path.isdir(os.path.join(DATA, "cache", "yt")) or not os.listdir(os.path.join(DATA, "cache", "yt"))
    t0 = time.time()
    r = admin.post(f"/api/stream/{d['sid']}/seek", {"pos": 120})
    assert r.status_code == 200, r.text
    print("tua tới 2:00:", round(time.time() - t0, 1), "giây", {k: v for k, v in r.json().items() if k in ("epoch", "start")})
    assert abs(r.json()["start"] - 120) < 10
    admin.post(f"/api/stream/{d['sid']}/stop")


def test_search_yt_only_excludes_movies(admin):
    allr = admin.get("/api/search?q=me").json()
    yt = admin.get("/api/search?yt=1&q=me").json()
    assert yt["external"] == []
    assert all(x["id"] in {i["id"] for i in allr["items"]} for x in yt["items"])
    titles = admin.get("/api/search?yt=1&q=zoo").json()["items"]
    assert all("zoo" in (x.get("name_en") or x.get("name") or "").lower() for x in titles)


def test_search_yt_empty_lists_all_saved(admin):
    """Mở mục YouTube & Nhạc (chưa gõ gì) -> toàn bộ video đã tải, thẻ có ảnh 16:9 (thumb), không lẫn phim."""
    d = admin.get("/api/search?yt=1&q=").json()
    assert d["external"] == []
    assert d["items"], "flow test phải để lại 1 video trong thư viện"
    assert all(x.get("yt") for x in d["items"])
    zoo = next(x for x in d["items"] if x["yt"] == VID)
    assert zoo["thumb"] is None or zoo["thumb"].startswith("/img/")
    assert admin.get("/api/search?yt=1&cat=youtube-video").json()["items"]
    assert all(x["yt"] != VID for x in admin.get("/api/search?yt=1&cat=am-nhac").json()["items"])
    assert admin.get("/api/search?q=").json()["items"] == []   # tìm thường không đổi


def test_yt_separate_from_movies(admin):
    """Video YouTube là mục riêng: không lẫn vào phim lẻ (trang chủ, duyệt, banner), có hàng "YouTube & Nhạc" riêng."""
    d = admin.get("/api/home").json()
    rows = {r["key"]: r for r in d["rows"]}
    assert all(not x.get("yt") for x in rows.get("new-movies", {"items": []})["items"])
    assert all(not x.get("yt") for x in d["hero"])
    assert not any(k in rows for k in ("cat-am-nhac", "cat-youtube-video"))
    yt = rows["youtube"]
    assert yt["link"] == "/youtube" and yt["items"] and all(x.get("yt") for x in yt["items"])
    for q in ("kind=movie", "", "sort=added"):
        assert all(not x.get("yt") for x in admin.get("/api/titles?" + q + "&size=96").json()["items"])
    assert any(x.get("yt") == VID for x in admin.get("/api/titles?category=youtube-video").json()["items"])


def test_yt_channels_filter(admin):
    """Kênh của video đã tải lấy từ info.json; lọc danh sách theo kênh."""
    assert admin.post("/api/admin/yt/sync").status_code == 200   # tick() -> fill_channels()
    d = admin.get("/api/search?yt=1").json()
    zoo = next(x for x in d["items"] if x["yt"] == VID)
    assert zoo["channel"] == "jawed"
    assert {"name": "jawed", "n": 1} in d["channels"]
    only = admin.get("/api/search?yt=1&channel=jawed").json()["items"]
    assert [x["yt"] for x in only] == [VID]
    assert admin.get("/api/search?yt=1&channel=khong-co").json()["items"] == []


def test_yt_channel_unknown_404(admin):
    assert admin.get("/api/yt/channel?channel=khong-co-kenh").status_code == 404
    assert admin.get("/api/yt/channel").status_code == 404


def test_yt_channel_live(admin):
    """Thật: kênh 'jawed' (video Me at the zoo) -> danh sách video của kênh. Chỉ chạy khi HGVM_YT_LIVE=1."""
    import pytest
    if os.environ.get("HGVM_YT_LIVE") != "1":
        pytest.skip("cần mạng: HGVM_YT_LIVE=1")
    pytest.importorskip("yt_dlp")
    r = admin.get("/api/yt/channel?channel=jawed")
    assert r.status_code == 200, r.text
    d = r.json()
    assert any(x["yt_id"] == VID and x["available"] for x in d["items"]), d


def test_yt_playlist_validation(admin):
    assert admin.get("/api/yt/playlist?id=PLabcdefghij&channel=khong-co").status_code == 404
    assert admin.get("/api/yt/playlist?id=bad&channel=jawed").status_code in (400, 404)


def test_yt_search_playlist_link_regex():
    from app.youtube import RE_URL_LIST, RE_URL_ID, RE_PLAYLIST
    u = "https://music.youtube.com/playlist?list=OLAK5uy_nahmmX7QhQOznCwlpGN2qkZooemEhMPGk&si=kDflSlO_K_o435Aa&drli=1"
    m = RE_URL_LIST.search(u)
    assert m and RE_PLAYLIST.match(m.group(1)) and not RE_URL_ID.search(u)
    assert RE_URL_LIST.search("https://www.youtube.com/playlist?list=PLabcdefghijk").group(1) == "PLabcdefghijk"
    assert RE_URL_ID.search("https://www.youtube.com/watch?v=abcdefghijk&list=PLabcdefghijk")   # có v= -> vẫn là 1 video


def test_yt_playlist_no_channel_allowed(admin):
    """Mở danh sách phát từ link dán vào: không cần kênh đã tải (không truyền kênh -> không 404 vì kênh)."""
    r = admin.get("/api/yt/playlist?id=bad")
    assert r.status_code == 400
    r = admin.post("/api/yt/playlist/save", {"id": "bad", "channel": "", "kind": "music"})
    assert r.status_code == 400


def test_yt_playlist_save_validation(admin):
    r = admin.post("/api/yt/playlist/save", {"id": "bad", "channel": "jawed", "kind": "music"})
    assert r.status_code == 400
    r = admin.post("/api/yt/playlist/save", {"id": "PLabcdefghijk", "channel": "khong-co", "kind": "music"})
    assert r.status_code == 404
    r = admin.post("/api/yt/playlist/save", {"id": "PLabcdefghijk", "channel": "jawed", "kind": "abc"})
    assert r.status_code == 400


def _seed_batch(statuses, title="Lô thử"):
    """Ghi sẵn một lô (lưu cả danh sách) với các video ở trạng thái cho trước."""
    from app import db
    uid = db.q1("SELECT id FROM users WHERE username='vuminh'")["id"]
    now = db.now()
    bid = db.x("INSERT INTO yt_batches(user_id,playlist_id,title,channel,kind,n,total_sec,created_at) VALUES(?,?,?,?,?,?,?,?)",
               (uid, "PLtestbatch0001", title, "kênh thử", "music", len(statuses), 300 * len(statuses), now)).lastrowid
    for i, st in enumerate(statuses):
        db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,status,created_at,updated_at,batch_id,decided_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (uid, "music", f"bt{bid:03d}{i:06d}"[:11], f"bài {i}", "kênh thử", 300, st, now, now, bid, now))
    return bid


def test_yt_batch_grouped_and_stop(admin):
    """Lô hiện gộp 1 dòng (quản trị + người lưu); dừng phần còn lại -> hết khỏi hàng tải, video đã xong giữ nguyên."""
    bid = _seed_batch(["ready", "approved", "approved", "downloading", "pending"])
    d = admin.get("/api/admin/yt").json()
    b = next(x for x in d["batches"] if x["id"] == bid)
    assert b["counts"] == {"ready": 1, "approved": 2, "downloading": 1, "pending": 1}
    assert not any(x.get("batch_id") == bid and x["status"] in ("approved", "pending") for x in d["items"])   # không ngập danh sách
    mine = admin.get("/api/yt/requests").json()
    assert any(x["id"] == bid for x in mine["batches"])
    assert not any(x.get("batch_id") == bid for x in mine["items"])
    r = admin.post(f"/api/admin/yt/batches/{bid}/stop")
    assert r.status_code == 200 and r.json()["n"] == 4
    b = next(x for x in admin.get("/api/admin/yt").json()["batches"] if x["id"] == bid)
    assert b["counts"] == {"ready": 1, "rejected": 4} and b["stopped_by"]
    q = json.load(open(os.path.join(_yt_dir(), "queue.json")))
    assert not any(j["yt_id"].startswith(f"bt{bid:03d}") for j in q["jobs"])
    assert admin.post(f"/api/admin/yt/batches/{bid}/stop").json()["n"] == 0


def test_yt_batch_done_once(admin):
    """Lô hết việc (đã tải / lỗi) -> đánh dấu xong 1 lần (báo Telegram)."""
    from app import db
    bid = _seed_batch(["ready", "ready", "error"], "Lô xong")
    assert admin.post("/api/admin/yt/sync").status_code == 200   # tick()
    assert db.q1("SELECT done_at FROM yt_batches WHERE id=?", (bid,))["done_at"]
    bid2 = _seed_batch(["ready", "approved"], "Lô đang tải")
    assert admin.post("/api/admin/yt/sync").status_code == 200
    assert db.q1("SELECT done_at FROM yt_batches WHERE id=?", (bid2,))["done_at"] is None


def test_yt_batch_limits():
    from app import youtube as Y
    assert Y.MAX_BATCH >= 1000 and Y.PLAYLIST_MAX >= 5000


def test_yt_karaoke_kind(admin):
    """Mục Karaoke: chọn Âm nhạc mà tên là karaoke -> tự xếp Karaoke; chọn thẳng Karaoke cũng được; có danh mục + thư mục riêng."""
    from app import db
    from app import youtube as Y
    assert Y.kind_for("music", "Đường Tím Bằng Lăng Karaoke Tone Nữ ( Am )") == "karaoke"
    assert Y.kind_for("music", "Giã Từ Kararaoke Tone Nữ Em") == "karaoke"
    assert Y.kind_for("music", "Sơn Tùng M-TP | Lạc Trôi") == "music"
    assert Y.kind_for("video", "Karaoke hậu trường") == "video"
    assert db.q1("SELECT folders FROM categories WHERE slug='karaoke'")["folders"] == '["Karaoke"]'
    for vid, kind, title, want in (("kAraOkE0001", "music", "Mưa Chiều Karaoke Tone Nữ", "karaoke"),
                                   ("kAraOkE0002", "karaoke", "Bài hát bất kỳ", "karaoke")):
        r = admin.post("/api/yt/requests", {"yt_id": vid, "kind": kind, "title": title, "self_approve": True})
        assert r.status_code == 200, r.text
        it = db.q1("SELECT kind FROM yt_requests WHERE yt_id=?", (vid,))
        assert it["kind"] == want
    mine = {x["yt_id"]: x for x in admin.get("/api/yt/requests").json()["items"]}
    assert mine["kAraOkE0001"]["kind_vi"] == "Karaoke"
    q = json.load(open(os.path.join(_yt_dir(), "queue.json")))
    assert {j["yt_id"]: j["kind"] for j in q["jobs"]}.get("kAraOkE0002") == "karaoke"
    assert admin.get("/api/search?yt=1&cat=karaoke").status_code == 200


def test_yt_categories_hidden_from_movies(admin):
    """Danh mục YouTube (Âm nhạc, Karaoke, Video) không hiện trong danh sách danh mục của Phim lẻ."""
    slugs = {c["slug"] for c in admin.get("/api/categories").json()["categories"]}
    assert not slugs & {"am-nhac", "karaoke", "youtube-video"}


def test_yt_delete_trash_restore(admin):
    """Xoá video tải nhầm: ẩn ngay -> runner chuyển vào <ổ>/.hgvm-trash -> khôi phục được. Đường dẫn lạ bị runner từ chối."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import types
    import import_runner as R
    zoo = next(x for x in admin.get("/api/search?yt=1&q=").json()["items"] if x["yt"] == VID)
    root = os.path.join(MEDIA, "xpen240")
    src = os.path.join(root, "Media", "Video", f"Me at the zoo (2005) {{tmdb-yt-{VID}}}")
    assert os.path.isdir(src)
    r = admin.post("/api/admin/yt/delete", {"ids": [zoo["id"], "khong-co"]})
    assert r.status_code == 200 and r.json()["n"] == 1, r.text
    assert admin.post("/api/admin/yt/delete", {"ids": [zoo["id"]]}).json()["n"] == 0   # đã đang xoá
    assert all(x["yt"] != VID for x in admin.get("/api/search?yt=1&q=").json()["items"])   # ẩn ngay
    ops = json.load(open(os.path.join(_yt_dir(), "delete.json")))["ops"]
    op = next(o for o in ops if o["yt_id"] == VID)
    assert op["op"] == "trash" and op["rel_dir"] == f"Media/Video/Me at the zoo (2005) {{tmdb-yt-{VID}}}"

    a = types.SimpleNamespace(data=os.path.join(DATA, "import"), media_root=os.path.join(root, "Media"),
                              roots={"xpen240": root})
    runner = types.SimpleNamespace(yt=types.SimpleNamespace(slots=[], load_queue=lambda: []))
    t = R.YtTrash(runner, a)
    # đường dẫn ngoài Media/<Video|Am-Nhac|Karaoke> hoặc sai mã -> lỗi, không đụng gì
    with open(os.path.join(_yt_dir(), "delete.json")) as f:
        q = json.load(f)
    bad = [{"id": 990001, "op": "trash", "root_key": "xpen240", "rel_dir": "Movies/Chieu-Rap/X (2020) {tmdb-1}", "yt_id": VID},
           {"id": 990002, "op": "trash", "root_key": "xpen240", "rel_dir": op["rel_dir"], "yt_id": "aaaaaaaaaaa"},
           {"id": 990003, "op": "trash", "root_key": "xpen240", "rel_dir": "Media/Video/../../Movies {tmdb-yt-" + VID + "}", "yt_id": VID}]
    R.write_json(os.path.join(_yt_dir(), "delete.json"), dict(q, ops=bad + q["ops"]))
    t.tick()
    assert all(t.items[str(b["id"])]["status"] == "error" for b in bad)
    assert not os.path.exists(src)
    trash = os.path.join(root, ".hgvm-trash", f"yt-{op['id']}-Me at the zoo (2005) {{tmdb-yt-{VID}}}")
    assert os.path.isdir(trash) and t.items[str(op["id"])]["status"] == "trashed"
    assert admin.post("/api/admin/yt/sync").status_code == 200
    items = admin.get("/api/admin/yt/trash").json()["items"]
    it = next(x for x in items if x["yt_id"] == VID)
    assert it["state"] == "trashed" and it["purge_at"] and it["size"] > 0

    assert admin.post(f"/api/admin/yt/trash/{it['id']}/restore").status_code == 200
    assert next(o for o in json.load(open(os.path.join(_yt_dir(), "delete.json")))["ops"] if o["id"] == it["id"])["op"] == "restore"
    t.last = 0
    t.tick()
    assert os.path.isdir(src) and not os.path.exists(trash)
    assert admin.post("/api/admin/yt/sync").status_code == 200
    assert next(x for x in admin.get("/api/admin/yt/trash").json()["items"] if x["id"] == it["id"])["state"] == "restored"
    assert any(x["yt"] == VID for x in admin.get("/api/search?yt=1&q=").json()["items"])   # hiện lại
    assert admin.post(f"/api/admin/yt/trash/{it['id']}/restore").status_code == 409


def test_yt_delete_admin_only(admin):
    assert admin.post("/api/admin/yt/delete", {"ids": []}).status_code == 400


def test_search_yt_total_and_paging(admin):
    """Đã tải về: trả tổng thật (không bị cắt 500) + limit/offset để web tải thêm."""
    d = admin.get("/api/search?yt=1&q=").json()
    assert d["total"] >= len(d["items"]) >= 1
    one = admin.get("/api/search?yt=1&q=&limit=1").json()
    assert len(one["items"]) == 1 and one["total"] == d["total"]
    assert admin.get(f"/api/search?yt=1&q=&limit=1&offset={d['total']}").json()["items"] == []
    assert admin.get("/api/search?yt=1&q=&limit=x").status_code == 400


def test_yt_blocked_and_deleted_are_skipped(admin):
    """Lỗi bản quyền/chặn ở VN: tự từ chối + nhớ (yt_skip), không nhận lại, "Tải lại" không đưa vào hàng tải;
    video đã xoá (tải nhầm) cũng được nhớ để "Lưu cả danh sách" bỏ qua."""
    from app import db
    from app import youtube as Y
    vid = "BLoCkEdVN01"
    assert admin.post("/api/yt/requests", {"yt_id": vid, "kind": "karaoke", "title": "Bài bị chặn", "self_approve": True}).status_code == 200
    r = db.q1("SELECT * FROM yt_requests WHERE yt_id=?", (vid,))
    st = json.load(open(os.path.join(_yt_dir(), "state.json")))
    st["jobs"][str(r["id"])] = {"gen": r["decided_at"], "status": "error",
                                "error": f"Không lấy được thông tin video: ERROR: [youtube] {vid}: Video unavailable. This content is not available in your country due to a legal complaint."}
    json.dump(st, open(os.path.join(_yt_dir(), "state.json"), "w"))
    assert admin.post("/api/admin/yt/sync").status_code == 200
    r = db.q1("SELECT * FROM yt_requests WHERE yt_id=?", (vid,))
    assert r["status"] == "rejected" and "Bị chặn" in r["error"]
    assert db.q1("SELECT reason FROM yt_skip WHERE yt_id=?", (vid,))["reason"] == "blocked"
    assert all(j["yt_id"] != vid for j in json.load(open(os.path.join(_yt_dir(), "queue.json")))["jobs"])
    # "Tải lại" -> vẫn từ chối, không vào hàng tải; yêu cầu mới -> báo bị chặn
    assert admin.post(f"/api/admin/yt/{r['id']}", {"action": "approve"}).json()["changed"] == 0
    assert db.q1("SELECT status FROM yt_requests WHERE id=?", (r["id"],))["status"] == "rejected"
    admin.post(f"/api/admin/yt/{r['id']}", {"action": "delete"})
    res = admin.post("/api/yt/requests", {"yt_id": vid, "kind": "karaoke", "title": "Bài bị chặn"})
    assert res.status_code == 400 and "chặn" in res.json()["error"].lower()
    # danh sách phát: video bị chặn / đã xoá có nhãn skip
    Y.skip_add("DeLeTeD0001", "deleted", "Phim hoạt hình")
    m = {x["yt_id"]: x for x in Y._mark([{"yt_id": vid, "duration": 100, "title": "a"}, {"yt_id": "DeLeTeD0001", "duration": 100, "title": "b"},
                                          {"yt_id": "NoRmAl00001", "duration": 100, "title": "c"}])}
    assert m[vid]["skip"] == "blocked" and m["DeLeTeD0001"]["skip"] == "deleted" and m["NoRmAl00001"]["skip"] is None


def test_yt_channel_save_videos_validation(admin):
    """Lưu mọi video của kênh: chỉ kênh của video đã tải, phải chọn mục lưu."""
    r = admin.post("/api/yt/channel/save-videos", {"channel": "khong-co", "kind": "music"})
    assert r.status_code == 404
    r = admin.post("/api/yt/channel/save-videos", {"channel": "jawed", "kind": "abc"})
    assert r.status_code == 400


def test_yt_single_videos_before_batches(admin):
    """Hàng tải: video lưu riêng lẻ đứng trước video của lô, dù lô được duyệt trước."""
    from app import db, youtube as Y
    bid = _seed_batch(["approved", "approved"], "Lô ưu tiên sau")
    uid = db.q1("SELECT id FROM users WHERE username='vuminh'")["id"]
    now = db.now() + 100
    rid = db.x("""INSERT INTO yt_requests(user_id,kind,yt_id,title,channel,duration,status,created_at,updated_at,decided_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?)""", (uid, "music", "single00001", "lẻ", "kênh thử", 300, "approved", now, now, now)).lastrowid
    try:
        Y.export_queue()
        ids = [j["id"] for j in json.load(open(os.path.join(_yt_dir(), "queue.json")))["jobs"]]
        batch_ids = [r["id"] for r in db.q("SELECT id FROM yt_requests WHERE batch_id=?", (bid,))]
        assert ids.index(rid) < min(ids.index(i) for i in batch_ids)
    finally:
        db.x("DELETE FROM yt_requests WHERE id=? OR batch_id=?", (rid, bid))
        db.x("DELETE FROM yt_batches WHERE id=?", (bid,))
        Y.export_queue()


def test_yt_move_category_keeps_ids(admin):
    """Chuyển mục (tải nhầm mục): runner đổi tên Media/Video/<…> -> Media/Am-Nhac/<…>; giữ mã phim + mã file; đường dẫn lạ bị từ chối."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import types
    import import_runner as R
    from app import db
    zoo = next(x for x in admin.get("/api/search?yt=1&q=").json()["items"] if x["yt"] == VID)
    root = os.path.join(MEDIA, "xpen240")
    name = f"Me at the zoo (2005) {{tmdb-yt-{VID}}}"
    src, dst = os.path.join(root, "Media", "Video", name), os.path.join(root, "Media", "Am-Nhac", name)
    assert os.path.isdir(src)
    fids = sorted(r["id"] for r in db.q("SELECT id FROM files WHERE title_id=?", (zoo["id"],)))
    assert admin.post("/api/admin/yt/move", {"ids": [zoo["id"]], "kind": "abc"}).status_code == 400
    r = admin.post("/api/admin/yt/move", {"ids": [zoo["id"]], "kind": "video"}).json()
    assert r == {"n": 0, "same": 1}                       # đã ở đúng mục
    r = admin.post("/api/admin/yt/move", {"ids": [zoo["id"]], "kind": "music"}).json()
    assert r["n"] == 1
    assert admin.post("/api/admin/yt/move", {"ids": [zoo["id"]], "kind": "music"}).json()["n"] == 0   # đang chuyển
    q = json.load(open(os.path.join(_yt_dir(), "move.json")))
    op = next(o for o in q["ops"] if o["yt_id"] == VID)
    assert op["from"] == f"Media/Video/{name}" and op["to"] == f"Media/Am-Nhac/{name}"
    a = types.SimpleNamespace(data=os.path.join(DATA, "import"), media_root=os.path.join(root, "Media"), roots={"xpen240": root})
    runner = types.SimpleNamespace(yt=types.SimpleNamespace(slots=[], load_queue=lambda: []))
    m = R.YtMove(runner, a)
    bad = [{"id": 980001, "root_key": "xpen240", "from": f"Media/Video/{name}", "to": f"Movies/{name}", "yt_id": VID},
           {"id": 980002, "root_key": "xpen240", "from": f"Media/Video/{name}", "to": "Media/Karaoke/khac {tmdb-yt-" + VID + "}", "yt_id": VID},
           {"id": 980003, "root_key": "xpen240", "from": f"Media/Video/{name}", "to": f"Media/Karaoke/{name}", "yt_id": "aaaaaaaaaaa"}]
    R.write_json(os.path.join(_yt_dir(), "move.json"), dict(q, ops=bad + q["ops"]))
    try:
        m.tick()
        assert all(m.items[str(b["id"])]["status"] == "error" for b in bad)
        assert not os.path.exists(src) and os.path.isdir(dst) and m.items[str(op["id"])]["status"] == "moved"
        assert admin.post("/api/admin/yt/sync").status_code == 200
        t = db.q1("SELECT t.rel_dir, c.slug FROM titles t JOIN categories c ON c.id=t.category_id WHERE t.id=?", (zoo["id"],))
        assert t["rel_dir"] == f"Media/Am-Nhac/{name}" and t["slug"] == "am-nhac"
        fs = db.q("SELECT id, rel_path, status FROM files WHERE title_id=?", (zoo["id"],))
        assert sorted(f["id"] for f in fs) == fids and all(f["rel_path"].startswith(f"Media/Am-Nhac/{name}/") for f in fs)
        assert next(x for x in admin.get("/api/admin/yt/moves").json()["items"] if x["yt_id"] == VID)["state"] == "moved"
        # đích đã có thư mục cùng tên -> báo lỗi, không ghi đè
        os.makedirs(os.path.join(root, "Media", "Karaoke", name), exist_ok=True)
        R.write_json(os.path.join(_yt_dir(), "move.json"), {"ops": [{"id": 980009, "root_key": "xpen240", "from": f"Media/Am-Nhac/{name}",
                                                                      "to": f"Media/Karaoke/{name}", "yt_id": VID}]})
        m.last = 0
        m.tick()
        assert m.items["980009"]["status"] == "error" and os.path.isdir(dst)
    finally:
        k = os.path.join(root, "Media", "Karaoke", name)
        if os.path.isdir(k) and not os.listdir(k):
            os.rmdir(k)
        if os.path.isdir(dst) and not os.path.exists(src):   # trả thư viện test về như cũ
            os.rename(dst, src)
            old, new = f"Media/Am-Nhac/{name}/", f"Media/Video/{name}/"
            db.x("UPDATE files SET rel_path=? || substr(rel_path, ?) WHERE substr(rel_path,1,?)=?", (new, len(old) + 1, len(old), old))
            cat = db.q1("SELECT id FROM categories WHERE slug='youtube-video'")["id"]
            db.x("UPDATE titles SET rel_dir=?, category_id=? WHERE id=?", (f"Media/Video/{name}", cat, zoo["id"]))
        db.x("DELETE FROM yt_moves")
        R.write_json(os.path.join(_yt_dir(), "move.json"), {"ops": []})
