"""AIOStreams: kiểm tra với một instance AIOStreams GIẢ (fixture, không có dữ liệu thật/khoá debrid).

Instance giả phục vụ đúng giao thức HTTP của Stremio addon dưới một đường dẫn cấu hình bí mật
(/stremio/<uuid>/<config>/manifest.json) để kiểm tra: giữ đường dẫn cấu hình, không lộ URL ra trình duyệt,
phim lẻ, tập phim, nguồn cần header, phụ đề kèm nguồn + phụ đề rời (resource subtitles), không có nguồn, timeout,
chuyển hướng sang host khác, nguồn không hỗ trợ (torrent/YouTube/externalUrl/mạng nội bộ).
"""
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import DATA, MEDIA
from test_api import CAPS, fetch_all, probe_bytes, title_by_name

SECRET = "eyJkZWJyaWQiOiJTRUNSRVQtS0VZLTEyMyJ9"  # phần cấu hình (giả) – không được lộ ra bất kỳ phản hồi nào
PREFIX = f"/stremio/0f3c9a1e-uuid/{SECRET}"
VIDEO = os.path.join(MEDIA, "xpen240/Movies/Tong-Hop/part-02/Bo Gia (2021) {tmdb-vn-ab12c}/[Bố Già] {1080p} {WEB-DL}.mp4")
IMDB = {"Dune: Hành Tinh Cát – Phần Hai": "tt15239678", "Hạ Cánh Nơi Anh": "tt10850932", "Bố Già": "tt0000003",
        "Những Mảnh Ghép Cảm Xúc 2": "tt0000004", "Hành Tinh Của Chúng Ta": "tt0000005"}
SRT = "1\n00:00:01,000 --> 00:00:04,000\nXin chào từ phụ đề kèm nguồn\n\n2\n00:00:05,000 --> 00:00:08,000\nwww.quangcao-phim.com\n"
VTT = "WEBVTT\n\n00:00:02.000 --> 00:00:05.000\nHello from addon subtitles\n"


