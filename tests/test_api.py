import base64
import json
import os
import subprocess
import tempfile
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import conftest
from conftest import Client

CAPS = {"hevc": False, "hevc10": False, "maxh": 2160, "secure": True}


def title_by_name(c, name):
    items = c.get("/api/titles?size=96").json()["items"]
    return next(i for i in items if i["name"] == name)


def decrypt(key_b64, sid, data):
    return AESGCM(base64.b64decode(key_b64)).decrypt(data[:12], data[12:], sid.encode())


def fetch_all(c, info, max_segments=100, pos_follow=True):
    """Tải init + segment như player, giải mã, trả về bytes fMP4 ghép."""
    sid, epoch = info["sid"], info["epoch"]
    h = {"X-Tok": info["token"], "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "empty"}
    r = c.get(f"/api/stream/{sid}/{epoch}/init", headers=h)
    assert r.status_code == 200, r.text
    out = decrypt(info["key"], sid, r.content)
    pos = info["start"]
    for n in range(max_segments):
        hh = dict(h, **{"X-Pos": str(pos)})
        r = c.get(f"/api/stream/{sid}/{epoch}/{n}", headers=hh)
        if r.status_code == 204 and r.headers.get("X-State") == "end":
            break
        if r.status_code == 204 and r.headers.get("X-State") == "wait":
            pos += 30  # giả lập người xem tiến lên
            r = c.get(f"/api/stream/{sid}/{epoch}/{n}", headers=dict(h, **{"X-Pos": str(pos)}))
        assert r.status_code == 200, (n, r.status_code, r.text)
        out += decrypt(info["key"], sid, r.content)
        if pos_follow:
            pos = float(r.headers["X-Start"]) + float(r.headers["X-Dur"])
        if r.headers.get("X-Last") == "1":
            break
    return out


def _boxes(b, off=0, end=None):
    import struct
    end = len(b) if end is None else end
    while off + 8 <= end:
        size, typ = struct.unpack(">I4s", b[off:off + 8])
        hdr = 8
        if size == 1:
            size, hdr = struct.unpack(">Q", b[off + 8:off + 16])[0], 16
        yield typ, off + hdr, off + size
        off += size


def _find(b, path, off=0, end=None):
    out = []
    for t, ds, e in _boxes(b, off, end):
        if t == path[0]:
            out += [(ds, e)] if len(path) == 1 else _find(b, path[1:], ds, e)
    return out


def tfdt_seconds(init, seg):
    """Mốc thời gian MSE thực dùng (tfdt / timescale) của từng track trong segment fMP4."""
    import struct
    scales = []
    for ds, _ in _find(init, [b"moov", b"trak", b"mdia", b"mdhd"]):
        scales.append(struct.unpack(">I", init[ds + 12:ds + 16] if init[ds] == 0 else init[ds + 20:ds + 24])[0])
    vals = []
    for ds, _ in _find(seg, [b"moof", b"traf", b"tfdt"]):
        vals.append(struct.unpack(">Q", seg[ds + 4:ds + 12])[0] if seg[ds] == 1 else struct.unpack(">I", seg[ds + 4:ds + 8])[0])
    return [v / sc for v, sc in zip(vals, scales)]


def seek_and_check_tfdt(c, info, pos):
    """Sau khi tua, tfdt của segment đầu phải là mốc tuyệt đối (Chrome MSE bỏ qua edit list)."""
    r = c.post(f"/api/stream/{info['sid']}/seek", {"pos": pos})
    assert r.status_code == 200, r.text
    s = r.json()
    h = {"X-Tok": info["token"], "X-Pos": str(pos)}
    init = decrypt(info["key"], info["sid"], c.get(f"/api/stream/{info['sid']}/{s['epoch']}/init", headers=h).content)
    seg = decrypt(info["key"], info["sid"], c.get(f"/api/stream/{info['sid']}/{s['epoch']}/0", headers=h).content)
    t = tfdt_seconds(init, seg)
    assert t and all(pos - 8 < x <= pos + 0.5 for x in t), (pos, t)
    return s


def probe_bytes(data):
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(data)
        p = f.name
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_type,width,height,channels:format=duration,start_time",
                            "-of", "json", p], capture_output=True)
        dec = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-f", "null", "-"], capture_output=True)
        return json.loads(r.stdout), dec.stderr.decode()
    finally:
        os.unlink(p)


def test_scan_result(admin):
    ov = admin.get("/api/admin/overview").json()
    assert ov["counts"]["movies"] == 5
    assert ov["counts"]["tv"] == 2
    assert ov["counts"]["episodes"] == 5
    assert ov["counts"]["review"] == 1
    assert ov["scan"]["stats"]["errors"] == []


def test_auth_guards(server, admin):
    anon = Client(server)
    assert anon.get("/api/home").status_code == 401
    assert anon.post("/api/auth/setup", {"username": "x", "password": "12345678"}).status_code == 400
    # thiếu header CSRF
    r = admin.s.post(admin.base + "/api/auth/logout")
    assert r.status_code == 403
    bad = Client(server)
    assert bad.post("/api/auth/login", {"username": "vuminh", "password": "sai"}).status_code == 401


def test_home_browse_search_detail(admin):
    home = admin.get("/api/home").json()
    keys = [r["key"] for r in home["rows"]]
    assert "new-movies" in keys and "cat-han-quoc" in keys
    assert home["hero"]
    r = admin.get("/api/search", params={"q": "ha canh"}).json()
    assert r["items"][0]["name"] == "Hạ Cánh Nơi Anh"
    r = admin.get("/api/search", params={"q": "bo gia"}).json()
    assert r["items"][0]["name"] == "Bố Già"
    r = admin.get("/api/titles", params={"kind": "movie", "genre": "Phim Hoạt Hình", "facets": "1"}).json()
    assert [i["name"] for i in r["items"]] == ["Những Mảnh Ghép Cảm Xúc 2"]
    assert "Tài Liệu" in r["facets"]["genres"]
    tv = title_by_name(admin, "Hạ Cánh Nơi Anh")
    d = admin.get(f"/api/titles/{tv['id']}").json()
    assert [e["episode"] for e in d["seasons"][0]["episodes"]] == [1, 2]
    assert d["up_next"]["label"] == "Tập 1"
    img = admin.get(tv["poster"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/webp"
    # không lộ đường dẫn thật
    assert "/tmp/" not in json.dumps(d) and "xpen" not in json.dumps(d)


def test_play_remux_h264_and_decrypt(admin):
    t = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    r = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS, "audio": 1})
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["mode"] == "remux" and info["codecs"].startswith("avc1")
    assert len(info["audio"]) == 2 and info["subs"][0]["label"].startswith("Tiếng Việt")
    data = fetch_all(admin, info)
    meta, errs = probe_bytes(data)
    kinds = {s["codec_type"]: s for s in meta["streams"]}
    assert kinds["video"]["codec_name"] == "h264"
    assert kinds["audio"]["codec_name"] == "aac" and kinds["audio"]["channels"] == 2  # AC3 5.1 -> AAC stereo
    assert float(meta["format"]["duration"]) > 70
    assert "error" not in errs.lower(), errs
    sub = admin.get(f"/api/stream/{info['sid']}/subs/0", headers={"X-Tok": info["token"]})
    assert sub.status_code == 200 and sub.text.startswith("WEBVTT") and "Dune VI" in sub.text
    admin.post(f"/api/stream/{info['sid']}/stop", {"pos": 40})
    d = admin.get(f"/api/titles/{t['id']}").json()
    assert round(d["progress"]["position"]) == 40


def test_anti_download_guards(admin, server):
    t = title_by_name(admin, "Bố Già")
    info = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS}).json()
    sid, ep = info["sid"], info["epoch"]
    url = f"/api/stream/{sid}/{ep}/0"
    # không token
    assert admin.get(url).status_code == 403
    # điều hướng trực tiếp (dán link vào trình duyệt / IDM bắt link)
    assert admin.get(url, headers={"X-Tok": info["token"], "Sec-Fetch-Mode": "navigate"}).status_code == 403
    # site khác
    assert admin.get(url, headers={"X-Tok": info["token"], "Sec-Fetch-Site": "cross-site"}).status_code == 403
    # người khác (không cookie) dù có token
    assert Client(server).get(url, headers={"X-Tok": info["token"]}).status_code == 401
    # token giả
    assert admin.get(url, headers={"X-Tok": "9999999999.AAAA"}).status_code == 403
    # dữ liệu trả về đã mã hoá: không phải MP4
    raw = admin.get(f"/api/stream/{sid}/{ep}/init", headers={"X-Tok": info["token"]}).content
    assert b"ftyp" not in raw[:64]
    # tải trước quá xa bị chặn (HGVM_MAX_AHEAD=40 trong test)
    far = admin.get(f"/api/stream/{sid}/{ep}/12", headers={"X-Tok": info["token"], "X-Pos": "0"})
    assert far.status_code == 204 and far.headers["X-State"] == "wait" and not far.content
    admin.post(f"/api/stream/{sid}/stop")
    assert admin.get(url, headers={"X-Tok": info["token"]}).status_code == 404


def test_transcode_hevc10_and_seek(admin):
    t = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")
    info = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS}).json()
    assert info["mode"] == "transcode", info
    assert info["codecs"].startswith("avc1")
    r = admin.post(f"/api/stream/{info['sid']}/seek", {"pos": 50})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["epoch"] == 2 and abs(s["start"] - 50) < 0.01
    info.update(epoch=s["epoch"], start=s["start"])
    data = fetch_all(admin, info)
    meta, errs = probe_bytes(data)
    v = next(x for x in meta["streams"] if x["codec_type"] == "video")
    assert v["codec_name"] == "h264"
    # đoạn từ 50s đến hết (~25s), mốc tuyệt đối bắt đầu ~50s
    st = float(meta["format"].get("start_time") or 0)
    assert 49 < st < 51, meta
    assert 20 < float(meta["format"]["duration"]) - st < 30, meta
    # epoch cũ không dùng được nữa
    old = admin.get(f"/api/stream/{info['sid']}/1/0", headers={"X-Tok": info["token"]})
    assert old.status_code == 204 and old.headers["X-State"] == "epoch" and old.headers["X-Epoch"] == "2"
    sub = admin.get(f"/api/stream/{info['sid']}/subs/0", headers={"X-Tok": info["token"]})
    assert sub.status_code == 200 and "IO2 srt" in sub.text
    admin.post(f"/api/stream/{info['sid']}/stop")


def test_hevc_copy_when_supported(admin):
    t = title_by_name(admin, "Bản Tin Mật")
    d = admin.get(f"/api/titles/{t['id']}").json()
    ep = d["seasons"][0]["episodes"][1]
    info = admin.post("/api/play", {"title_id": t["id"], "episode_id": ep["id"], "caps": dict(CAPS, hevc=True)}).json()
    assert info["mode"] == "remux" and info["codecs"].startswith("hvc1")
    assert info["next"]["episode"] == 3
    data = fetch_all(admin, info)
    meta, errs = probe_bytes(data)
    assert next(x for x in meta["streams"] if x["codec_type"] == "video")["codec_name"] == "hevc"
    admin.post(f"/api/stream/{info['sid']}/stop")


def test_vp9_and_embedded_subs(admin):
    t = title_by_name(admin, "Hành Tinh Của Chúng Ta")
    info = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS, "quality": "480"}).json()
    assert info["mode"] == "transcode"
    admin.post(f"/api/stream/{info['sid']}/stop")
    tv = title_by_name(admin, "Hạ Cánh Nơi Anh")
    d = admin.get(f"/api/titles/{tv['id']}").json()
    ep = d["seasons"][0]["episodes"][0]
    info = admin.post("/api/play", {"title_id": tv["id"], "episode_id": ep["id"], "caps": CAPS, "audio": 1}).json()
    assert info["audio_idx"] == 1
    emb = next(s for s in info["subs"] if "nhúng" in s["label"])
    for _ in range(50):
        r = admin.get(f"/api/stream/{info['sid']}/subs/{emb['idx']}", headers={"X-Tok": info["token"]})
        if r.status_code == 200:
            break
        assert r.status_code == 202
        time.sleep(0.2)
    assert "Phụ đề nhúng" in r.text
    admin.post(f"/api/stream/{info['sid']}/ping", {"pos": 30, "paused": False})
    admin.post(f"/api/stream/{info['sid']}/stop", {"pos": 30})
    home = admin.get("/api/home").json()
    cw = next(r for r in home["rows"] if r["key"] == "continue")
    assert any(i["id"] == tv["id"] and i["resume"]["episode_id"] == ep["id"] for i in cw["items"])


def test_admin_review_and_edit(admin):
    lst = admin.get("/api/admin/titles", params={"status": "review"}).json()["items"]
    assert len(lst) == 1 and lst[0]["name"] == "Some Random Movie"
    tid = lst[0]["id"]
    assert admin.patch(f"/api/admin/titles/{tid}", {"title_vi": "Một Phim Ngẫu Nhiên", "status": "active"}).status_code == 200
    r = admin.get("/api/search", params={"q": "ngau nhien"}).json()
    assert r["items"][0]["id"] == tid
    assert admin.patch(f"/api/admin/titles/{tid}", {"status": "hidden"}).status_code == 200
    assert admin.get(f"/api/titles/{tid}").status_code == 404
    # rescan không ghi đè tên đã sửa tay
    admin.post("/api/admin/scan", {"mode": "full"})
    for _ in range(200):
        if not admin.get("/api/admin/scan").json()["scan"]["running"]:
            break
        time.sleep(0.2)
    t = admin.get(f"/api/admin/titles/{tid}").json()
    assert t["title_vi"] == "Một Phim Ngẫu Nhiên" and t["status"] == "hidden"


