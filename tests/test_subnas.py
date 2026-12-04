"""Phụ đề Việt đã xử lý -> chép ra NAS cạnh video (runner SubWriter chỉ ghi file mới, không ghi đè, bỏ bản cũ vào thùng rác)
+ website: danh sách việc, nhận trạng thái, quét lại, bản dịch máy .vi.mt.srt không tính là có tiếng Việt.
Chỉ dùng thư mục tạm / thư viện test (không đụng NAS thật)."""
import json
import os
import sys

from conftest import MEDIA, ROOT
from test_api import title_by_name
from test_libclean import sql

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import import_runner  # noqa: E402
from app import subnas, subsync  # noqa: E402
from app.stream import subs as subs_mod  # noqa: E402

SRT = subsync.to_srt([(1.0 + i * 3, 2.5 + i * 3, f"Câu thoại số {i}") for i in range(20)])


def make_writer(tmp_path):
    root = tmp_path / "nas"
    vid = root / "Movies" / "Tong-Hop" / "Film (2020) {tmdb-1}"
    vid.mkdir(parents=True)
    (vid / "[Phim] {1080p} {WEB-DL}.mkv").write_bytes(b"x" * 10)
    (root / "TV_Shows").mkdir()
    data = tmp_path / "data"
    (data / "subs" / "out").mkdir(parents=True)

    class A:
        pass
    a = A()
    a.data, a.roots = str(data), {"xpen240": str(root)}

    class R:
        pass
    return import_runner.SubWriter(R(), a), root, data


def op(data, oid, kind, video, target=None, what="write"):
    (data / "subs" / "out" / f"{oid}.{kind}.srt").write_text(SRT, encoding="utf-8")
    return {"id": f"{oid}.{kind}", "op": what, "root_key": "xpen240", "video": video,
            "target": target or os.path.splitext(video)[0] + subnas.SUFFIX[kind], "src": f"subs/out/{oid}.{kind}.srt"}


def run(w, data, ops):
    (data / "subs" / "ops.json").write_text(json.dumps({"ops": ops}))
    w.last = 0
    w.tick()
    return json.loads((data / "subs" / "state.json").read_text())["items"]


def test_runner_writes_never_overwrites_and_trashes(tmp_path):
    w, root, data = make_writer(tmp_path)
    video = "Movies/Tong-Hop/Film (2020) {tmdb-1}/[Phim] {1080p} {WEB-DL}.mkv"
    o1 = op(data, "f_AAAA1111", "gen", video)
    it = run(w, data, [o1])
    side = root / "Movies/Tong-Hop/Film (2020) {tmdb-1}/[Phim] {1080p} {WEB-DL}.vi.mt.srt"
    assert it["f_AAAA1111.gen"]["status"] == "written" and side.read_text(encoding="utf-8") == SRT
    assert not [p for p in side.parent.iterdir() if p.name.endswith(".part")]
    # đã có file cùng tên do người khác đặt -> không ghi đè
    mine = root / "Movies/Tong-Hop/Film (2020) {tmdb-1}/[Phim] {1080p} {WEB-DL}.vi.srt"
    mine.write_text("của người dùng")
    it = run(w, data, [op(data, "f_AAAA1111", "comm", video)])
    assert it["f_AAAA1111.comm"]["status"] == "skipped" and mine.read_text() == "của người dùng"
    # đường dẫn lạ bị từ chối
    bad = [op(data, "f_BBBB2222", "comm", "../etc/x.mkv"),
           op(data, "f_CCCC3333", "comm", video, target="Movies/khac.vi.srt"),
           op(data, "f_DDDD4444", "comm", ".hgvm-trash/x.mkv"),
           op(data, "f_EEEE5555", "comm", "Media/Video/x.mkv")]
    it = run(w, data, bad)
    assert all(it[o["id"]]["status"] == "error" for o in bad)
    assert not (root / "Movies" / "khac.vi.srt").exists()
    # bỏ bản dịch máy -> chuyển đúng file đã ghi vào thùng rác
    it = run(w, data, [dict(o1, op="trash")])
    assert it["f_AAAA1111.gen"]["status"] == "trashed" and not side.exists()
    trashed = list((root / ".hgvm-trash" / "subs").iterdir())
    assert len(trashed) == 1 and trashed[0].read_text(encoding="utf-8") == SRT
    # quá hạn -> xoá hẳn chỉ file trong thùng rác
    for k, v in w.items.items():
        if v.get("trash"):
            v["at"] -= 8 * 86400
    run(w, data, [])
    assert not list((root / ".hgvm-trash" / "subs").iterdir()) and mine.exists()