class Fake:
    seen = []  # (path, headers) mọi request tới instance giả

    def __init__(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, code, body=b"", ctype="application/json", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, o):
                self._send(200, json.dumps(o).encode())

            def _file(self, path):
                size = os.path.getsize(path)
                a, b = 0, size - 1
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    s, _, e = rng[6:].partition("-")
                    a = int(s or 0)
                    b = int(e) if e else size - 1
                with open(path, "rb") as fh:
                    fh.seek(a)
                    data = fh.read(b - a + 1)
                code = 206 if rng else 200
                self._send(code, data, "video/mp4", {"Accept-Ranges": "bytes", **({"Content-Range": f"bytes {a}-{b}/{size}"} if rng else {})})

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                fake.seen.append((self.path, dict(self.headers)))
                p, b = self.path, fake.base
                if p == PREFIX + "/manifest.json":
                    return self._json(fake.manifest)
                if p.startswith(PREFIX + "/stream/movie/tt15239678.json"):
                    return self._json({"streams": [
                        {"name": "[RD+] AIO 1080p", "description": "Dune.Part.Two.2024.1080p.mp4\n💾 5 MB",
                         "url": f"{b}/files/video.mp4?sig=abc%2B123&exp=99",
                         "behaviorHints": {"filename": "Dune.Part.Two.2024.1080p.mp4", "videoSize": 5143203, "videoHash": "8e245d9679d31e12",
                                           "bingeGroup": "aio|1080p"},
                         "subtitles": [{"id": "s-vi", "url": f"{b}/files/sub.srt", "lang": "vie"}]},
                        {"name": "[TB] Cần header", "description": "Nguồn có proxyHeaders",
                         "url": f"{b}/files/protected.mp4?token=t1",
                         "behaviorHints": {"proxyHeaders": {"request": {"X-Test-Key": "khoa-nguon", "Host": "evil", "Bad\nKey": "x"}},
                                           "notWebReady": True}},
                        {"name": "Torrent", "infoHash": "0123456789abcdef0123456789abcdef01234567", "fileIdx": 0},
                        {"name": "YouTube", "ytId": "dQw4w9WgXcQ"},
                        {"name": "Trang ngoài", "externalUrl": "https://example.org/watch"},
                        {"name": "Mạng nội bộ", "url": "http://192.168.1.5:8080/x.mp4"},
                    ]})
                if p.startswith(PREFIX + "/stream/series/tt10850932:1:1.json"):
                    return self._json({"streams": [{"name": "Tập 1", "description": "CLOY S01E01", "url": f"{b}/files/video.mp4?ep=1"}]})
                if p.startswith(PREFIX + "/stream/movie/tt0000003.json"):
                    return self._json({"streams": []})
                if p.startswith(PREFIX + "/stream/movie/tt0000004.json"):
                    time.sleep(5)  # > HGVM_AIO_TIMEOUT=3
                    return self._json({"streams": []})
                if p.startswith(PREFIX + "/stream/movie/tt0000005.json"):  # chuyển hướng sang host khác -> phải bị chặn
                    return self._send(302, b"", extra={"Location": b.replace("127.0.0.1", "localhost") + "/elsewhere.json"})
                if p.startswith(PREFIX + "/subtitles/"):
                    return self._json({"subtitles": [{"id": "os-en", "url": f"{b}/files/sub2.vtt", "lang": "eng"}]})
                if p.startswith("/files/video.mp4"):
                    return self._file(VIDEO)
                if p.startswith("/files/protected.mp4"):
                    if self.headers.get("X-Test-Key") != "khoa-nguon":
                        return self._send(403, b"forbidden", "text/plain")
                    return self._file(VIDEO)
                if p == "/files/sub.srt":
                    return self._send(200, SRT.encode(), "text/plain")
                if p == "/files/sub2.vtt":
                    return self._send(200, VTT.encode(), "text/vtt")
                return self._send(404, b'{"err":"not found"}')

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.manifest = {"id": "com.aiostreams.fake", "name": "AIOStreams (giả)", "version": "2.0.0", "description": "fixture",
                         "types": ["movie", "series"], "catalogs": [],
                         "resources": [{"name": "stream", "types": ["movie", "series"], "idPrefixes": ["tt"]},
                                       {"name": "subtitles", "types": ["movie"], "idPrefixes": ["tt"]}]}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def url(self):
        return self.base + PREFIX + "/manifest.json"


@pytest.fixture(scope="module")
def fake(admin):
    f = Fake()
    con = sqlite3.connect(os.path.join(DATA, "hgvm.db"), timeout=10)
    items = admin.get("/api/titles?size=96").json()["items"]
    for name, iid in IMDB.items():
        tid = next(i["id"] for i in items if i["name"] == name)
        con.execute("UPDATE titles SET imdb_id=? WHERE id=?", (iid, tid))
    # mặc định nguồn AIOStreams chỉ để tải về thư viện; các test phát thử cần bật cờ ẩn aio_allow_play
    con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('aio_allow_play','true')")
    con.commit()
    con.close()
    yield f
    con = sqlite3.connect(os.path.join(DATA, "hgvm.db"), timeout=10)
    con.execute("DELETE FROM settings WHERE key='aio_allow_play'")
    con.commit()
    con.close()
    admin.post("/api/admin/aio", {"clear": True, "enabled": False})
    f.srv.shutdown()


def no_secret(r):
    assert SECRET not in r.text and PREFIX not in r.text, r.text


def streams(c, title, episode=None):
    t = title_by_name(c, title)
    q = f"/api/aio/streams?title_id={t['id']}" + (f"&episode_id={episode}" if episode else "")
    r = c.get(q)
    no_secret(r)
    return t, r