def test_invite_register_and_kid_restrictions(admin, server):
    inv = admin.post("/api/admin/invites", {"role": "user", "days": 3, "note": "bé Na"}).json()
    kid = Client(server)
    assert kid.get(f"/api/auth/invite/{inv['code']}").json()["valid"]
    r = kid.post("/api/auth/register", {"code": inv["code"], "username": "bena", "password": "matkhau-be-na"})
    assert r.status_code == 200, r.text
    assert kid.post("/api/auth/register", {"code": inv["code"], "username": "khac", "password": "12345678x"}).status_code == 400
    users = admin.get("/api/admin/users").json()["users"]
    uid = next(u["id"] for u in users if u["username"] == "bena")
    admin.patch(f"/api/admin/users/{uid}", {"is_kid": 1})
    names = {i["name"] for i in kid.get("/api/titles?size=96").json()["items"]}
    assert names == {"Những Mảnh Ghép Cảm Xúc 2", "Hành Tinh Của Chúng Ta"}, names
    dune = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    assert kid.post("/api/play", {"title_id": dune["id"], "caps": CAPS}).status_code == 404
    assert kid.get("/api/admin/overview").status_code == 403
    # khoá tài khoản -> bị đăng xuất ngay
    admin.patch(f"/api/admin/users/{uid}", {"is_active": 0})
    assert kid.get("/api/home").status_code == 401


def test_webhook_scan(admin, server):
    c = Client(server)
    assert c.s.post(server + "/api/hooks/scan", json={"path": "/x"}).status_code == 403
    media = os.environ.get("HGVM_TEST_MEDIA", "/tmp/hgvm-media")
    r = c.s.post(server + "/api/hooks/scan", headers={"X-Hook-Secret": "hook-secret-test"},
                 json={"path": f"{media}/xpen240/Movies/Chieu-Rap/part-01/Dune Part Two (2024) {{tmdb-693134}}"})
    assert r.status_code == 200, r.text
    r = c.s.post(server + "/api/hooks/scan", headers={"X-Hook-Secret": "hook-secret-test"}, json={"path": "/etc/passwd"})
    assert r.status_code == 400


def test_totp_flow(admin, server):
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app import security
    b = admin.post("/api/auth/totp/begin").json()
    code = security.totp_at(b["secret"], int(time.time()))
    assert admin.post("/api/auth/totp/enable", {"secret": b["secret"], "token": b["token"], "code": code}).status_code == 200
    c = Client(server)
    r = c.post("/api/auth/login", {"username": "vuminh", "password": "matkhau-rat-manh"}).json()
    assert r.get("need_totp")
    r = c.post("/api/auth/login", {"username": "vuminh", "password": "matkhau-rat-manh",
                                   "totp": security.totp_at(b["secret"], int(time.time()))})
    assert r.status_code == 200
    assert admin.post("/api/auth/totp/disable", {"password": "matkhau-rat-manh"}).status_code == 200


def test_seek_absolute_tfdt_remux_and_transcode(admin):
    for name, mode in (("Dune: Hành Tinh Cát – Phần Hai", "remux"), ("Những Mảnh Ghép Cảm Xúc 2", "transcode")):
        t = title_by_name(admin, name)
        info = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS}).json()
        assert info["mode"] == mode, info
        seek_and_check_tfdt(admin, info, 40)
        admin.post(f"/api/stream/{info['sid']}/stop")


def test_info_json_people_and_vietnamese_overview(admin):
    from conftest import FAKE_VI
    t = title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")
    for _ in range(100):  # worker dịch chạy nền sau lượt quét
        d = admin.get(f"/api/titles/{t['id']}").json()
        if d.get("overview") == FAKE_VI:
            break
        time.sleep(0.1)
    assert d["overview"] == FAKE_VI, d.get("overview")
    assert d["directors"] == ["Kelsey Mann"], d["directors"]
    names = [c["name"] for c in d["cast"]]
    assert names == ["Amy Poehler", "Maya Hawke"], d["cast"]
    assert d["cast"][0]["photo"].endswith("/w185/amy.jpg") and d["cast"][0]["character"] == "Joy (voice)"
    assert not d["cast"][1].get("photo")
    # định dạng cũ "a, b" vẫn đọc được
    dune = admin.get(f"/api/titles/{title_by_name(admin, 'Dune: Hành Tinh Cát – Phần Hai')['id']}").json()
    assert dune["directors"] == ["Denis Villeneuve"] and [c["name"] for c in dune["cast"]] == ["Timothée Chalamet", "Zendaya"]
    # quét lại không làm mất bản dịch (lấy từ cache, không gọi lại model)
    admin.post("/api/admin/scan", {"mode": "full"})
    for _ in range(300):
        if not admin.get("/api/admin/scan").json()["scan"].get("running"):
            break
        time.sleep(0.2)
    assert admin.get(f"/api/titles/{t['id']}").json()["overview"] == FAKE_VI
    ov = admin.get("/api/admin/overview").json()["translate"]
    assert ov["enabled"] and ov["done"] == 1 and ov["failed"] == 0, ov


def test_vietnamese_detector():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app.library import translate as tr
    assert tr.is_vietnamese("Bộ phim hài ấm áp này kể về câu chuyện của Yong Gu.")
    assert tr.is_vietnamese("Chuyện gia đình ông Ba Sang.")
    assert not tr.is_vietnamese("After witnessing his billionaire boss' murder, Cole Reed boards a cargo ship.")
    assert not tr.is_vietnamese("Un café à Paris, où l'été est très chaud et la vie très belle pour tout le monde.")
    assert tr._valid("Hello world, this is a story.", "Khi lễ đính hôn 导致 hỗn loạn") == "lẫn chữ Hán/Hàn/Nhật"
    assert tr._clean('Bản dịch: "Xin chào thế giới"') == "Xin chào thế giới"


def test_episode_thumbnails_from_video(admin):
    """Không có TMDB: ảnh tập được cắt từ chính file video (worker nền sau lượt quét)."""
    for name in ("Hạ Cánh Nơi Anh", "Bản Tin Mật"):
        tv = title_by_name(admin, name)
        for _ in range(300):
            d = admin.get(f"/api/titles/{tv['id']}").json()
            eps = [e for s in d["seasons"] for e in s["episodes"]]
            if eps and all(e["still"] for e in eps):
                break
            time.sleep(0.2)
        assert eps and all(e["still"] for e in eps), [(e["name"], e["still"]) for e in eps]
        r = admin.get(eps[0]["still"])
        assert r.status_code == 200 and r.content[:4] == b"RIFF" and r.content[8:12] == b"WEBP", r.headers
    ov = admin.get("/api/admin/overview").json()["thumbs"]
    assert ov["done"] >= len(eps) and ov["failed"] == 0, ov


def test_placeholder_overview_is_empty():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app.library.scanner import Scanner
    from app.library import parse
    m = Scanner._meta_from_info({"overview": "Chưa có tóm tắt nội dung."}, parse.parse_folder("X (2020) {tmdb-1}"))
    assert m["overview"] is None


def test_full_scan_queued_while_busy(admin):
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    r = admin.post("/api/admin/scan", {"mode": "quick"})
    assert r.status_code == 200, r.text
    r = admin.post("/api/admin/scan", {"mode": "full"})
    assert r.status_code == 200 and (r.json().get("queued") or r.json().get("started")), r.text
    for _ in range(300):
        last = admin.get("/api/admin/scan").json()
        if not last["scan"].get("running") and not last["scan"].get("queued"):
            break
        time.sleep(0.2)
    modes = [s["mode"] for s in last["last_scans"][:2]]
    assert "full" in modes, last["last_scans"][:2]
    assert all(s["status"] == "done" for s in last["last_scans"][:2])


def test_tmdb_v3_key_in_token_var(monkeypatch):
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app import config
    from app.library import tmdb
    monkeypatch.setattr(tmdb.db, "get_setting", lambda k: None)
    monkeypatch.setattr(config.settings, "tmdb_api_key", None)
    monkeypatch.setattr(config.settings, "tmdb_token", "0123456789abcdef0123456789abcdef")
    assert tmdb.credentials() == ("0123456789abcdef0123456789abcdef", None)
    monkeypatch.setattr(config.settings, "tmdb_token", "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ4In0.sig")
    assert tmdb.credentials() == (None, "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ4In0.sig")


def test_generic_episode_names():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app.library.scanner import _ep_name
    assert _ep_name("Episode 1") is None and _ep_name("EP. 12") is None and _ep_name("Tập 3") is None
    assert _ep_name("The Reunion") == "The Reunion"


def test_title_case_and_pick_vi():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app.library import titles
    assert titles.title_case("Cầy mangut") == "Cầy Mangut"
    assert titles.title_case("100 mét") == "100 Mét"
    assert titles.title_case("Star Wars: Mandalorian và Grogu") == "Star Wars: Mandalorian Và Grogu"
    assert titles.title_case("BURN·E") == "BURN·E" and titles.title_case("That 90s Show") == "That 90s Show"
    assert titles.title_case("iPhone và (bạn bè)") == "iPhone Và (Bạn Bè)"
    assert titles.title_case("Hunter x Hunter: nhiệm vụ cuối") == "Hunter x Hunter: Nhiệm Vụ Cuối"
    assert titles.title_case("Godzilla vs. Kong") == "Godzilla vs. Kong"
    # phim Việt: tên gốc là tiếng Việt -> dùng tên gốc
    assert titles.pick_vi({"title_vi": "The Gamble", "title_en": "The Gamble", "original_title": "Canh Bạc"}) == "Canh Bạc"
    assert titles.pick_vi({"title_vi": "Bông hoa trong nhà tù", "title_en": "The Flower in Prison"}) == "Bông Hoa Trong Nhà Tù"


def test_titles_always_vietnamese_and_alt_names(admin):
    """Phim chỉ có tên tiếng Anh được đặt tên Việt (Ollama), viết hoa đầu từ; chi tiết vẫn có tên Anh."""
    names = [i["name"] for i in admin.get("/api/titles?size=96").json()["items"]]
    assert "Hành Tinh Của Chúng Ta" in names and "Our Planet" not in names, names
    # (phim "Cần xác nhận" giữ tên thư mục: đã kiểm tra trong test_admin_review_and_edit)
    t = title_by_name(admin, "Hành Tinh Của Chúng Ta")
    d = admin.get(f"/api/titles/{t['id']}").json()
    assert d["name_en"] == "Our Planet"
    r = admin.get("/api/search?q=our planet").json()
    assert any(x["id"] == t["id"] for x in r.get("items", r.get("results", []))), r
    io2 = admin.get(f"/api/titles/{title_by_name(admin, 'Những Mảnh Ghép Cảm Xúc 2')['id']}").json()
    assert io2["name_en"] == "Inside Out 2"


def test_translate_title_keeps_lowercase_x(admin, server):
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app import config
    from app.library import translate
    import conftest
    old = config.settings.translate_url
    config.settings.translate_url = conftest.fake_ollama()
    try:
        vi, err = translate.translate_title({"title_en": "Hunter x Hunter", "kind": "tv"})
    finally:
        config.settings.translate_url = old
    assert vi == "Hunter x Hunter: Thợ Săn", (vi, err)


def test_generated_art_and_incomplete_filter(admin):
    """Phim không có ảnh nào (thư mục chưa chuẩn) -> poster/ảnh nền cắt từ video; bộ lọc "Thiếu thông tin"."""
    items = []
    for _ in range(150):
        items = admin.get("/api/admin/titles", params={"status": "all", "q": "ngau nhien"}).json()["items"]
        if items and items[0]["poster"] and items[0]["backdrop"]:
            break
        time.sleep(0.2)
    assert items and items[0]["poster"] and items[0]["backdrop"], items
    r = admin.get(items[0]["poster"])
    assert r.status_code == 200 and r.content[8:12] == b"WEBP"
    inc = admin.get("/api/admin/titles", params={"status": "incomplete"}).json()
    names = [i["name"] for i in inc["items"]]
    # Hành Tinh Của Chúng Ta (Our Planet) không có tóm tắt -> thiếu thông tin; phim đủ thông tin thì không
    assert "Hành Tinh Của Chúng Ta" in names and "Bố Già" not in names, names
    assert admin.get("/api/admin/overview").json()["counts"]["incomplete"] == inc["total"]


def test_poster_from_frame_renders_vietnamese():
    import io, sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from PIL import Image
    from app.library import thumbs
    buf = io.BytesIO(); Image.new("RGB", (1920, 1080), (40, 90, 160)).save(buf, "JPEG")
    out = thumbs.poster_from_frame(buf.getvalue(), "Những Mảnh Ghép Cảm Xúc Rất Dài Để Xuống Dòng", 2024)
    im = Image.open(io.BytesIO(out))
    assert im.size == (780, 1170)