def test_runner_refuses_edited_file(tmp_path):
    w, root, data = make_writer(tmp_path)
    video = "Movies/Tong-Hop/Film (2020) {tmdb-1}/[Phim] {1080p} {WEB-DL}.mkv"
    o = op(data, "f_AAAA1111", "comm", video)
    run(w, data, [o])
    side = root / "Movies/Tong-Hop/Film (2020) {tmdb-1}/[Phim] {1080p} {WEB-DL}.vi.srt"
    side.write_text("người dùng đã sửa lại")
    it = run(w, data, [dict(o, op="trash")])
    assert it["f_AAAA1111.comm"]["status"] == "error" and side.exists()


def test_app_plan_sync_rescan_and_flags(admin, monkeypatch):
    from app import config, subfind, subtr
    monkeypatch.setattr(config.settings, "roots", {k: os.path.join(MEDIA, k) for k in ("xpen240", "xpen250")})
    rescans = []
    monkeypatch.setattr(subnas, "_rescan", lambda tid: rescans.append(tid))
    subnas.ensure_schema()
    subfind.ensure_schema()
    f = dict(sql("SELECT * FROM files WHERE title_id=? AND status='active' LIMIT 1",
                 (title_by_name(admin, "Những Mảnh Ghép Cảm Xúc 2")["id"],))[0])
    side = {k: os.path.join(MEDIA, f["root_key"], subnas.target_rel(f["rel_path"], k)) for k in ("comm", "gen")}
    state = os.path.join(config.settings.data_dir, "import", "subs", "state.json")
    try:
        sql("DELETE FROM sub_nas")
        sql("DELETE FROM sub_jobs")
        sql("DELETE FROM sub_finds")
        os.makedirs(os.path.dirname(subtr.gen_path(f["id"])), exist_ok=True)
        open(subtr.gen_path(f["id"]), "w", encoding="utf-8").write(subsync.to_vtt(subsync.parse(SRT)))
        sql("INSERT INTO sub_jobs(file_id, title_id, state, created_at, updated_at) VALUES(?,?,'done',0,0)", (f["id"], f["title_id"]))
        sql("UPDATE files SET vi_sub=0, vi_audio=0 WHERE id=?", (f["id"],))   # coi như chưa có tiếng Việt
        assert subnas.plan() == 1
        subnas.export()
        ops = json.load(open(os.path.join(config.settings.data_dir, "import", "subs", "ops.json")))["ops"]
        assert ops[0]["op"] == "write" and ops[0]["target"].endswith(".vi.mt.srt")
        # runner ghi xong (giả lập: tự chép file + trạng thái) -> quét lại -> scanner liệt kê, cờ dịch máy, không tính là có tiếng Việt
        assert not os.path.exists(side["gen"])
        with open(side["gen"], "w", encoding="utf-8") as fo:
            fo.write(SRT)
        json.dump({"items": {ops[0]["id"]: {"status": "written", "target": ops[0]["target"]}}}, open(state, "w"))
        subnas.sync()
        assert rescans == [f["title_id"]]   # ghi xong -> quét lại thư mục phim
        from app.library.scanner import scanner
        t = sql("SELECT root_key, rel_dir FROM titles WHERE id=?", (f["title_id"],))[0]
        scanner.run("quick", (t["root_key"], t["rel_dir"]))
        fr = dict(sql("SELECT * FROM files WHERE id=?", (f["id"],))[0])
        mt = [s for s in json.loads(fr["subs"]) if s.get("machine")]
        assert mt and mt[0]["lang"] == "vi"
        subnas.sync()
        assert sql("SELECT state FROM sub_nas WHERE file_id=?", (f["id"],))[0]["state"] == "linked"
        from app.library import viet
        assert viet.file_status(dict(fr, subs=json.dumps(mt), audio="[]", vi_burn=None))[1] == 0   # chỉ có bản dịch máy -> chưa tính có Việt
        allsubs = subs_mod.all_subs(fr)
        assert not any(s["kind"] == "gen" for s in allsubs)   # bản trên NAS thay bản trong <data>
        from app.stream.api import _sub_list
        assert any(x["label"] == "Tiếng Việt · dịch máy" for x in _sub_list(allsubs))
        # có bản cộng đồng -> ghi .vi.srt, bỏ bản dịch máy trên NAS
        os.makedirs(os.path.dirname(subfind.comm_path(f["id"])), exist_ok=True)
        with open(subfind.comm_path(f["id"]), "w", encoding="utf-8") as fo:
            fo.write(subsync.to_vtt(subsync.parse(SRT)))
        sql("INSERT INTO sub_finds(file_id, title_id, state, created_at, updated_at) VALUES(?,?,'done',0,0)", (f["id"], f["title_id"]))
        assert subnas.plan() == 1
        st = {r["kind"]: r["state"] for r in sql("SELECT kind, state FROM sub_nas WHERE file_id=?", (f["id"],))}
        assert st == {"gen": "trash", "comm": "queued"}
    finally:
        sql("DELETE FROM sub_nas")
        sql("DELETE FROM sub_jobs")
        sql("DELETE FROM sub_finds")
        # chỉ xoá file test này tạo (thư viện test có sẵn "<tên>.vi.srt" thật – không được đụng)
        for p in [side["gen"], subtr.gen_path(f["id"]), subfind.comm_path(f["id"]), state]:
            if os.path.exists(p):
                os.remove(p)
        sql("UPDATE files SET subs=?, vi_sub=?, vi_audio=? WHERE id=?", (f["subs"], f["vi_sub"], f["vi_audio"], f["id"]))