def test_admin_config_and_connection_check(admin, fake):
    assert admin.get("/api/aio/status").json()["enabled"] is False
    r = admin.post("/api/admin/aio", {"url": fake.base + "/khong-phai-manifest"})
    assert r.status_code == 400 and "manifest.json" in r.text
    r = admin.post("/api/admin/aio/test", {"url": fake.url})  # kiểm tra trước khi lưu
    d = r.json()
    no_secret(r)
    assert d["ok"] and d["manifest"]["stream"] and d["manifest"]["subtitles"] and not d["warnings"]
    st = next(x for x in d["manifest"]["resources"] if x["name"] == "stream")
    assert st["types"] == ["movie", "series"] and st["idPrefixes"] == ["tt"]
    r = admin.post("/api/admin/aio", {"url": fake.url, "enabled": True, "mode": "direct"})
    assert r.status_code == 200, r.text
    no_secret(r)
    v = r.json()
    assert v["enabled"] and v["configured"] and v["url_masked"].endswith("/…/manifest.json") and v["mode"] == "direct"
    no_secret(admin.get("/api/admin/aio"))
    assert admin.post("/api/admin/aio/test", {}).json()["ok"]  # URL đã lưu
    assert admin.get("/api/aio/status").json()["enabled"] is True
    # manifest được gọi đúng đường dẫn cấu hình
    assert any(p == PREFIX + "/manifest.json" for p, _ in fake.seen)
    # nhật ký quản trị không chứa URL
    con = sqlite3.connect(os.path.join(DATA, "hgvm.db"))
    rows = [r[0] or "" for r in con.execute("SELECT detail FROM audit WHERE action='aio_settings'")]
    con.close()
    assert rows and all(SECRET not in x for x in rows)


def test_movie_sources_order_and_kinds(admin, fake):
    _, r = streams(admin, "Dune: Hành Tinh Cát – Phần Hai")
    d = r.json()
    assert d["state"] == "ok" and d["type"] == "movie" and d["video_id"] == "tt15239678"
    s = d["streams"]
    assert [x["name"] for x in s] == ["[RD+] AIO 1080p", "[TB] Cần header", "Torrent", "YouTube", "Trang ngoài", "Mạng nội bộ"]
    assert [x["kind"] for x in s] == ["http", "http", "torrent", "youtube", "external", "blocked"]
    assert s[0]["playable"] and s[0]["direct"] and s[0]["size"] == 5143203 and s[0]["subs"] == 1
    assert s[1]["playable"] and s[1]["needs_headers"] and not s[1]["direct"]
    assert all(not x["playable"] and x["reason"] for x in s[2:])
    assert "url" not in s[0] and "video.mp4" not in r.text  # URL nguồn chỉ nằm ở máy chủ
    for x in s[2:]:
        r = admin.post("/api/play", {"aio": x["id"], "caps": CAPS})
        assert r.status_code == 415 and r.json()["code"] == "unsupported", r.text


def test_direct_play_blocked_by_default(admin, fake):
    _, r = streams(admin, "Dune: Hành Tinh Cát – Phần Hai")
    sid = r.json()["streams"][0]["id"]
    con = sqlite3.connect(os.path.join(DATA, "hgvm.db"), timeout=10)
    con.execute("DELETE FROM settings WHERE key='aio_allow_play'")
    con.commit()
    try:
        assert admin.get("/api/aio/status").json()["play"] is False
        r = admin.post("/api/play", {"aio": sid, "caps": CAPS})
        assert r.status_code == 403 and r.json()["code"] == "aio_download_only", r.text
    finally:
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('aio_allow_play','true')")
        con.commit()
        con.close()
    assert admin.get("/api/aio/status").json()["play"] is True