def _wait(fn, timeout=20):
    t = time.time()
    while time.time() - t < timeout:
        v = fn()
        if v:
            return v
        time.sleep(0.3)
    raise AssertionError("hết giờ chờ")


def test_import_runner(admin, tmp_path):
    """Nút "Chạy nhập phim": website ghi yêu cầu, dịch vụ host chạy script cố định, log + trạng thái + dừng an toàn."""
    import shutil, signal, subprocess, sys
    import conftest
    root = os.path.dirname(os.path.dirname(__file__))
    # thư mục Download-new giả
    dl = conftest.DOWNLOADS
    shutil.rmtree(dl, ignore_errors=True)
    os.makedirs(f"{dl}/Movies/Animation/Coco (2017) [Coco] {{tmdb-354912}}")
    open(f"{dl}/Movies/Animation/Coco (2017) [Coco] {{tmdb-354912}}/a.mkv", "w").close()
    os.makedirs(f"{dl}/Movies/Animation/LOCKED/Cars (2006) {{tmdb-920}}")
    os.makedirs(f"{dl}/TV Shows/Asian [Korean]/Moving (2023) {{tmdb-1}}/Season 1")
    open(f"{dl}/TV Shows/Asian [Korean]/Moving (2023) {{tmdb-1}}/Season 1/e1.mkv", "w").close()
    pend = admin.get("/api/admin/import", params={"pending": "refresh"}).json()["pending"]
    got = {(i["kind"], i["source"], i["locked"], i["videos"]) for i in pend["items"]}
    assert got == {("movie", "Animation", False, 1), ("movie", "Animation", True, 0), ("tv", "Asian [Korean]", False, 1)}, got

    # chưa có dịch vụ -> báo rõ, không chạy
    assert admin.get("/api/admin/import").json()["status"]["online"] is False
    assert admin.post("/api/admin/import/run").status_code == 409

    script = tmp_path / "auto_import.py"
    script.write_text("import sys, time, signal\n"
                      "stop = []\n"
                      "signal.signal(signal.SIGINT, lambda *a: stop.append(1) or print('nhận Ctrl+C', flush=True))\n"
                      "print('args', sys.argv[1:], flush=True)\n"
                      "for i in range(int(open(__file__ + '.n').read())):\n"
                      "    print('phim', i, flush=True); time.sleep(0.3)\n"
                      "    if stop: print('dừng an toàn'); sys.exit(0)\n")
    (tmp_path / "auto_import.py.n").write_text("3")
    nas = tmp_path / "nas"; (nas / "x").mkdir(parents=True)
    imp = os.path.join(conftest.DATA, "import")
    runner = subprocess.Popen([sys.executable, os.path.join(root, "tools", "import_runner.py"), "--data", imp,
                               "--script", str(script), "--python", sys.executable, "--check", str(nas)])
    try:
        _wait(lambda: admin.get("/api/admin/import").json()["status"]["online"])
        assert admin.post("/api/admin/import/run").status_code == 200
        assert admin.post("/api/admin/import/run").status_code == 409  # không chạy chồng
        d = _wait(lambda: (lambda d: d if (d["status"].get("last") or {}).get("exit_code") == 0 else None)(admin.get("/api/admin/import").json()))
        assert "args ['--auto-full']" in d["log"] and "phim 2" in d["log"] and "Kết thúc" in d["log"], d["log"]
        assert d["status"]["last"]["by"] and len(d["logs"]) == 1

        # dừng an toàn
        (tmp_path / "auto_import.py.n").write_text("100")
        assert admin.post("/api/admin/import/run").status_code == 200
        _wait(lambda: admin.get("/api/admin/import").json()["status"].get("state") == "running")
        assert admin.post("/api/admin/import/stop").status_code == 200
        d = _wait(lambda: (lambda d: d if (d["status"].get("last") or {}).get("stopped") else None)(admin.get("/api/admin/import").json()))
        assert "dừng an toàn" in d["log"] and "phim 99" not in d["log"]

        # NAS trống -> từ chối chạy
        shutil.rmtree(nas / "x")
        assert admin.post("/api/admin/import/run").status_code == 200
        d = _wait(lambda: admin.get("/api/admin/import").json()["status"].get("last_refused"))
        assert "trống" in d["reason"]
        assert admin.get("/api/admin/import", params={"log": "../secret.key"}).json()["log"] == ""
    finally:
        runner.send_signal(signal.SIGTERM)
        runner.wait(10)
    _wait(lambda: not admin.get("/api/admin/import").json()["status"]["online"])


def test_tmdb_network_errors_do_not_abort_scan(monkeypatch):
    """Lỗi mạng khi lấy TMDB/ảnh: thử lại, bỏ qua phim lỗi (để lượt sau), không làm dừng cả lượt quét."""
    import sys
    import requests as rq
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app.library import scanner as sc, tmdb
    monkeypatch.setattr(tmdb.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    calls = []

    def flaky(url, timeout=None, **kw):
        calls.append(url)
        if len(calls) < 3:
            raise rq.ReadTimeout("hết giờ")
        r = rq.Response(); r.status_code = 200; r._content = b"IMG"; return r
    monkeypatch.setattr(tmdb.requests, "get", flaky)
    assert tmdb.download_image("/a.jpg", "w780") == b"IMG" and len(calls) == 3
    monkeypatch.setattr(tmdb.requests, "get", lambda *a, **k: (_ for _ in ()).throw(rq.ReadTimeout("hết giờ")))
    try:
        tmdb.download_image("/a.jpg")
        raise AssertionError("phải báo lỗi kết nối")
    except tmdb.TmdbError as e:
        assert "kết nối" in str(e)

    # _enrich: phim 2 lỗi mạng -> bỏ qua (không đánh dấu đã lấy), phim 3 lỗi lạ -> bỏ qua, phim 1 và 4 vẫn xong
    rows = [{"id": f"m{i}", "kind": "movie", "tmdb_id": i, "ext_id": str(i), "status": "active", "title_vi": f"P{i}"} for i in range(1, 5)]
    done, marked = [], []
    monkeypatch.setattr(tmdb, "enabled", lambda: True)
    monkeypatch.setattr(sc.db, "q", lambda *a, **k: rows)
    monkeypatch.setattr(sc.db, "x", lambda sql, args=(): marked.append(args[-1]))

    def apply(tid, kind, tmdb_id):
        if tid == "m2":
            raise tmdb.TmdbError("Không kết nối được TMDB: reset")
        if tid == "m3":
            raise ValueError("dữ liệu lạ")
        done.append(tid)
    s = sc.Scanner()
    s.progress["stats"] = {"enriched": 0, "errors": []}
    monkeypatch.setattr(s, "apply_tmdb", apply)
    s._enrich()
    assert done == ["m1", "m4"] and "m2" not in marked and "m3" not in marked, (done, marked)
    assert s.progress["stats"]["enriched"] == 2


def test_genres_vietnamese():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from app.library import genres
    assert genres.normalize(["Action & Adventure", "Phim Hành Động", "Drama", "Sci-Fi & Fantasy"]) == \
        ["Hành Động", "Phiêu Lưu", "Chính Kịch", "Khoa Học Viễn Tưởng", "Giả Tượng"]
    assert genres.normalize('[{"id": 28, "name": "Phim Hành Động"}, {"id": 1, "name": "War & Politics"}]') == \
        ["Hành Động", "Chiến Tranh", "Chính Trị"]
    assert genres.normalize("Crime, Kids, Reality, Phim Hài") == ["Hình Sự", "Thiếu Nhi", "Truyền Hình Thực Tế", "Hài"]
    assert genres.normalize(None) == [] and genres.normalize("") == []
    assert genres.normalize(["Hoạt Hình", "Phim Hoạt Hình", "Gia Đình"]) == ["Hoạt Hình", "Gia Đình"]
    raw = '[{"id": 878, "name": "Phim Khoa Học Viễn Tưởng"}, {"id": 14, "name": "Phim Giả Tượng"}]'
    assert genres.normalize(raw) == ["Khoa Học Viễn Tưởng", "Giả Tượng"]
    assert genres.normalize(json.loads(raw)) == ["Khoa Học Viễn Tưởng", "Giả Tượng"]


def test_genre_facets_all_vietnamese(admin):
    """Danh sách "Mọi thể loại" không còn tên tiếng Anh (info.json mẫu của Inside Out 2 ghi tiếng Anh)."""
    import re
    fac = admin.get("/api/titles", params={"facets": "1"}).json().get("facets", {}).get("genres", [])
    assert fac and not [g for g in fac if re.search(r"^(Action|Drama|Comedy|Crime|Animation|Family)\b|&|[{}\"]|\bid\b", g)], fac


def test_quick_scan_marks_emptied_folder_missing(admin):
    """Xoá hết video trong một thư mục phim -> quét nhanh phải đánh dấu file mất (trước đây chỉ quét đầy đủ mới thấy)."""
    import shutil
    src = next(p for p in sorted(os.listdir(f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop"))
               if any(f.endswith(".mkv") for f in os.listdir(f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/{p}")))
    d = f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/Ban Sao Thu (2013) {{tmdb-local-dupe1}}"
    os.makedirs(d, exist_ok=True)
    vid = next(f for f in os.listdir(f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/{src}") if f.endswith(".mkv"))
    shutil.copy(f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/{src}/{vid}", f"{d}/[Bản Sao Thử] {{1080p}} {{WEB-DL}}.mkv")

    def quick():
        assert admin.post("/api/admin/scan", {"mode": "quick"}).status_code == 200
        _wait(lambda: not admin.get("/api/admin/scan").json()["scan"].get("running"), 120)

    def status():
        import sqlite3
        c = sqlite3.connect(os.path.join(conftest.DATA, "hgvm.db"))
        return c.execute("SELECT status FROM files WHERE rel_path LIKE ?", ("%tmdb-local-dupe1%",)).fetchone()
    try:
        quick()
        assert status() == ("active",)
        os.remove(f"{d}/[Bản Sao Thử] {{1080p}} {{WEB-DL}}.mkv")
        os.utime(d, (time.time() + 5, time.time() + 5))  # mtime thư mục đổi như khi xoá trên NAS
        quick()
        assert status() == ("missing",)
        # xoá hẳn cả thư mục phim (file khác) -> quét nhanh cũng phải thấy
        d2 = f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/Ban Sao Hai (2014) {{tmdb-local-dupe2}}"
        os.makedirs(d2, exist_ok=True)
        shutil.copy(f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/{src}/{vid}", f"{d2}/[Bản Sao Hai] {{1080p}} {{WEB-DL}}.mkv")
        quick()
        import sqlite3
        c = sqlite3.connect(os.path.join(conftest.DATA, "hgvm.db"))
        q = lambda: c.execute("SELECT status FROM files WHERE rel_path LIKE ?", ("%tmdb-local-dupe2%",)).fetchone()
        assert q() == ("active",)
        shutil.rmtree(d2)
        quick()
        assert q() == ("missing",)
        # phim khác không bị ảnh hưởng
        assert c.execute("SELECT count(*) FROM files WHERE status='missing' AND rel_path NOT LIKE '%tmdb-local-dupe%'").fetchone()[0] == 0
    finally:
        shutil.rmtree(f"{conftest.MEDIA}/xpen240/Movies/Tong-Hop/Ban Sao Hai (2014) {{tmdb-local-dupe2}}", ignore_errors=True)
        shutil.rmtree(d, ignore_errors=True)


def test_requests_fulfill_notice_and_grouping(admin):
    # phim chưa có -> Chờ duyệt
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999901, "title": "Phim Chưa Có", "year": 2026}).status_code == 200
    # phim đã có trong thư viện (Inside Out 2 {tmdb-1022789}) -> tự chuyển "Đã có" + gắn phim
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 1022789, "title": "Inside Out 2", "year": 2024}).status_code == 200
    mine = {r["tmdb_id"]: r for r in admin.get("/api/requests").json()["items"]}
    assert mine[999999901]["status"] == "pending"
    assert mine[1022789]["status"] == "available" and mine[1022789]["title_id"]
    # thông báo trên trang chủ, đóng thì mất
    notices = admin.get("/api/home").json()["notices"]
    assert [n["title_id"] for n in notices] == [mine[1022789]["title_id"]]
    assert admin.post("/api/requests/seen", {"ids": [notices[0]["id"]]}).status_code == 200
    assert admin.get("/api/home").json()["notices"] == []
    # yêu cầu trùng bị chặn; trang quản trị gộp theo phim
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999901, "title": "Phim Chưa Có"}).status_code == 400
    groups = {g["tmdb_id"]: g for g in admin.get("/api/admin/requests").json()["items"]}
    g = groups[999999901]
    assert g["status"] == "pending" and g["count"] == 1 and len(g["ids"]) == 1
    # đổi trạng thái theo nhóm
    assert admin.patch(f"/api/admin/requests/{g['ids'][0]}", {"status": "rejected", "ids": g["ids"]}).status_code == 200
    assert {g["tmdb_id"]: g for g in admin.get("/api/admin/requests").json()["items"]}[999999901]["status"] == "rejected"


def test_hot_platforms(admin, monkeypatch):
    from app import catalog
    charts = {"rows": [
        {"key": "netflix-movie", "subtitle": "Tuần 2026-11-15", "ranked": True, "items": [
            {"kind": "movie", "tmdb_id": 1022789, "rank": 1, "platform": "Netflix", "title": "Inside Out 2", "year": 2024, "poster_path": None},
            {"kind": "movie", "tmdb_id": 999999902, "rank": 2, "platform": "Netflix", "title": "Phim Ngoài", "year": 2026, "poster_path": "/p.jpg"}]},
        {"key": "platforms", "items": [
            {"kind": "movie", "tmdb_id": 999999903, "rank": 1, "platform": "Disney+", "title": "Phim Disney", "year": 2026, "poster_path": None}]}]}
    user = {"id": 1, "is_kid": 0, "allowed_categories": None}
    monkeypatch.setattr(catalog.db, "get_setting", lambda k, d=None: charts if k == "platform_charts" else d)
    secs = catalog.hot_sections(user, *catalog._visible(user))
    assert [s["platform"] for s in secs] == ["Netflix", "Disney+"]
    mixed = catalog.hot_mixed(secs)
    assert [(c["platform"], c["rank"], bool(c.get("external"))) for c in mixed] == \
        [("Netflix", 1, False), ("Disney+", 1, True), ("Netflix", 2, True)]
    kid = {"id": 1, "is_kid": 1, "allowed_categories": None}
    assert all(not c.get("external") for s in catalog.hot_sections(kid, *catalog._visible(kid)) for c in s["items"])
    # API + trang chủ không còn hàng Netflix riêng
    assert admin.get("/api/hot").status_code == 200
    assert not [r for r in admin.get("/api/home").json()["rows"] if r["key"].startswith("chart-")]


def test_cloud_sources_match_and_fetch_job(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud, wishes
    # tách tên thư mục cloud
    assert cloud.parse_label("Squid Game (2021) [Trò Chơi Con Mực] {tmdb-93405}")[1:3] == (2021, 93405)
    names, year, tid, is_tv = cloud.parse_label("Hạ Cánh Nơi Anh - Crash Landing on You (2019) - 16")
    assert {"crash landing on you", "ha canh noi anh"} <= set(names) and year == 2019 and is_tv
    assert cloud.episode_key("Season 2/Show - E05 1080p.mkv") == "S02E05"
    assert cloud.episode_key("Show.S01E03.mkv") == "S01E03"
    # nguồn giả: 2 bản của cùng phim (1 khớp tên+năm, 1 khớp mã TMDB) + 1 phim khác năm
    root = tmp_path / "cloud"
    a = root / "LTTA_New" / "Phim Thu (2025)-Ban Viet"
    a.mkdir(parents=True)
    (a / "Phim.Thu.2025.2160p.REMUX.HEVC.mkv").write_bytes(b"x" * 300)
    b = root / "TV1K1" / "Movies" / "Hot" / "Phim Thu (2025) {tmdb-999999911}"
    b.mkdir(parents=True)
    (b / "Phim Thu 1080p WEB-DL x264 TM.mkv").write_bytes(b"x" * 200)
    (b / "Phim Thu.vi.srt").write_text("1")
    (root / "LTTA_New" / "Phim Thu (1990)").mkdir()
    for s in ("TV1K", "LTTA_2024", "LTTA_Meback"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    assert cloud.index_status()["count"] >= 3
    info = {"title_en": "Phim Thu", "year": 2025, "date": "2025-05-01", "primary": cloud.name_variants("Phim Thu"),
            "alts": set(), "genres": [], "countries": ["US"], "language": "en", "episodes": None}
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: info)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "test"})
    cands, _ = cloud.resolve("movie", 999999911)
    assert [c["source"] for c in cands] == ["TV1K1", "LTTA_New"]  # 1080p + thuyết minh + phụ đề Việt hơn REMUX 4K
    assert all(c["exact"] for c in cands) and "Phim Thu (1990)" not in [c["label"] for c in cands]
    # tự xử lý yêu cầu: khớp chính xác -> tạo việc tải bản tốt nhất, yêu cầu "Đã duyệt"
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999911, "title": "Phim Thu", "year": 2025}).status_code == 200
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "test"})
    cloud.resolve_pending()
    job = db.q1("SELECT * FROM fetch_jobs WHERE req_key='movie:999999911'")
    assert job and job["source"] == "TV1K1" and job["auto"] == 1 and job["dest_name"] == "Phim Thu (2025) {tmdb-999999911}"
    assert job["category"] == "Main" and len(json.loads(job["files"])) == 2
    g = {g["tmdb_id"]: g for g in admin.get("/api/admin/requests").json()["items"]}[999999911]
    assert g["status"] == "approved" and g["job"]["status"] == "queued" and len(g["candidates"]) == 2
    q = json.load(open(os.path.join(cloud.fetch_dir(), "queue.json")))
    assert [j["id"] for j in q["jobs"]] == [job["id"]]
    # không tạo trùng; quản trị huỷ được
    assert admin.post("/api/admin/fetch", {"kind": "movie", "tmdb_id": 999999911, "source": "LTTA_New",
                                           "rel": "Phim Thu (2025)-Ban Viet"}).status_code == 400
    assert admin.post("/api/admin/fetch", {"kind": "movie", "tmdb_id": 999999911, "source": "LTTA_New",
                                           "rel": "../../etc"}).status_code == 400
    # runner báo xong -> sync
    with open(os.path.join(cloud.fetch_dir(), "state.json"), "w") as f:
        json.dump({"jobs": {str(job["id"]): {"status": "done", "done": ["a", "b"], "bytes_done": 201}}}, f)
    assert cloud.sync_state() is True
    assert db.q1("SELECT status FROM fetch_jobs WHERE id=?", (job["id"],))["status"] == "done"
    assert admin.post(f"/api/admin/fetch/{job['id']}/cancel", {}).status_code == 409
    wishes.fulfill()  # phim chưa vào thư viện -> vẫn "Đã duyệt"
    assert {g["tmdb_id"]: g for g in admin.get("/api/admin/requests").json()["items"]}[999999911]["status"] == "approved"


