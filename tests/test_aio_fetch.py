"""AIOStreams chỉ để TẢI về thư viện: chấm điểm/chọn bản hợp gia đình + dịch vụ host tải bằng curl / ghép HLS bằng ffmpeg.
Chỉ dùng máy chủ giả cục bộ + thư mục tạm (không mạng ngoài, không NAS)."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ROOT

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import import_runner  # noqa: E402
from app.library import aio_fetch  # noqa: E402


def pub(name, desc, kind="http"):
    return {"id": "x", "name": name, "description": desc, "kind": kind}


def feat(name, desc, fn="", url="https://cdn.example/x.mkv", size=None, kind="http"):
    p = pub(name, desc, kind)
    f = aio_fetch.features(p, {"filename": fn, "url": url, "size": size})
    return f, aio_fetch.score(f, "movie", p)


def test_features_and_score():
    # debrid sẵn sàng, 1080p, có phụ đề Việt
    f, (s1, why) = feat("TB⚡ 1080p", "Coraline.2009.1080p.BluRay.x264\n⚡Ready (TB)\n🗣️ 🇬🇧\n📝 🇬🇧 🇻🇳",
                        fn="Coraline.2009.1080p.BluRay.x264.mkv", size=9e9)
    assert why is None and f["res"] == 1080 and f["ready"] and f["vi_sub"] and not f["vi_audio"]
    # kkphim HLS thuyết minh
    f, (s2, why) = feat("yastream 📺 Live", "Cô Bé Coraline | Thuyết Minh 2009-kkphim", url="https://kk.example/a/index.m3u8")
    assert why is None and f["hls"] and f["vi_audio"] and f["kk"]
    assert s2 > s1  # thuyết minh xếp trước phụ đề
    # không có tiếng Việt, 4K remux nặng
    f, (s3, _) = feat("TB 4K", "Coraline.2009.2160p.REMUX\n⚡Ready (TB)", fn="Coraline.2009.2160p.UHD.BluRay.REMUX.mkv", size=30e9)
    assert s3 < s1
    # bị loại
    assert feat("TB", "x\n❌ Not Ready (TB)", fn="a.1080p.mkv")[1][1].startswith("Chưa có sẵn")
    assert "ISO" in feat("TB", "x", fn="Coraline.2009.iso")[1][1]
    assert "3D" in feat("TB", "x", fn="Coraline.2009.3D.HSBS.1080p.mkv")[1][1]
    assert "nặng" in feat("TB", "x", fn="a.1080p.mkv", size=60e9)[1][1]
    assert feat("TB", "x", fn="a.zip")[1][1].startswith("Định dạng")
    assert feat("Torrent", "x", kind="torrent")[1][0] is None


def test_vi_tier_beats_quality_and_system_fit():
    # Vietsub 480p vẫn trước bản 1080p H.264 không tiếng Việt; thuyết minh trước Vietsub
    _, (tm, _) = feat("HD", "x ⏎ 🗣️ 🇻🇳", fn="Film.2009.720p.WEB-DL.x265.10bit.mkv")
    _, (sub, _) = feat("SD", "x", fn="Film.2009.480p.DVDRip.Vietsub.mkv")
    _, (none, _) = feat("FHD", "🎞️ AVC\n⚡Ready (TB)", fn="Film.2009.1080p.WEB-DL.x264.AAC.mkv", size=4e9)
    assert tm > sub > none
    # cùng bậc: H.264 SDR > HEVC 10-bit HDR > AV1
    _, (h264, _) = feat("FHD", "🎥 WEB-DL 🎞️ AVC\n🎧 AAC", fn="F.2009.1080p.WEB-DL.x264.mkv", size=5e9)
    _, (hevc, _) = feat("FHD", "🎥 BluRay 📺 10bit | HDR 🎞️ HEVC", fn="F.2009.1080p.BluRay.x265.mkv", size=5e9)
    _, (av1, _) = feat("FHD", "🎞️ AV1 🎧 OPUS", fn="F.2009.1080p.AV1.mkv", size=5e9)
    assert h264 > hevc > av1
    # Dolby Vision thuần bị loại, DV kèm HDR10 thì giữ
    assert "Dolby Vision" in feat("4K", "🎥 WEB-DL 📺 DV", fn="F.2009.2160p.WEB-DL.DoVi.mp4")[1][1]
    assert feat("4K", "📺 HDR10 | DV 🎞️ HEVC", fn="F.2009.2160p.mkv")[1][1] is None
    # "LT" (Lithuania) / "La Vie" không bị nhận nhầm là tiếng Việt
    f, _ = feat("FHD", "🗣️ 🇱🇹 / 🇬🇧📝 🇱🇹", fn="Mulan.1998.BDRip.1080p.LT.EN.LTSubs.mkv")
    assert not f["vi_audio"] and not f["vi_sub"]
    assert not feat("FHD", "x", fn="La.Vie.En.Rose.2007.1080p.mkv")[0]["vi_sub"]
    # kkphim gắn 🇻🇳 cho mọi bản: "Phụ đề" = Vietsub, không phải thuyết minh
    f, _ = feat("💩 Unknown", "🎬 Hoa Mộc Lan | Phụ Đề (1998)\n🗣️ 🇻🇳\n🏷️ kkphim\n📺 Live", fn="Hoa Mộc Lan | Phụ đề 1998-kkphim")
    assert f["vi_sub"] and not f["vi_audio"]
    f, _ = feat("💩 Unknown", "🎬 Hoa Mộc Lan | Thuyết Minh (1998)\n🗣️ 🇻🇳\n🏷️ kkphim\n📺 Live", fn="Hoa Mộc Lan | Thuyết Minh 1998-kkphim")
    assert f["vi_audio"]


def test_ranked_marks_side_subtitles(monkeypatch):
    from app import aio
    monkeypatch.setattr(aio, "_streams", {"a": {"url": "https://c/a.mkv", "filename": "F.2009.1080p.x264.mkv"},
                                          "b": {"url": "https://c/b.mkv", "filename": "F.2009.1080p.AV1.mkv"}})
    monkeypatch.setattr(aio, "addon_subtitles", lambda e: [{"lang": "vie", "url": "https://c/s.srt"}])
    res = {"streams": [{"id": k, "name": "FHD", "description": "x", "kind": "http"} for k in ("b", "a")]}
    good, bad = aio_fetch.ranked(res, "movie")
    assert [g["id"] for g in good] == ["a", "b"] and all(g["vi_side"] and g["tier"] == aio_fetch.VI_SUB for g in good)
    assert "Phụ đề Việt rời" in good[0]["label"]
    good, _ = aio_fetch.ranked(res, "tv")  # phim bộ không lấy phụ đề rời từng tập
    assert not any(g["vi_side"] for g in good)


def test_safe_name():
    assert aio_fetch._safe_name('Cô Bé: "Coraline"/2009', ".mkv") == "Cô Bé Coraline 2009.mkv"
    assert aio_fetch._safe_name("Film.2009.1080p.mp4", ".mkv") == "Film.2009.1080p.mp4"
    assert aio_fetch._safe_name("..", ".mkv") == "video.mkv"


# ---------- dịch vụ host ----------
@pytest.fixture
def served(tmp_path):
    """Máy chủ HTTP cục bộ phục vụ 1 file video + 1 HLS (tạo bằng ffmpeg)."""
    www = tmp_path / "www"
    www.mkdir()
    src = next(os.path.join(r, f) for r, _, fs in os.walk("/tmp/hgvm-media") for f in fs if f.endswith(".mkv"))
    shutil.copy(src, www / "video.mkv")
    (www / "hls").mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src, "-t", "6", "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-f", "hls",
                    "-hls_time", "2", "-hls_list_size", "0", str(www / "hls" / "index.m3u8")], check=True, timeout=60)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(type("Q", (SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}),
                                                        directory=str(www)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", www
    srv.shutdown()


def make_fetcher(tmp_path, jobs, allow_private=True):
    data = tmp_path / "data"
    (data / "fetch" / "subs" / "7").mkdir(parents=True)
    (data / "fetch" / "subs" / "7" / "Film.vi.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:01.000\nXin chào\n")
    (data / "fetch" / "queue.json").write_text(json.dumps({"jobs": jobs}))

    class A:
        pass
    a = A()
    a.data, a.download_root, a.allow_private, a.ffmpeg, a.bwlimit = str(data), str(tmp_path / "dl"), allow_private, "ffmpeg", None
    a.ffprobe = "ffprobe"
    a.source_root, a.rclone, a.ignore_other_runs = None, "rclone", True

    class R:
        proc = None
        status = {}
    return import_runner.Fetcher(R(), a)


def job(base, files):
    return {"id": 7, "kind": "movie", "source": "AIO", "rel": "tmdb:14836", "category": "Animation",
            "dest_name": "Coraline (2009) {tmdb-14836}", "files": files}


def run(fx, jid, j, f):
    fx._start_aio(jid, j, f, 0, os.path.join(str(fx.staging), jid, j["names"][f["rel"]]))
    proc, *_, tmp, _ = fx.copy
    assert proc.wait(60) == 0, open(fx.p("rclone.log")).read()
    return tmp


def test_runner_downloads_http_hls_and_sub(tmp_path, served):
    base, www = served
    size = os.path.getsize(www / "video.mkv")
    files = [{"rel": "Coraline.2009.1080p.mkv", "size": size, "url": base + "/video.mkv?sig=KHOA-BI-MAT", "headers": {"X-A": "1", "Host": "x"}},
             {"rel": "Coraline (2009) ViE TM.mkv", "size": 0, "url": base + "/hls/index.m3u8", "hls": True},
             {"rel": "Film.vi.vtt", "size": 0, "local": "subs/7/Film.vi.vtt"}]
    fx = make_fetcher(tmp_path, [job(base, files)])
    q = fx.load_queue()
    j = q["7"]
    assert j["aio"] and j["files"][0]["headers"] == {"X-A": "1"}  # Host bị bỏ
    for f in j["files"]:
        os.makedirs(os.path.join(fx.staging, "7"), exist_ok=True)
    t1 = run(fx, "7", j, j["files"][0])
    assert os.path.getsize(t1) == size
    t2 = run(fx, "7", j, j["files"][1])
    assert os.path.getsize(t2) > 10000
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=format_name", "-of", "csv=p=0", t2],
                           capture_output=True, text=True).stdout
    assert "matroska" in probe
    t3 = run(fx, "7", j, j["files"][2])
    assert "Xin chào" in open(t3, encoding="utf-8").read()
    log = open(fx.p("rclone.log")).read()
    assert "KHOA-BI-MAT" not in log and "127.0.0.1" in log  # log chỉ ghi host


@pytest.mark.parametrize("f", [
    {"rel": "a.mkv", "url": "http://127.0.0.1:1/a.mkv"},              # mạng nội bộ khi không cho phép
    {"rel": "a.mkv", "url": "file:///etc/passwd"},
    {"rel": "a.mkv", "url": "https://u:p@cdn.example/a.mkv"},
    {"rel": "sub/a.mkv", "url": "https://cdn.example/a.mkv"},          # không được có thư mục con
    {"rel": "a.vtt", "local": "../../etc/passwd"},
    {"rel": "a.mkv"},                                                  # thiếu url
])
def test_runner_rejects_bad_aio_job(tmp_path, f):
    fx = make_fetcher(tmp_path, [job("", [f])], allow_private=False)
    assert fx.load_queue() == {}
    assert fx.jobs["7"]["status"] == "error"


def test_addon_placeholder_streams_are_not_films():
    """27/11: Comet trả "💩 Unknown – Sync debrid account library now…" (video giữ chỗ 8 giây) -> 7 phim tự tải hỏng."""
    from app import aio
    pub_, _ = aio.classify({"name": "💩 Unknown", "url": "https://comet.example/playback/x",
                            "description": "🔍Comet\nℹ️ Sync debrid account library now.\nSelect this stream, then retry this title in a few seconds."})
    assert pub_["kind"] == "info" and not pub_["playable"]
    assert aio_fetch.score(aio_fetch.features(pub_, {"url": "https://comet.example/playback/x"}), "movie", pub_)[0] is None
    # bản thường vẫn nhận
    ok, _ = aio.classify({"name": "TB⚡ 1080p", "url": "https://cdn.example/a.mkv", "description": "Film.2025.1080p.WEB-DL.mkv",
                          "behaviorHints": {"filename": "Film.2025.1080p.WEB-DL.mkv", "videoSize": 4_000_000_000}})
    assert ok["kind"] != "info"
    # nguồn HTTP không tên file, không dung lượng: không tải
    assert "Không rõ file" in feat("Unknown", "x", fn="", size=None)[1][1]


def short_job(served, ep=None, min_dur=3600):
    base, www = served
    f = {"rel": "Film.2025.1080p.mkv", "size": 0, "url": base + "/video.mkv", "min_dur": min_dur, "ep": ep}
    j = job(base, [f])
    if ep:
        j["kind"], j["category"], j["dest_name"] = "tv", "US", "Show (2025) {tmdb-1}"
    return j


@pytest.mark.parametrize("ep", [None, "S01E01"])
def test_runner_rejects_too_short_aio_video(tmp_path, served, ep):
    fx = make_fetcher(tmp_path, [short_job(served, ep)])
    q = fx.load_queue()
    j = q["7"]
    assert j["files"][0]["min_dur"] == 3600
    fx.jobs["7"] = {"status": "copying", "done": [], "bytes_done": 0}
    tmp = os.path.join(fx.staging, "7", j["dest_name"], j["names"][j["files"][0]["rel"]])
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    fx._start_aio("7", j, j["files"][0], 0, tmp)
    fx.copy[0].wait(60)
    fx._step_copy(q)
    st = fx.jobs["7"]
    assert not os.path.exists(tmp)
    if ep:  # phim bộ: chỉ bỏ tập đó
        assert st["done"] == [j["files"][0]["rel"]] and "giữ chỗ" in st["skipped"][0]
    else:
        assert st["status"] == "error" and "giữ chỗ" in st["error"] and not os.path.exists(os.path.join(fx.staging, "7"))


def test_runner_keeps_long_enough_aio_video(tmp_path, served):
    fx = make_fetcher(tmp_path, [short_job(served, min_dur=1)])
    q = fx.load_queue()
    j = q["7"]
    assert j["files"][0]["min_dur"] == import_runner.AIO_MIN_DUR  # sàn 2 phút
    assert fx._too_short({"min_dur": 1}, os.path.join(served[1], "video.mkv")) is None


def test_movie_dubbing_is_not_vietnamese():
    """28/11: "(Movie Dubbing)" trong tên bản Nga bị khớp "vie Dub" -> tưởng thuyết minh Việt (Practical Magic 2)."""
    fn = "Практическая магия 2 / Practical Magic 2 [2026 WEB-DLRip] Dub (Movie Dubbing) + Sub Rus.mkv"
    f, _ = feat("💩 Unknown", "🗣️ Dubbed / 🇷🇺", fn=fn, size=2.4e9)
    assert not f["vi_audio"] and not f["vi_sub"]
    assert feat("x", "x", fn="Film.2025.1080p.ViE.DUB.mkv", size=2e9)[0]["vi_audio"]


def test_runner_skips_missing_subtitle_on_cloud(tmp_path):
    """30/11 #1863 Lizzie: file .srt bị xoá trên cloud (rclone mã 3) làm hỏng cả phim -> nay chỉ bỏ file phụ đó."""
    if not shutil.which("rclone"):
        pytest.skip("không có rclone")
    src = tmp_path / "cloud" / "LTTA_Meback" / "MOVIES" / "Lizzie (2018)"
    src.mkdir(parents=True)
    (src / "Lizzie.2018.1080p.mkv").write_bytes(b"x" * 1000)
    files = [{"rel": "Lizzie.2018.1080p.mkv", "size": 1000}, {"rel": "Lizzie.2018.Vi.srt", "size": 50}]
    j = {"id": 7, "kind": "movie", "source": "LTTA_Meback", "rel": "MOVIES/Lizzie (2018)", "category": "Main",
         "dest_name": "Lizzie (2018) {tmdb-458737}", "files": files}
    fx = make_fetcher(tmp_path, [j])
    fx.a.source_root = str(tmp_path / "cloud")
    started = []
    fx.r.start = lambda *a, **k: started.append(1)
    fx.import_env = lambda: {}
    q = fx.load_queue()
    assert "7" in q
    fx.round = [{"id": "7", "files": [f["rel"] for f in files]}]
    fx.jobs["7"] = {"status": "copying", "done": [], "bytes_done": 0}
    for _ in range(20):
        if fx.jobs["7"].get("status") == "error" or len(fx.jobs["7"]["done"]) == 2:
            break
        fx._step_copy(q)
        if fx.copy:
            fx.copy[0].wait(30)
    st = fx.jobs["7"]
    assert st["status"] != "error", st
    assert sorted(st["done"]) == sorted(f["rel"] for f in files)
    assert "Lizzie.2018.Vi.srt" in st["skipped"][0]
    assert started  # video vẫn được đưa đi nhập