def test_vi_detect_truncated_utf8_and_embedded(tmp_path, monkeypatch):
    """30/11: phụ đề Việt > 96 KB bị cắt giữa chữ có dấu -> trước đây đọc thành UTF-16 rác, coi là không phải tiếng Việt."""
    from app import config
    from app.library import viet
    body = "".join(f"{i + 1}\n00:00:{i % 60:02d},000 --> 00:00:{i % 60:02d},900\nTôi chưa bao giờ nói cảm ơn cô ấy {i}\n\n" for i in range(3000))
    raw = body.encode("utf-8")
    cut = next(n for n in range(96 * 1024, 96 * 1024 + 8) if raw[n] & 0xC0 == 0x80)   # 96 KB rơi giữa một chữ nhiều byte
    p = tmp_path / "a.vtt"
    p.write_bytes(raw[:cut + 200])
    assert viet.sub_file_is_vi(str(p), max_bytes=cut) is True
    assert viet.decode_sub("Xin chào".encode("utf-16")) == "Xin chào"
    assert "đêm" in viet.decode_sub("đêm ơi ăn cơm ".encode("cp1258") * 20)
    # không có phụ đề rời: phụ đề nhúng ghi nhãn "eng" nhưng nội dung tiếng Việt (đã tách vào bộ đệm) -> có Vietsub
    monkeypatch.setattr(config.settings, "cache_dir", str(tmp_path / "cache"))
    from app.stream import subs as subs_mod
    f = {"id": "f_X", "mtime": 5, "root_key": "xpen240", "audio": "[]", "vi_burn": None,
         "subs": json.dumps([{"kind": "emb", "i": 0, "lang": "eng", "codec": "subrip", "text": True}])}

    class Row(dict):
        def keys(self):
            return super().keys()
    assert viet.file_status(Row(f)) == (0, 0)
    with open(subs_mod._cache_path(f, 0), "w", encoding="utf-8") as fo:
        fo.write("WEBVTT\n\n" + body[:20000])
    assert viet.file_status(Row(f)) == (0, 1)