def test_backlog_waits_for_member_requests(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud
    root = tmp_path / "cloud"
    for name in ("Phim Ton Dong (2011)", "Phim Thanh Vien (2012)"):
        d = root / "LTTA_2024" / "MOVIES" / name
        d.mkdir(parents=True)
        (d / "film 1080p WEB-DL x264.mkv").write_bytes(b"x" * 100)
    for s in ("TV1K", "TV1K1", "LTTA_Meback", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    titles = {999999921: ("Phim Ton Dong", 2011), 999999922: ("Phim Thanh Vien", 2012)}
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": titles[tid][0], "year": titles[tid][1], "date": "", "primary": cloud.name_variants(titles[tid][0]),
        "alts": set(), "genres": [], "countries": [], "language": "en", "episodes": None})
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "test"})
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET status='rejected' WHERE status='pending'")
    assert cloud.add_backlog([{"kind": "movie", "tmdb_id": 999999921, "title": "Phim Ton Dong", "year": 2011}], 1) == 1
    assert cloud.add_backlog([{"kind": "movie", "tmdb_id": 999999921, "title": "Phim Ton Dong", "year": 2011}], 1) == 0
    # tồn đọng không hiện ở trang yêu cầu của người dùng
    assert all(r["tmdb_id"] != 999999921 for r in admin.get("/api/requests").json()["items"])
    # có yêu cầu thành viên -> thành viên được tải trước, tồn đọng chờ
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999922, "title": "Phim Thanh Vien", "year": 2012}).status_code == 200
    cloud.resolve_pending()
    jobs = {j["tmdb_id"]: j for j in db.q("SELECT * FROM fetch_jobs WHERE tmdb_id IN (999999921, 999999922)")}
    assert set(jobs) == {999999922} and jobs[999999922]["backlog"] == 0
    # việc thành viên xong -> tới lượt tồn đọng
    db.x("UPDATE fetch_jobs SET status='done' WHERE tmdb_id=999999922")
    cloud.resolve_pending()
    j = db.q1("SELECT * FROM fetch_jobs WHERE tmdb_id=999999921")
    assert j and j["backlog"] == 1
    q = json.load(open(os.path.join(cloud.fetch_dir(), "queue.json")))
    assert [x["backlog"] for x in q["jobs"]] == [True]
    # quản trị: tab tồn đọng
    r = admin.get("/api/admin/requests?scope=backlog").json()
    assert [g["tmdb_id"] for g in r["items"]] == [999999921] and r["counts"]["backlog:approved"] == 1
    assert 999999921 not in [g["tmdb_id"] for g in admin.get("/api/admin/requests").json()["items"]]


def test_theatrical_category(admin):
    from app import db
    t = db.q1("SELECT id, tmdb_id FROM titles WHERE kind='movie' AND status='active' AND tmdb_id IS NOT NULL LIMIT 1")
    assert t
    today = time.strftime("%Y-%m-%d")
    old = db.get_setting("theatrical")
    db.set_setting("theatrical", {"updated": db.now(), "since": "2000-01-01", "items": [
        {"tmdb_id": t["tmdb_id"], "title": "Co San", "date": today, "country": "VN", "year": 2026, "poster_path": "/a.jpg", "popularity": 1},
        {"tmdb_id": 999999931, "title": "Chua Co", "date": today, "country": "VN", "year": 2026, "poster_path": "/b.jpg", "popularity": 1},
        {"tmdb_id": 999999932, "title": "Khong Poster", "date": today, "country": "VN", "year": 2026, "poster_path": None, "popularity": 1},
        {"tmdb_id": 999999933, "title": "Qua Cu", "date": "2001-01-01", "country": "VN", "year": 2001, "poster_path": "/c.jpg", "popularity": 1}]})
    try:
        r = admin.get("/api/theatrical").json()
        ids = [i.get("tmdb_id") for i in r["items"]]
        have = [i for i in r["items"] if not i.get("external")]
        ext = [i for i in r["items"] if i.get("external")]
        assert len(have) == 1 and have[0]["id"] == t["id"] and have[0]["release"] == today
        assert [i["tmdb_id"] for i in ext] == [999999931] and 999999933 not in ids
        cats = {c["slug"]: c for c in admin.get("/api/categories").json()["categories"]}
        if "chieu-rap" in cats:
            assert cats["chieu-rap"]["n"] == 2 and cats["chieu-rap"]["link"] == "/chieu-rap"
    finally:
        db.set_setting("theatrical", old or {})


def test_blocked_source_falls_back(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud
    root = tmp_path / "cloud"
    for src, rel in (("TV1K1", "Movies/Main/Phim Bi Chan (2013)"), ("LTTA_2024", "MOVIES/Phim Bi Chan (2013)")):
        d = root / src / rel
        d.mkdir(parents=True)
        (d / "film 1080p WEB-DL x264.mkv").write_bytes(b"x" * 100)
    for s in ("TV1K", "LTTA_Meback", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": "Phim Bi Chan", "year": 2013, "date": "", "primary": cloud.name_variants("Phim Bi Chan"),
        "alts": set(), "genres": [], "countries": [], "language": "en", "episodes": None})
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "test"})
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET status='rejected' WHERE status='pending'")
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999941, "title": "Phim Bi Chan", "year": 2013}).status_code == 200
    cloud.resolve_pending()
    j1 = db.q1("SELECT * FROM fetch_jobs WHERE tmdb_id=999999941")
    assert j1
    # runner báo lỗi chặn tải -> nguồn bị đánh dấu, tự tạo việc mới từ nguồn còn lại
    st = {"jobs": {str(j1["id"]): {"status": "error", "error": "Nguồn chặn tải (cannotDownloadFile): film 1080p WEB-DL x264.mkv (rclone mã 1)"}}}
    with open(os.path.join(cloud.fetch_dir(), "state.json"), "w") as f:
        json.dump(st, f)
    cloud.sync_state()
    assert f"{j1['source']}/{j1['rel']}" in cloud.blocked_sources()
    cloud.resolve_pending()
    jobs = db.q("SELECT * FROM fetch_jobs WHERE tmdb_id=999999941 ORDER BY id")
    assert len(jobs) == 2 and jobs[1]["status"] == "queued" and jobs[1]["source"] != j1["source"]
    r = [g for g in admin.get("/api/admin/requests").json()["items"] if g["tmdb_id"] == 999999941][0]
    assert any(c.get("blocked") for c in r["candidates"])
    os.remove(os.path.join(cloud.fetch_dir(), "state.json"))