def test_episode_direct_play_and_resume(admin, fake):
    tv = title_by_name(admin, "Hạ Cánh Nơi Anh")
    ep = admin.get(f"/api/titles/{tv['id']}").json()["seasons"][0]["episodes"][0]
    _, r = streams(admin, "Hạ Cánh Nơi Anh", ep["id"])
    d = r.json()
    assert d["state"] == "ok" and d["type"] == "series" and d["video_id"] == "tt10850932:1:1"
    assert any("/stream/series/tt10850932:1:1.json" in p for p, _ in fake.seen)
    tok = d["streams"][0]["id"]
    # trang http (LAN, không mã hoá) -> phát thẳng URL nguồn, query string giữ nguyên
    r = admin.post("/api/play", {"aio": tok, "caps": dict(CAPS, secure=False)})
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["direct"] and info["url"] == fake.base + "/files/video.mp4?ep=1" and info["episode"]["id"] == ep["id"]
    assert admin.get("/api/streams").json()  # lượt phát thẳng tính vào giới hạn thiết bị
    r = admin.post("/api/aio/progress", {"play_id": info["play_id"], "pos": 33, "duration": 75})
    assert r.status_code == 200, r.text
    cw = next(r for r in admin.get("/api/home").json()["rows"] if r["key"] == "continue")
    it = next(i for i in cw["items"] if i["id"] == tv["id"])
    assert it["resume"]["episode_id"] == ep["id"] and round(it["resume"]["position"]) == 33, it
    admin.post("/api/aio/progress", {"play_id": info["play_id"], "pos": 34, "duration": 75, "ended": True})
    # người khác không dùng được mã nguồn của mình
    assert admin.post("/api/aio/progress", {"play_id": 999999, "pos": 1}).status_code == 404


def test_https_page_http_source_goes_through_server_with_subtitles(admin, fake):
    t, r = streams(admin, "Dune: Hành Tinh Cát – Phần Hai")
    s = r.json()["streams"][0]
    fake.seen.clear()
    r = admin.post("/api/play", {"aio": s["id"], "caps": CAPS})  # trang HTTPS + nguồn http -> qua máy chủ (tránh mixed content)
    assert r.status_code == 200, r.text
    no_secret(r)
    info = r.json()
    assert not info["direct"] and info["mode"] == "remux" and info["codecs"].startswith("avc1") and info["key"]
    assert "video.mp4" not in r.text
    assert any(p == "/files/video.mp4?sig=abc%2B123&exp=99" for p, _ in fake.seen)  # query string nguồn giữ nguyên
    # phụ đề addon gọi đúng resource subtitles kèm videoHash/videoSize/filename
    sp = next(p for p, _ in fake.seen if p.startswith(PREFIX + "/subtitles/"))
    assert sp.startswith(PREFIX + "/subtitles/movie/tt15239678/") and "videoHash=8e245d9679d31e12" in sp
    assert "videoSize=5143203" in sp and "filename=Dune.Part.Two.2024.1080p.mp4" in sp
    labels = [x["label"] for x in info["subs"]]
    assert labels[0].startswith("Tiếng Việt") and "kèm nguồn" in labels[0] and "AIOStreams" in labels[1]
    assert info["subs"][0]["default"]
    h = {"X-Tok": info["token"]}
    v0 = admin.get(f"/api/stream/{info['sid']}/subs/0", headers=h)
    assert v0.status_code == 200 and v0.text.startswith("WEBVTT") and "Xin chào từ phụ đề kèm nguồn" in v0.text
    assert "quangcao" not in v0.text  # lọc quảng cáo như phụ đề trong thư viện
    v1 = admin.get(f"/api/stream/{info['sid']}/subs/1", headers=h)
    assert v1.status_code == 200 and "Hello from addon subtitles" in v1.text
    # phụ đề cho chế độ phát thẳng: chỉ fetch() cùng trang
    d = admin.get(f"/api/aio/{s['id']}/subs/1", headers={"Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"})
    assert d.status_code == 200 and "Hello from addon" in d.text
    assert admin.get(f"/api/aio/{s['id']}/subs/1", headers={"Sec-Fetch-Mode": "navigate"}).status_code == 403
    data = fetch_all(admin, info)
    meta, errs = probe_bytes(data)
    assert float(meta["format"]["duration"]) > 70 and "error" not in errs.lower(), errs
    admin.post(f"/api/stream/{info['sid']}/stop", {"pos": 20})
    assert round(admin.get(f"/api/titles/{t['id']}").json()["progress"]["position"]) == 20