def test_no_auto_unless_certain_reject_and_hold(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud
    root = tmp_path / "cloud"
    d = root / "LTTA_2024" / "MOVIES" / "Phim Trung Ten (2014)"
    d.mkdir(parents=True)
    (d / "film 1080p WEB-DL x264.mkv").write_bytes(b"x" * 100)
    for s in ("TV1K", "TV1K1", "LTTA_Meback", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": "Phim Trung Ten", "year": 2014, "date": "", "primary": cloud.name_variants("Phim Trung Ten"),
        "alts": set(), "genres": [], "countries": [], "language": "en", "episodes": None})
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    # TMDB có phim khác cùng tên cùng năm -> không tự tải, chờ xác nhận
    monkeypatch.setattr(cloud.tmdb, "search", lambda kind, q, year=None: [
        {"tmdb_id": 999999951, "title": "Phim Trung Ten", "original_title": "Phim Trung Ten", "year": 2014},
        {"tmdb_id": 999999952, "title": "Phim Trung Ten", "original_title": "Phim Trung Ten", "year": 2014}])
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET status='rejected' WHERE status='pending'")
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999951, "title": "Phim Trung Ten", "year": 2014}).status_code == 200
    cloud.resolve_pending()
    assert not db.q1("SELECT 1 FROM fetch_jobs WHERE tmdb_id=999999951")
    g = [g for g in admin.get("/api/admin/requests?status=pending").json()["items"] if g["tmdb_id"] == 999999951][0]
    c = g["candidates"][0]
    assert not c["exact"] and "cần xác nhận" in c["why"]
    # quản trị: nguồn này KHÔNG đúng -> mọi nguồn sai -> Xử lý sau
    r = admin.post("/api/admin/requests/reject-source", {"kind": "movie", "tmdb_id": 999999951, "source": c["source"], "rel": c["rel"]})
    assert r.status_code == 200 and r.json()["candidates"][0]["rejected"]
    held = admin.get("/api/admin/requests?status=hold").json()
    assert [x["tmdb_id"] for x in held["items"]] == [999999951] and held["counts"]["member:hold"] == 1
    assert 999999951 not in [x["tmdb_id"] for x in admin.get("/api/admin/requests?status=pending").json()["items"]]
    # chỉ mục cloud làm mới, không có nguồn mới -> vẫn Xử lý sau, không tải; kể cả khi tên giờ "chắc chắn"
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "test"})
    db.x("UPDATE requests SET resolved_at=resolved_at-10 WHERE tmdb_id=999999951")
    cloud.index_refresh()
    cloud.resolve_pending()
    assert db.q1("SELECT resolved_at FROM requests WHERE tmdb_id=999999951")["resolved_at"] >= cloud.index_status()["updated"]
    assert not db.q1("SELECT 1 FROM fetch_jobs WHERE tmdb_id=999999951")
    assert db.q1("SELECT hold FROM requests WHERE tmdb_id=999999951")["hold"] == 1
    # có nguồn mới -> quay lại hàng chờ và (chắc chắn) tự tải đúng nguồn mới, không phải nguồn đã bị loại
    d2 = root / "LTTA_New" / "Phim Trung Ten (2014) {tmdb-999999951}"
    d2.mkdir(parents=True)
    (d2 / "film 1080p WEB-DL x264.mkv").write_bytes(b"x" * 100)
    db.x("UPDATE requests SET resolved_at=resolved_at-10 WHERE tmdb_id=999999951")
    cloud.index_refresh()
    cloud.resolve_pending()
    j = db.q1("SELECT * FROM fetch_jobs WHERE tmdb_id=999999951")
    assert j and j["source"] == "LTTA_New" and db.q1("SELECT hold FROM requests WHERE tmdb_id=999999951")["hold"] == 0


def test_movie_fetch_picks_one_version():
    from app.library import cloud
    F = lambda *n: [{"rel": x, "size": 3_000_000_000 + i, "ep": None} for i, x in enumerate(n)]
    r = cloud.pick_movie_files(F("Film.1995.1080p.Bluray.x265-Long.Tieng.mkv", "Film.1995.1080p.Bluray.x265.mkv",
                                 "Film.1995.1080p.Bluray.x265.vi.srt", "info.json"))
    assert [x["rel"] for x in r] == ["Film.1995.1080p.Bluray.x265-Long.Tieng.mkv", "info.json"]
    r = cloud.pick_movie_files(F("Film.CD1.mkv", "Film.CD2.mkv", "Film.CD1.srt"))
    assert len(r) == 3  # phim chia phần: giữ đủ
    r = cloud.pick_movie_files(F("Twilight.Breaking.Dawn.Part.2.2012.2160p.mkv", "Twilight.Breaking.Dawn.Part.2.2012.1080p.mkv"))
    assert [x["rel"] for x in r] == ["Twilight.Breaking.Dawn.Part.2.2012.1080p.mkv"]


def test_vietnamese_required_for_auto_fetch(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud, viet
    root = tmp_path / "cloud"
    d = root / "LTTA_2024" / "MOVIES" / "Phim Khong Viet (2015)"
    d.mkdir(parents=True)
    (d / "film 1080p BluRay x264.mkv").write_bytes(b"x" * 100)
    (d / "film 1080p BluRay x264.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n" + "This is an English subtitle line. " * 40)
    for s in ("TV1K", "TV1K1", "LTTA_Meback", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": "Phim Khong Viet", "year": 2015, "date": "", "primary": cloud.name_variants("Phim Khong Viet"),
        "alts": set(), "genres": [], "countries": [], "language": "en", "episodes": None})
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: [])
    monkeypatch.setattr(viet, "ffprobe_streams", lambda p, timeout=90: [{"type": "audio", "lang": "eng", "title": ""},
                                                                        {"type": "format", "duration": 6000.0}])
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET status='rejected' WHERE status='pending'")
    assert admin.post("/api/requests", {"kind": "movie", "tmdb_id": 999999961, "title": "Phim Khong Viet", "year": 2015}).status_code == 200
    cloud.resolve_pending()
    # khớp chắc chắn nhưng phụ đề là tiếng Anh, file không có tiếng Việt -> không tự tải, chờ xác nhận
    assert not db.q1("SELECT 1 FROM fetch_jobs WHERE tmdb_id=999999961")
    g = [g for g in admin.get("/api/admin/requests?status=pending").json()["items"] if g["tmdb_id"] == 999999961][0]
    c = g["candidates"][0]
    assert c["exact"] and not c["vi"]["ok"] and c["vi_label"] == "KHÔNG có tiếng Việt"
    # phụ đề đổi thành tiếng Việt (nội dung) -> lần tìm sau tự tải
    (d / "film 1080p BluRay x264.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n" + "Đây là phụ đề tiếng Việt, chúng tôi đã dịch rất kỹ. " * 40)
    db.x("UPDATE requests SET resolved_at=NULL WHERE tmdb_id=999999961")
    cloud.resolve_pending()
    assert db.q1("SELECT 1 FROM fetch_jobs WHERE tmdb_id=999999961")
    # nhận diện nội dung phụ đề
    assert viet.text_is_vi("Xin chào, đây là phim hay nhất năm. " * 20) and viet.text_is_vi("Hello there my friend. " * 20) is False


def test_library_missing_vietnamese(admin):
    from app import db
    from app.library import viet
    db.x("UPDATE files SET vi_checked_at=NULL")
    while viet.audit():
        pass
    items = admin.get("/api/admin/novi").json()
    assert items["unchecked"] == 0
    for it in items["items"]:
        t = db.q1("SELECT vi_ok FROM titles WHERE id=?", (it["title_id"],))
        assert t["vi_ok"] == 0
    if items["items"]:
        it = items["items"][0]
        assert admin.post(f"/api/admin/novi/{it['title_id']}", {"ok": True, "note": "phim không lời"}).status_code == 200
        assert it["title_id"] not in [x["title_id"] for x in admin.get("/api/admin/novi").json()["items"]]
        assert it["title_id"] in [x["title_id"] for x in admin.get("/api/admin/novi?confirmed=1").json()["items"]]


def test_upgrade_sub_only_to_dubbed(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud
    t = db.q1("""SELECT t.id, t.tmdb_id, t.title_en, t.year FROM titles t JOIN files f ON f.title_id=t.id
                 WHERE t.kind='movie' AND t.status='active' AND t.tmdb_id IS NOT NULL LIMIT 1""")
    db.x("UPDATE files SET vi_audio=0, vi_sub=1, vi_checked_at=? WHERE title_id=?", (db.now(), t["id"]))
    db.x("UPDATE titles SET upg_checked_at=0 WHERE kind='movie'")
    db.x("UPDATE titles SET upg_checked_at=NULL WHERE id=?", (t["id"],))
    dur = db.q1("SELECT MAX(duration) FROM files WHERE title_id=?", (t["id"],))[0] or 0
    root = tmp_path / "cloud"
    d = root / "LTTA_2024" / "MOVIES" / f"Ban TM ({t['year']}) {{tmdb-{t['tmdb_id']}}}"
    d.mkdir(parents=True)
    (d / "Film.1080p.BluRay.x264.ViE.TM.mkv").write_bytes(b"x" * 100)
    for s in ("TV1K", "TV1K1", "LTTA_Meback", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": t["title_en"], "year": t["year"], "date": "", "primary": cloud.name_variants(t["title_en"] or "x"),
        "alts": set(), "genres": [], "countries": [], "language": "en", "episodes": None})
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET status='rejected' WHERE status='pending'")
    # thời lượng lệch -> không nâng cấp
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "t", "duration": dur + 1800})
    assert cloud.upgrade_step() is False
    assert "lệch" in db.q1("SELECT upg_note FROM titles WHERE id=?", (t["id"],))[0]
    # khớp -> tạo việc tải thay (nâng cấp)
    db.x("UPDATE titles SET upg_checked_at=NULL WHERE id=?", (t["id"],))
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": True, "audio": True, "sub": False, "how": "t", "duration": dur})
    assert cloud.upgrade_step() is True
    j = db.q1("SELECT * FROM fetch_jobs WHERE tmdb_id=? ORDER BY id DESC", (t["tmdb_id"],))
    assert j["upgrade"] == 1 and j["status"] == "queued" and j["source"] == "LTTA_2024"
    assert cloud.upgrade_stats()["active"] >= 1
    db.x("UPDATE fetch_jobs SET status='cancelled' WHERE id=?", (j["id"],))
    db.x("UPDATE files SET vi_checked_at=NULL WHERE title_id=?", (t["id"],))


def test_upgrade_no_vietnamese_first(admin, tmp_path, monkeypatch):
    from app import config, db
    from app.library import cloud
    rows = db.q("""SELECT t.id, t.tmdb_id, t.title_en, t.year FROM titles t WHERE t.kind='movie' AND t.status='active'
                   AND t.tmdb_id IS NOT NULL AND EXISTS (SELECT 1 FROM files f WHERE f.title_id=t.id AND f.status='active') LIMIT 2""")
    a, b = rows[0], rows[1]
    db.x("UPDATE titles SET upg_checked_at=0 WHERE kind='movie'")
    db.x("UPDATE titles SET upg_checked_at=NULL, countries='[]', original_title='X' WHERE id IN (?,?)", (a["id"], b["id"]))
    db.x("UPDATE files SET vi_audio=0, vi_sub=1, vi_checked_at=? WHERE title_id=?", (db.now(), a["id"]))  # chỉ phụ đề
    db.x("UPDATE files SET vi_audio=0, vi_sub=0, vi_checked_at=? WHERE title_id=?", (db.now(), b["id"]))  # không có gì
    root = tmp_path / "cloud"
    for t in (a, b):
        d = root / "LTTA_2024" / "MOVIES" / f"Ban ({t['year']}) {{tmdb-{t['tmdb_id']}}}"
        d.mkdir(parents=True)
        (d / "Film.1080p.BluRay.x264.mkv").write_bytes(b"x" * 100)
    for s in ("TV1K", "TV1K1", "LTTA_Meback", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": "x", "year": 2000, "date": "", "primary": set(), "alts": set(), "genres": [], "countries": [],
        "language": "en", "episodes": None})
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    # bản trên cloud chỉ có phụ đề Việt: phim KHÔNG có tiếng Việt được tải thay (ưu tiên trước), phim chỉ có phụ đề thì không
    durs = {r[0]: r[1] for r in db.q("SELECT title_id, MAX(duration) FROM files WHERE title_id IN (?,?) GROUP BY title_id", (a["id"], b["id"]))}
    monkeypatch.setattr(cloud, "vi_check", lambda *x: {"ok": True, "audio": False, "sub": True, "how": "t", "duration": durs[b["id"]]})
    assert cloud.upgrade_step() is True
    j = db.q1("SELECT * FROM fetch_jobs WHERE status='queued' ORDER BY id DESC")
    assert j["tmdb_id"] == b["tmdb_id"] and j["upgrade"] == 2
    db.x("UPDATE fetch_jobs SET status='cancelled' WHERE id=?", (j["id"],))
    assert cloud.upgrade_step() is False and not db.q1("SELECT 1 FROM fetch_jobs WHERE status='queued'")
    db.x("UPDATE files SET vi_checked_at=NULL WHERE title_id IN (?,?)", (a["id"], b["id"]))


def test_backlog_quota_and_interleave(admin, monkeypatch):
    from app import config, db
    from app.library import cloud
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET resolved_at=? WHERE backlog=0 AND status='pending'", (db.now(),))
    monkeypatch.setattr(config.settings, "backlog_gb_day", 10)
    now = db.now()

    def job(status, total, done, upgrade=0):
        return db.x("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,source,rel,category,dest_name,files,status,files_done,
                       bytes_total,bytes_done,backlog,upgrade,created_at,updated_at)
                       VALUES('movie:1','movie',1,'S','r','c','d','[]',?,0,?,?,1,?,?,?)""",
                    (status, total, done, upgrade, now, now)).lastrowid
    # việc lỗi (nguồn bị khoá, không chép được gì) không ăn vào hạn mức GB/ngày
    ids = [job("error", 20e9, 0)]
    assert cloud.backlog_room() is True
    ids.append(job("done", 11e9, 11e9))
    assert cloud.backlog_room() is False
    db.x("DELETE FROM fetch_jobs WHERE id=?", (ids.pop(),))
    # xen kẽ: sau 2 việc tồn đọng liên tiếp tới lượt nâng cấp tiếng Việt; bên không tìm được thì nhường lượt
    calls = []
    monkeypatch.setattr(cloud, "upgrade_step", lambda: calls.append("upg") or False)
    monkeypatch.setattr(cloud, "backlog_step", lambda: calls.append("bl") or False)
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    monkeypatch.setattr(db, "get_setting", lambda k, *a: {"updated": now} if k == "cloud_sources" else None)
    db.x("UPDATE fetch_jobs SET status='cancelled' WHERE id=?", (ids[0],))
    ids.append(job("done", 0, 0, upgrade=0))
    assert cloud.backlog_room(), db.q("SELECT id,status,backlog FROM fetch_jobs WHERE status IN ('queued','copying','importing')")
    cloud.resolve_pending()
    assert calls == ["upg", "bl"]
    calls.clear()
    ids.append(job("done", 0, 0, upgrade=2))
    cloud.resolve_pending()
    assert calls == ["bl", "upg"]
    db.x(f"DELETE FROM fetch_jobs WHERE id IN ({','.join('?' * len(ids))})", ids)


def test_quota_pause_and_resume(admin, monkeypatch):
    import time as _t
    from app import config, db
    from app.library import cloud
    monkeypatch.setattr(config.settings, "backlog_gb_day", 10)
    db.set_setting("cloud_quota", {})
    now = db.now()
    jid = db.x("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,source,rel,category,dest_name,files,status,bytes_total,bytes_done,
                  backlog,created_at,updated_at) VALUES('movie:777001','movie',777001,'TV1K1','r','c','d','[]','error',5e9,0,0,?,?)""",
               (now, now)).lastrowid
    rid = db.x("""INSERT INTO requests(user_id,kind,tmdb_id,title,status,created_at,updated_at,resolved_at)
                  VALUES(1,'movie',777001,'Q','approved',?,?,?)""", (now, now, now)).lastrowid
    j = db.q1("SELECT * FROM fetch_jobs WHERE id=?", (jid,))

    class SyncThread:
        def __init__(self, target, args=(), **kw):
            self.f, self.a = target, args

        def start(self):
            self.f(*self.a)
    monkeypatch.setattr(cloud.threading, "Thread", SyncThread)
    db.set_setting("cloud_blocked", {})
    err = "Nguồn chặn tải (downloadQuotaExceeded): a.mkv (rclone mã 1)"
    # file đối chứng của nguồn vẫn đọc được -> lỗi RIÊNG file (chỉ cho xem/không cho tải): chặn file 1 ngày, nguồn chạy tiếp
    monkeypatch.setattr(cloud, "source_alive", lambda *a, **k: True)
    assert cloud._on_job_error(j, err)
    assert not cloud.quota_paused()
    b1 = cloud.blocked_sources()["TV1K1/r"]
    assert 86000 < b1["until"] - _t.time() <= 86400 and "chỉ cho xem" in db.q1("SELECT error FROM fetch_jobs WHERE id=?", (jid,))[0]
    assert db.q1("SELECT status, resolved_at FROM requests WHERE id=?", (rid,))[:] == ("pending", None)
    cloud._on_job_error(j, err)  # bị lại -> chặn 7 ngày
    assert cloud.blocked_sources()["TV1K1/r"]["until"] - _t.time() > 6 * 86400
    # file đối chứng cũng lỗi -> cả nguồn hết quota: tạm dừng nguồn 1 giờ
    db.set_setting("cloud_blocked", {})
    monkeypatch.setattr(cloud, "source_alive", lambda *a, **k: False)
    assert cloud._on_job_error(j, err)
    p = cloud.quota_paused()["TV1K1"]
    assert 3500 < p["until"] - _t.time() <= 3600
    assert "tự tải lại" in db.q1("SELECT error FROM fetch_jobs WHERE id=?", (jid,))[0]
    assert cloud.classify_unreadable("TV1K1", "x", "y")[0] == "source" and cloud.quota_state()["TV1K1"]["n"] == 1
    # lặp lại -> dừng lâu gấp đôi; tải xong một việc -> đặt lại
    assert cloud.quota_pause("TV1K1", "x") - _t.time() > 7100
    cloud.quota_reset("TV1K1")
    assert cloud.quota_state()["TV1K1"]["n"] == 0
    # hết thời gian dừng -> yêu cầu đã tìm trong lúc dừng được dò lại
    st = cloud.quota_state()
    st["TV1K1"]["until"] = _t.time() - 5
    db.set_setting("cloud_quota", st)
    assert not cloud.quota_paused() and cloud.quota_last_resume() > now - 10
    # hạn mức GB tồn đọng: báo giờ tự chạy lại
    b = db.x("""INSERT INTO fetch_jobs(req_key,kind,tmdb_id,source,rel,category,dest_name,files,status,bytes_total,backlog,
                created_at,updated_at) VALUES('movie:2','movie',2,'S','r','c','d','[]','done',11e9,1,?,?)""", (now, now)).lastrowid
    q = cloud.backlog_quota()
    assert q["left"] == 0 and q["resume_at"] == now + 86400
    db.x("DELETE FROM fetch_jobs WHERE id IN (?,?)", (jid, b))
    db.x("DELETE FROM requests WHERE id=?", (rid,))
    db.set_setting("cloud_quota", {})
    db.set_setting("cloud_blocked", {})


def test_admin_code_hidden_from_outsiders(admin, server):
    import json as _json
    import os as _os
    import requests as _rq
    root = _os.path.join(_os.path.dirname(__file__), "..", "web", "dist")
    prot = _json.load(open(_os.path.join(root, "protected.json")))
    assert prot
    path = "/" + prot[0]
    # code trang quản trị: người chưa đăng nhập / quản trị viên ở ngoài mạng nhà -> 404 như file không tồn tại
    assert _rq.get(server + path).status_code == 404
    assert admin.get(path, headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 404
    r = admin.get(path)
    assert r.status_code == 200 and "/api/admin/" in r.text and r.headers["cache-control"] == "private, no-store"
    assert _rq.get(server + "/protected.json").status_code == 404
    # file công khai không chứa code quản trị
    pub = open(_os.path.join(root, "assets", "app.js"), encoding="utf-8").read()
    assert "hgvm-import-runner" not in pub and "/api/admin/requests" not in pub
    # HSTS chỉ khi qua HTTPS; healthz không lộ chi tiết cho người ngoài
    assert "strict-transport-security" in _rq.get(server + "/", headers={"X-Forwarded-Proto": "https"}).headers
    assert "strict-transport-security" not in _rq.get(server + "/").headers
    assert _rq.get(server + "/healthz", headers={"X-Forwarded-For": "8.8.8.8"}).json() == {"ok": True}
    assert "sessions" in _rq.get(server + "/healthz").json()


def test_trusted_proxy_by_name(monkeypatch):
    from app import config, security
    monkeypatch.setattr(config.settings, "trusted_proxies", [])
    monkeypatch.setattr(config.settings, "trusted_proxy_hosts", ["localhost"])
    monkeypatch.setitem(security._proxy_cache, "at", 0.0)
    assert security.client_ip("127.0.0.1", {"x-forwarded-for": "8.8.8.8"}) == "8.8.8.8"
    # container khác cùng mạng docker không được giả IP
    assert security.client_ip("172.18.0.9", {"x-forwarded-for": "192.168.88.5"}) == "172.18.0.9"
    monkeypatch.setitem(security._proxy_cache, "at", 0.0)


def test_well_known(server):
    import requests as _rq
    r = _rq.get(server + "/.well-known/assetlinks.json")
    assert r.status_code == 200 and r.json() == [] and r.headers["content-type"].startswith("application/json")
    assert _rq.get(server + "/.well-known/other").status_code == 404


def test_discover_explore(admin, monkeypatch):
    from app import db, explore
    from app.library import discover
    dune = db.q1("SELECT tmdb_id FROM titles WHERE kind='movie' AND tmdb_id IS NOT NULL LIMIT 1")["tmdb_id"]
    gmap = {28: ["Hành Động"], 18: ["Chính Kịch"]}
    vi = [
        {"id": 990001, "title": "Phim Khám Phá Một", "original_title": "Explore One", "original_language": "en", "genre_ids": [28],
         "release_date": "2020-05-01", "poster_path": "/a.jpg", "popularity": 50, "vote_average": 7.5, "vote_count": 500, "overview": "ov"},
        {"id": 990002, "name": "你好", "original_name": "你好", "original_language": "zh", "genre_ids": [18], "origin_country": ["CN"],
         "first_air_date": "2019-01-01", "poster_path": "/b.jpg", "popularity": 30},
        {"id": 990003, "title": "Người Lớn", "original_title": "X", "adult": True, "poster_path": "/c.jpg"},
        {"id": 990004, "title": "Không Poster", "original_title": "Y", "poster_path": None},
        {"id": 990005, "title": "Softcore", "original_title": "Z", "softcore": True, "poster_path": "/d.jpg"},
        {"id": dune, "title": "Đã Có", "original_title": "Owned", "release_date": "2024-01-01", "poster_path": "/e.jpg", "popularity": 999},
    ]
    en = {990002: {"id": 990002, "name": "Hello Drama", "overview": "english ov"}}
    assert discover._save("movie", [r for r in vi if r["id"] != 990002], {}, gmap) == 2
    assert discover._save("tv", [vi[1]], en, gmap) == 1
    r = db.q1("SELECT * FROM discover WHERE tmdb_id=990002")
    assert r["title_vi"] == "Hello Drama" and r["title_en"] == "Hello Drama" and r["overview"] == "english ov"
    assert json.loads(r["genres"]) == ["Chính Kịch"]
    # nguồn cloud: phim lẻ khớp theo mã, phim bộ khớp theo tên tiếng Anh + năm
    now = db.now()
    a = db.x("INSERT INTO cloud_items(source,rel,kind,year,tmdb_id,label,seen_at) VALUES('T','x/a','movie',2020,990001,'a',?)", (now,)).lastrowid
    b = db.x("INSERT INTO cloud_items(source,rel,kind,year,tmdb_id,label,seen_at) VALUES('T','x/b',NULL,2019,NULL,'b',?)", (now,)).lastrowid
    db.x("INSERT INTO cloud_names(item_id,name) VALUES(?,?)", (b, "hello drama"))
    discover.match_sources()
    assert {x["tmdb_id"]: x["src"] for x in db.q("SELECT tmdb_id, src FROM discover WHERE tmdb_id>=990001")} == {990001: 2, 990002: 1}
    try:
        res = admin.get("/api/explore?facets=1").json()
        ids = {i["tmdb_id"] for i in res["items"]}
        assert ids == {990001, 990002}, ids  # phim đã có trong thư viện không hiện
        assert "Hành Động" in res["facets"]["genres"]
        assert [i["tmdb_id"] for i in admin.get("/api/explore?kind=tv&lang=zh").json()["items"]] == [990002]
        assert admin.get("/api/explore?genre=Phim Hành Động").json()["total"] == 1
        # trang chi tiết: phim đã có -> chuyển sang trang phim; chưa có -> thông tin + trạng thái nguồn
        assert admin.get(f"/api/explore/movie/{dune}").json()["title_id"]
        d = admin.get("/api/explore/movie/990001").json()
        assert d["name"] == "Phim Khám Phá Một" and d["source"] is True and d["request"]["mine"] is None
        assert admin.get("/api/explore/movie/abc").status_code == 404
        r = admin.post("/api/requests", {"kind": "movie", "tmdb_id": 990001, "title": d["name"], "year": 2020})
        assert r.status_code == 200, r.text
        assert admin.get("/api/explore/movie/990001").json()["request"]["mine"]["status"] == "pending"
        assert next(i for i in admin.get("/api/explore").json()["items"] if i["tmdb_id"] == 990001)["requested"]
        # tìm kiếm: phim chưa có nằm ở mục riêng
        s = admin.get("/api/search?q=hello drama").json()
        assert [i["tmdb_id"] for i in s["external"]] == [990002]
        # trang chủ: hàng Khám phá thêm (chỉ phim có nguồn)
        row = next(r for r in admin.get("/api/home").json()["rows"] if r["key"] == "explore")
        assert {i["tmdb_id"] for i in row["items"]} == {990001, 990002}
        # quản trị ẩn phim
        assert admin.post("/api/admin/discover/hide", {"kind": "tv", "tmdb_id": 990002}).status_code == 200
        assert admin.get("/api/explore/tv/990002").status_code == 404
        # tài khoản trẻ em / giới hạn danh mục không thấy phim chưa có
        kid = {"id": 999, "is_kid": 1, "allowed_categories": None}
        assert explore.search_external(kid, "phim kham pha") == [] and explore.home_row(kid) is None
        assert admin.get("/api/admin/discover").json()["count"] >= 3
    finally:
        db.x("DELETE FROM requests WHERE tmdb_id=990001")
        db.x("DELETE FROM cloud_items WHERE id IN (?,?)", (a, b))
        db.x("DELETE FROM discover")


def test_quota_burst_pauses_source(admin, monkeypatch):
    """Nhiều file khác nhau của cùng nguồn bị từ chối trong 2 giờ -> tạm dừng cả nguồn, không khoá oan từng file
    (đọc thử file đối chứng có thể "được" nhờ bộ nhớ đệm); lỗi chép lạ -> chặn tạm để không thử lại liên tục."""
    from app import db
    from app.library import cloud
    db.set_setting("cloud_blocked", {})
    db.set_setting("cloud_quota", {})
    monkeypatch.setattr(cloud, "source_alive", lambda *a, **k: True)
    q = "downloadQuotaExceeded"
    assert cloud.classify_unreadable("SRC", "a", q)[0] == "file"
    assert cloud.classify_unreadable("SRC", "b", q)[0] == "file"
    assert cloud.classify_unreadable("SRC", "c", q)[0] == "source"
    assert "SRC" in cloud.quota_paused()
    assert cloud.classify_unreadable("OTHER", "x", q)[0] == "file"  # nguồn khác không bị ảnh hưởng
    # lỗi chép không rõ lý do -> chặn tạm 6 giờ, không tính là một lần bị chặn
    job = {"id": 0, "source": "SRC2", "rel": "m", "req_key": "movie:1"}
    assert cloud._on_job_error(job, "Chép lỗi 3 lần: m.mkv (rclone mã 1)") is False
    bl = cloud.blocked_sources()["SRC2/m"]
    assert bl["n"] == 0 and bl["until"] - time.time() > 5 * 3600
    db.set_setting("cloud_blocked", {})
    db.set_setting("cloud_quota", {})


def test_runner_empty_round_does_not_wait_other_import(tmp_path, monkeypatch):
    """Lượt chép mà mọi việc đều lỗi (hết quota) -> kết thúc ngay, không chờ lượt nhập phim khác (cron) chạy xong."""
    import importlib.util
    import types
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location("import_runner_t", os.path.join(root, "tools", "import_runner.py"))
    ir = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ir)
    a = types.SimpleNamespace(data=str(tmp_path / "imp"), download_root=str(tmp_path / "dl"), ignore_other_runs=False)
    f = ir.Fetcher(types.SimpleNamespace(proc=None, status={}), a)
    f.phase = "copying"
    f.jobs = {"7": {"status": "error", "error": "hết quota"}}
    f.round = [{"id": "7", "files": []}]
    f.rotation = ["7"]
    monkeypatch.setattr(f, "other_import", lambda: True)  # cron đang chạy
    f._step_copy({})
    assert f.phase == "idle" and f.round == [] and f.message is None