def test_source_with_proxy_headers(admin, fake):
    _, r = streams(admin, "Dune: Hành Tinh Cát – Phần Hai")
    s = r.json()["streams"][1]
    fake.seen.clear()
    r = admin.post("/api/play", {"aio": s["id"], "caps": dict(CAPS, secure=False)})  # dù trang http vẫn không phát thẳng được
    assert r.status_code == 200, r.text
    assert not r.json()["direct"] and "header" in r.json()["reason"]
    admin.post(f"/api/stream/{r.json()['sid']}/stop", {})
    r = admin.post("/api/play", {"aio": s["id"], "caps": CAPS})
    assert r.status_code == 200, r.text
    info = r.json()
    hits = [(p, h) for p, h in fake.seen if p.startswith("/files/protected.mp4")]
    assert hits and all(h.get("X-Test-Key") == "khoa-nguon" for _, h in hits)
    assert all(h.get("Host", "").startswith("127.0.0.1") for _, h in hits)  # header Host lạ bị bỏ
    # header chỉ dùng cho đúng nguồn đó: các request khác tới instance không mang header này
    assert all("X-Test-Key" not in h for p, h in fake.seen if not p.startswith("/files/protected.mp4"))
    data = fetch_all(admin, info)
    meta, _ = probe_bytes(data)
    assert {x["codec_type"] for x in meta["streams"]} >= {"video", "audio"}
    admin.post(f"/api/stream/{info['sid']}/stop", {})


def test_no_source_no_id_timeout_redirect(admin, fake):
    _, r = streams(admin, "Bố Già")
    assert r.status_code == 200 and r.json()["state"] == "none", r.text
    tvb = title_by_name(admin, "Bản Tin Mật")  # không có mã IMDb, addon chỉ nhận tt…
    ep = admin.get(f"/api/titles/{tvb['id']}").json()["seasons"][0]["episodes"][0]
    _, r = streams(admin, "Bản Tin Mật", ep["id"])
    assert r.json()["state"] == "no_id", r.text
    t0 = time.time()
    _, r = streams(admin, "Những Mảnh Ghép Cảm Xúc 2")
    assert r.json()["state"] == "timeout" and time.time() - t0 < 8, r.text
    _, r = streams(admin, "Hành Tinh Của Chúng Ta")
    d = r.json()
    assert d["state"] == "upstream" and "chuyển hướng" in d["message"], r.text
    assert not any(p == "/elsewhere.json" for p, _ in fake.seen)
    # AIOStreams lỗi không ảnh hưởng nguồn trong thư viện
    t = title_by_name(admin, "Bố Già")
    info = admin.post("/api/play", {"title_id": t["id"], "caps": CAPS}).json()
    assert info["sid"] and fetch_all(admin, info, max_segments=3)
    admin.post(f"/api/stream/{info['sid']}/stop", {})


def test_upstream_down_and_disabled(admin, fake):
    fake.manifest["resources"] = [{"name": "stream", "types": ["movie"], "idPrefixes": ["kitsu:"]}]
    d = admin.post("/api/admin/aio/test", {}).json()
    assert d["ok"] and d["warnings"]
    _, r = streams(admin, "Dune: Hành Tinh Cát – Phần Hai")  # manifest được đọc lại -> không nhận mã tt
    assert r.json()["state"] == "no_id"
    bad = admin.post("/api/admin/aio/test", {"url": fake.base + "/stremio/x/y/manifest.json"}).json()
    assert not bad["ok"] and bad["state"] == "upstream" and SECRET not in json.dumps(bad)
    admin.post("/api/admin/aio", {"enabled": False})
    assert admin.get("/api/aio/status").json()["enabled"] is False
    assert streams(admin, "Bố Già")[1].status_code == 404
    # thư viện vẫn chạy bình thường
    assert admin.get(f"/api/titles/{title_by_name(admin, 'Bố Già')['id']}").status_code == 200