def test_subtitle_ads_removed():
    from app.stream.subs import clean_vtt
    src = ("WEBVTT\n\n00:00.000 --> 00:16.000\n<i>TV1K hân hạnh\nmang đến bạn bộ phim này!</i>\n\n"
           "00:20.000 --> 00:22.000\nHow?\nCác bạn đang xem phim tại LTTAgo.org\n\n"
           "00:30.000 --> 00:32.000\nEm nói đúng, Lois. TV đúng là ác quỷ.\n\n"
           "00:40.000 --> 00:42.000\nBiên dịch: Stannis\n:: phudeviet.org::\n\n"
           "00:50.000 --> 00:52.000\nRất hân hạnh được gặp anh.\n")
    out = clean_vtt(src)
    assert "TV1K" not in out and "mang đến" not in out and "LTTAgo" not in out and "Stannis" not in out
    assert "How?" in out and "Lois. TV" in out and "Rất hân hạnh" in out
    assert out.count("-->") == 3


def test_user_stats(admin):
    from app import db
    from app.stream.api import device_name
    assert device_name("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/158.0 Mobile Safari/537.36") == "Điện thoại Android · Chrome"
    assert device_name("HGVM TV · XGIMI ELFIN (XGIMI XK03H)") == "TV XGIMI ELFIN (XGIMI XK03H)"
    uid = db.q1("SELECT id FROM users WHERE username='vuminh'")[0]
    tid = db.q1("SELECT id FROM titles LIMIT 1")[0]
    now = db.now()
    db.x("INSERT INTO plays(user_id,title_id,started_at,ended_at,ip,remote,mode,watch_sec,pos_start,pos_end,device,client) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
         (uid, tid, now - 4000, now - 100, "1.2.3.4", 1, "remux", 3600, 0, 3600, "Điện thoại Android · Chrome", "web"))
    db.x("INSERT INTO plays(user_id,title_id,started_at,ended_at,ip,remote,mode) VALUES(?,?,?,?,?,?,?)",
         (uid, tid, now - 9000, now - 8400, "192.168.88.5", 0, "remux"))
    r = admin.get(f"/api/admin/users/{uid}/stats?days=7")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["total"]["n"] >= 2 and d["total"]["sec"] >= 4200 and d["total"]["remote_sec"] >= 3600
    assert any(x["device"] == "Điện thoại Android · Chrome" for x in d["devices"])
    assert d["top"][0]["id"] == tid and len(d["heat"]) == 7 and len(d["heat"][0]) == 24
    assert any(h["approx"] for h in d["history"])
    u = admin.get("/api/admin/users").json()["users"]
    assert any(x["watch_30d"] >= 4200 for x in u)


def test_stream_limit_counts_tv_and_logs_error(admin):
    from app import db
    uid = db.q1("SELECT id FROM users WHERE username='vuminh'")[0]
    t = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    lim = db.q1("SELECT max_streams FROM users WHERE id=?", (uid,))[0]
    now = db.now()
    ids = [db.x("""INSERT INTO plays(user_id,title_id,started_at,last_seen,ip,remote,mode,client,device)
                   VALUES(?,?,?,?,?,?,?,?,?)""", (uid, t["id"], now, now, "192.168.88.80", 0, "tv-remux", "tv", "TV XGIMI")).lastrowid
           for _ in range(lim)]
    try:
        r = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS})
        assert r.status_code == 429, r.text
        assert "TV XGIMI" in r.json()["error"] and f"{lim}/{lim}" in r.json()["error"]
        d = r.json()
        assert d["code"] == "stream_limit" and d["limit"] == lim and len(d["streams"]) == lim
        assert d["streams"][0]["device"] == "TV XGIMI" and d["streams"][0]["client"] == "tv"
        # thành viên chọn thoát 1 thiết bị TV -> đánh dấu yêu cầu dừng, luồng đó không còn tính -> phát được
        assert admin.get("/api/streams").json()["streams"]
        assert admin.post(f"/api/streams/{ids[0]}/stop", {}).status_code == 200
        assert db.q1("SELECT stop_req FROM plays WHERE id=?", (ids[0],))[0]
        r2 = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS})
        assert r2.status_code == 200, r2.text
        # luồng web bị thiết bị khác đẩy ra -> ping nhận 410 kèm lý do
        web_pid = db.q1("SELECT id FROM plays WHERE user_id=? AND client='web' AND ended_at IS NULL ORDER BY id DESC", (uid,))[0]
        assert admin.post(f"/api/streams/{web_pid}/stop", {}).status_code == 200
        p = admin.post(f"/api/stream/{r2.json()['sid']}/ping", {"pos": 1})
        assert p.status_code == 410 and "thiết bị khác" in p.json()["error"]
        db.x("UPDATE plays SET stop_req=NULL WHERE id=?", (ids[0],))
        e = admin.get("/api/admin/errors?kind=limit").json()["errors"]
        assert e and e[0]["user_id"] == uid and e[0]["source"] == "web"
        # luồng TV đã ngừng báo về (> 75 giây) thì không còn tính
        db.x(f"UPDATE plays SET last_seen=? WHERE id IN ({','.join('?' * len(ids))})", (now - 300, *ids))
        r = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS})
        assert r.status_code == 200, r.text
        admin.post(f"/api/stream/{r.json()['sid']}/stop", {})
    finally:
        db.x(f"UPDATE plays SET ended_at=? WHERE id IN ({','.join('?' * len(ids))})", (now, *ids))


def test_error_reports(admin):
    assert admin.post("/api/errors", {"kind": "report"}).status_code == 400
    r = admin.post("/api/errors", {"kind": "report", "message": "Phụ đề sai, lệch hoặc thiếu", "note": "lệch 2 giây từ phút 10",
                                   "detail": {"pos": 600}, "caps": {"app": True}})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    for _ in range(2):
        admin.post("/api/errors", {"kind": "js", "message": "TypeError: x is undefined 123"})
    errs = admin.get("/api/admin/errors").json()
    js = [e for e in errs["errors"] if e["kind"] == "js" and "TypeError" in e["message"]]
    assert len(js) == 1 and js[0]["count"] == 2
    rep = next(e for e in errs["errors"] if e["id"] == rid)
    assert rep["note"] == "lệch 2 giây từ phút 10" and rep["device"].endswith("App")
    n = admin.get("/api/admin/errors/count").json()["new"]
    assert admin.patch(f"/api/admin/errors/{rid}", {"status": "fixed", "admin_note": "đã sửa phụ đề"}).status_code == 200
    assert admin.get("/api/admin/errors/count").json()["new"] == n - 1
    assert admin.get("/api/admin/errors?status=fixed").json()["errors"][0]["admin_note"] == "đã sửa phụ đề"
    assert admin.post("/api/admin/users/defaults", {"default_max_streams": 3}).status_code == 200
    assert admin.get("/api/admin/users").json()["default_max_streams"] == 3
    assert admin.post("/api/admin/users/defaults", {"default_max_streams": 0}).status_code == 400


def test_audio_track_title_ads_removed():
    from app.stream import api as sapi
    assert sapi._clean_track_title("Lồng Tiếng Việt Chuẩn | @JenkaStudioVN - NetHD.ORG") == "Lồng Tiếng Việt Chuẩn"
    assert sapi._clean_track_title("Thuyết Minh - TV1K.NET") == "Thuyết Minh"
    assert sapi._clean_track_title("Dolby Digital 5.1") == "Dolby Digital 5.1"
    assert sapi._audio_label({"lang": "vie", "title": "LTTAgo.org", "channels": 2}) == "Tiếng Việt"


def test_sub_labels_no_duplicates():
    from app.stream import api as sapi
    subs = [{"kind": "file", "lang": "vi"}, {"kind": "emb", "lang": "eng", "title": "English"},
            {"kind": "emb", "lang": "eng", "title": "English"}, {"kind": "emb", "lang": "vie", "title": "Thuyết minh | TV1K.NET"}]
    labels = [x["label"] for x in sapi._sub_list(subs)]
    assert labels[1] == "English · nhúng" and labels[2] == "English · nhúng (2)"
    assert "TV1K" not in labels[3] and len(set(labels)) == 4


def test_profiles_switch_pin_kid_and_shared_limit(admin, server):
    """Hồ sơ trong tài khoản: tiến độ/danh sách riêng, PIN, hồ sơ trẻ em, giới hạn thiết bị tính chung cả tài khoản."""
    from app import db
    inv = admin.post("/api/admin/invites", {"role": "user", "days": 3}).json()
    fam = Client(server)
    assert fam.post("/api/auth/register", {"code": inv["code"], "username": "giadinh", "password": "matkhau-gia-dinh"}).status_code == 200
    assert fam.get("/api/profiles").json()["profiles"][0]["is_main"]
    me = fam.get("/api/auth/me").json()["user"]
    assert me["profiles_count"] == 1 and not me["need_profile"]
    r = fam.post("/api/profiles", {"name": "Bé", "is_kid": True})
    assert r.status_code == 200, r.text
    kid_id = r.json()["id"]
    mom_id = fam.post("/api/profiles", {"name": "Mẹ", "pin": "1234"}).json()["id"]
    assert fam.post("/api/profiles", {"name": "x", "pin": "12a"}).status_code == 400
    # hồ sơ phụ không đăng nhập được (không có mật khẩu)
    uname = db.q1("SELECT username FROM users WHERE id=?", (kid_id,))[0]
    assert Client(server).post("/api/auth/login", {"username": uname, "password": "!"}).status_code == 401
    # đăng nhập lại: nhiều hồ sơ -> hỏi "Ai đang xem?"
    c2 = Client(server)
    lr = c2.post("/api/auth/login", {"username": "giadinh", "password": "matkhau-gia-dinh"}).json()
    assert lr["user"]["need_profile"] and lr["user"]["profiles_count"] == 3
    # PIN
    assert c2.post("/api/profiles/switch", {"id": mom_id}).status_code == 403
    assert c2.post("/api/profiles/switch", {"id": mom_id, "pin": "0000"}).json()["code"] == "pin"
    assert c2.post("/api/profiles/switch", {"id": mom_id, "pin": "1234"}).status_code == 200
    me = c2.get("/api/auth/me").json()["user"]
    assert me["id"] == mom_id and me["display_name"] == "Mẹ" and not me["need_profile"] and me["username"] == "giadinh"
    # danh sách riêng theo hồ sơ
    dune = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    assert c2.post(f"/api/watchlist/{dune['id']}").status_code == 200
    assert any(i["id"] == dune["id"] for i in c2.get("/api/watchlist").json()["items"])
    assert not any(i["id"] == dune["id"] for i in fam.get("/api/watchlist").json()["items"])
    # hồ sơ trẻ em: chỉ danh mục an toàn cho trẻ, không quản lý hồ sơ
    assert c2.post("/api/profiles/switch", {"id": kid_id}).status_code == 200
    names = {i["name"] for i in c2.get("/api/titles?size=96").json()["items"]}
    assert names == {"Những Mảnh Ghép Cảm Xúc 2", "Hành Tinh Của Chúng Ta"}, names
    assert c2.post("/api/play", {"title_id": dune["id"], "caps": CAPS}).status_code == 404
    assert c2.post("/api/profiles", {"name": "Lén"}).status_code == 403
    assert c2.patch(f"/api/profiles/{mom_id}", {"pin": ""}).status_code == 403
    # bé thoát ra hồ sơ có PIN phải nhập PIN; hồ sơ chính không PIN thì vào được
    assert c2.post("/api/profiles/switch", {"id": mom_id}).status_code == 403
    assert c2.post("/api/profiles/switch", {"id": me["account_id"]}).status_code == 200
    # giới hạn danh mục của tài khoản áp cho mọi hồ sơ
    acct = me["account_id"]
    cat = db.q1("SELECT id FROM categories WHERE kid_safe=0 AND id IN (SELECT category_id FROM titles) LIMIT 1")[0]
    admin.patch(f"/api/admin/users/{acct}", {"allowed_categories": [cat]})
    c2.post("/api/profiles/switch", {"id": mom_id, "pin": "1234"})
    cats = {r[0] for r in db.q("SELECT DISTINCT category_id FROM titles")}
    seen = {db.q1("SELECT category_id FROM titles WHERE id=?", (i["id"],))[0] for i in c2.get("/api/titles?size=96").json()["items"]}
    assert seen <= {cat} and len(cats) > 1
    admin.patch(f"/api/admin/users/{acct}", {"allowed_categories": None})
    # giới hạn thiết bị: luồng của hồ sơ khác trong cùng tài khoản tính chung
    admin.patch(f"/api/admin/users/{acct}", {"max_streams": 1})
    now = db.now()
    pid = db.x("""INSERT INTO plays(user_id,title_id,started_at,last_seen,ip,remote,mode,client,device)
                  VALUES(?,?,?,?,?,?,?,?,?)""", (kid_id, dune["id"], now, now, "192.168.40.80", 0, "tv-remux", "tv", "TV XGIMI")).lastrowid
    try:
        r = c2.post("/api/play", {"title_id": dune["id"], "caps": CAPS})
        assert r.status_code == 429 and r.json()["code"] == "stream_limit", r.text
    finally:
        db.x("UPDATE plays SET ended_at=? WHERE id=?", (now, pid))
    # admin chỉ thấy tài khoản, kèm danh sách hồ sơ
    users = admin.get("/api/admin/users").json()["users"]
    u = next(u for u in users if u["username"] == "giadinh")
    assert {p["name"] for p in u["profiles"]} == {"Bé", "Mẹ"} and not any("~" in x["username"] for x in users)
    # xoá hồ sơ đang dùng -> phiên quay về hồ sơ chính, phải chọn lại
    assert fam.delete(f"/api/profiles/{mom_id}").status_code == 200
    me = c2.get("/api/auth/me").json()["user"]
    assert me["id"] == acct and me["need_profile"]
    # đổi mật khẩu từ hồ sơ phụ = đổi mật khẩu tài khoản
    c2.post("/api/profiles/switch", {"id": kid_id})
    assert c2.post("/api/auth/password", {"old_password": "matkhau-gia-dinh", "new_password": "matkhau-moi-123"}).status_code == 200
    assert Client(server).post("/api/auth/login", {"username": "giadinh", "password": "matkhau-moi-123"}).status_code == 200


def test_backup_create_restore_and_telegram_settings(admin):
    from app import db
    r = admin.post("/api/admin/backups")
    assert r.status_code == 200, r.text
    name = r.json()["name"]
    items = admin.get("/api/admin/backups").json()["items"]
    assert items[0]["name"] == name and items[0]["label"] == "thu-cong"
    assert admin.get(f"/api/admin/backups/{name}").content[:2] == b"\x1f\x8b"
    assert admin.get("/api/admin/backups/..%2Fhgvm.db").status_code in (400, 404)
    db.set_setting("restore_probe", "after")
    assert admin.post("/api/admin/backups/restore", {"name": name}).status_code == 400  # thiếu xác nhận
    r = admin.post("/api/admin/backups/restore", {"name": name, "confirm": "KHOI PHUC"})
    assert r.status_code == 200, r.text
    assert db.get_setting("restore_probe") is None
    assert any(b["label"] == "truoc-khoi-phuc" for b in admin.get("/api/admin/backups").json()["items"])
    assert admin.get("/api/auth/me").status_code == 200  # vẫn đăng nhập
    # Telegram: lưu cấu hình, kiểm tra định dạng, bật/tắt loại thông báo
    assert admin.post("/api/admin/telegram", {"token": "sai"}).status_code == 400
    assert admin.post("/api/admin/telegram", {"token": "123456789:" + "A" * 35, "chat": "987654321"}).status_code == 200
    t = admin.get("/api/admin/telegram").json()
    assert t["configured"] and t["chat"] == "987654321" and "token" not in t
    admin.post("/api/admin/telegram", {"events": {"requests": True, "nas": False}})
    ev = {e["key"]: e["on"] for e in admin.get("/api/admin/telegram").json()["events"]}
    assert ev["requests"] and not ev["nas"] and ev["login"]
    admin.post("/api/admin/telegram", {"clear": True, "chat": ""})
    assert not admin.get("/api/admin/telegram").json()["configured"]


def test_home_layout_collections_and_notifications(admin):
    from app import db
    dune = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    bo = title_by_name(admin, "Bố Già")
    r = admin.post("/api/admin/home/collections", {"title": "Cả nhà cùng xem", "title_ids": [bo["id"], dune["id"], "../x"]})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    cfg = admin.get("/api/admin/home").json()
    col = next(c for c in cfg["collections"] if c["id"] == cid)
    assert [i["id"] for i in col["items"]] == [bo["id"], dune["id"]]
    keys = [x["key"] for x in cfg["rows"]]
    assert f"col-{cid}" in keys
    home = [x["key"] for x in admin.get("/api/home").json()["rows"]]
    assert f"col-{cid}" in home
    # ẩn "phim lẻ mới", đưa bộ sưu tập lên đầu
    order = [f"col-{cid}"] + [k for k in keys if k != f"col-{cid}"]
    assert admin.post("/api/admin/home/layout", {"order": order, "hidden": ["new-movies"]}).status_code == 200
    home = [x["key"] for x in admin.get("/api/home").json()["rows"]]
    assert home[0] == f"col-{cid}" and "new-movies" not in home
    admin.post("/api/admin/home/layout", {"order": [], "hidden": []})
    assert admin.delete(f"/api/admin/home/collections/{cid}").status_code == 200
    assert f"col-{cid}" not in [x["key"] for x in admin.get("/api/home").json()["rows"]]
    # thông báo: tập mới của phim trong danh sách
    tv = title_by_name(admin, "Hạ Cánh Nơi Anh")
    admin.post(f"/api/watchlist/{tv['id']}")
    me = admin.get("/api/auth/me").json()["user"]
    db.x("UPDATE episodes SET added_at=? WHERE title_id=?", (db.now(), tv["id"]))
    db.x("UPDATE users SET notif_seen_at=? WHERE id=?", (db.now() - 60, me["id"]))
    n = admin.get("/api/notifications").json()
    assert n["unread"] >= 1 and any(i["title_id"] == tv["id"] and "tập mới" in i["text"].lower() for i in n["items"])
    admin.post("/api/notifications/seen")
    assert admin.get("/api/notifications").json()["unread"] == 0
    admin.delete(f"/api/watchlist/{tv['id']}")


def test_trickplay_sprite(admin):
    t = title_by_name(admin, "Dune: Hành Tinh Cát – Phần Hai")
    info = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS}).json()
    h = {"X-Tok": info["token"]}
    m = None
    for _ in range(120):
        r = admin.get(f"/api/stream/{info['sid']}/trick", headers=h)
        if r.status_code == 200:
            m = r.json()
            break
        assert r.status_code == 202, r.text
        time.sleep(0.5)
    assert m and not m.get("none"), m
    assert m["count"] >= 5 and m["interval"] >= 10 and m["cols"] == 10
    img = admin.get(f"/api/stream/{info['sid']}/trick.jpg", headers=h)
    assert img.status_code == 200 and img.content[:3] == b"\xff\xd8\xff"
    assert admin.get(f"/api/stream/{info['sid']}/trick.jpg").status_code == 403  # thiếu token
    admin.post(f"/api/stream/{info['sid']}/stop", {"pos": 1})


def test_admin_revoke_member_session(admin, server):
    """Quản trị gỡ 1 thiết bị đang đăng nhập (vd. điện thoại bị mất): phiên đó hết hiệu lực, phiên khác vẫn dùng được."""
    import requests as _rq
    from conftest import Client
    other = Client(server)
    other.s.headers["User-Agent"] = "HGVM App phone · Test X1 · tunnel"
    r = other.post("/api/auth/login", {"username": "vuminh", "password": "matkhau-rat-manh"})
    assert r.status_code == 200, r.text
    assert other.get("/api/auth/me").status_code == 200
    uid = admin.get("/api/auth/me").json()["user"]["id"]
    st = admin.get(f"/api/admin/users/{uid}/stats").json()
    phone = [s for s in st["sessions"] if s["kind"] == "phone"]
    assert phone and phone[0]["device"] == "Điện thoại Test X1"
    assert admin.delete(f"/api/admin/users/{uid}/sessions/{phone[0]['id']}").status_code == 200
    assert other.get("/api/auth/me").status_code == 401
    assert admin.get("/api/auth/me").status_code == 200
    assert admin.delete(f"/api/admin/users/{uid}/sessions/khongcophien").status_code == 404
    assert _rq.delete(server + f"/api/admin/users/{uid}/sessions/{phone[0]['id']}", headers={"X-HGVM": "1"}).status_code in (401, 403)


def test_backlog_dup_size_auto_pick(admin, tmp_path, monkeypatch):
    """Tồn đọng có ≥ 2 nguồn cùng tên + năm: tự tải 1 trong các bản trùng dung lượng (bỏ bản 4K khác dung lượng),
    kể cả khi TMDB còn phim khác cùng tên/năm và chưa có tiếng Việt. Mọi bản khác dung lượng -> vẫn chờ quản trị."""
    from app import config, db
    from app.library import cloud
    root = tmp_path / "cloud"
    films = {999999931: ("Phim Trung Dung Luong", 2005, [100, 100, 900]),
             999999932: ("Phim Lech Dung Luong", 2006, [100, 200])}
    places = [("LTTA_2024", "MOVIES"), ("LTTA_Meback", "LTTA ME BACKUP/MOVIES"), ("LTTA_Meback", "LTTA 4K [Back Up]/4K MOVIES x 265")]
    for tid, (name, year, sizes) in films.items():
        for (src, sub), size in zip(places, sizes):
            d = root / src / sub / f"{name} ({year})"
            d.mkdir(parents=True)
            fn = "film 2160p BluRay x265.mkv" if size == 900 else "film 1080p BluRay x264.mkv"
            (d / fn).write_bytes(b"x" * size)
    for s in ("TV1K", "TV1K1", "LTTA_New"):
        (root / s / "x").mkdir(parents=True)
    monkeypatch.setattr(config.settings, "cloud_root", str(root))
    cloud.index_refresh()
    monkeypatch.setattr(cloud, "tmdb_info", lambda kind, tid: {
        "title_en": films[tid][0], "year": films[tid][1], "date": "", "primary": cloud.name_variants(films[tid][0]),
        "alts": set(), "genres": [], "countries": [], "language": "en", "episodes": None})
    monkeypatch.setattr(cloud.tmdb, "enabled", lambda: True)
    monkeypatch.setattr(cloud, "name_clash", lambda *a: ["Phim khác 2005"])   # TMDB còn phim khác cùng tên/năm
    monkeypatch.setattr(cloud, "vi_check", lambda *a: {"ok": False, "audio": False, "sub": False, "how": "không có"})
    db.x("UPDATE fetch_jobs SET status='done' WHERE status IN ('queued','copying','importing')")
    db.x("UPDATE requests SET status='rejected' WHERE status='pending'")
    for tid, (name, year, _) in films.items():
        assert cloud.add_backlog([{"kind": "movie", "tmdb_id": tid, "title": name, "year": year}], 1) == 1
    for _ in range(3):
        cloud.resolve_pending()
    jobs = {j["tmdb_id"]: j for j in db.q("SELECT * FROM fetch_jobs WHERE tmdb_id IN (999999931, 999999932)")}
    assert set(jobs) == {999999931}
    assert "4K" not in jobs[999999931]["rel"] and jobs[999999931]["backlog"] == 1
    r = db.q1("SELECT status FROM requests WHERE tmdb_id=999999932")
    assert r["status"] == "pending"
