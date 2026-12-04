"""Giai đoạn 1 phụ đề: kết quả nghe thử/OCR (tools/videtect) -> files.vi_burn + vi_audio/vi_sub; bộ chấm dòng OCR."""
import json
import os
import sys

from conftest import DATA, ROOT
from test_api import title_by_name
from test_libclean import sql

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools", "videtect"))
from app.library import viet  # noqa: E402


def test_ingest_detect(admin):
    tid = title_by_name(admin, "Bản Tin Mật")["id"]
    fs = [dict(r) for r in sql("SELECT id, size, mtime, vi_burn, vi_audio, vi_sub FROM files WHERE title_id=? ORDER BY id", (tid,))]
    assert len(fs) >= 3
    a, b, c = fs[:3]
    try:
        sql("UPDATE files SET vi_burn=NULL, vi_audio=0, vi_sub=0 WHERE id IN (?,?,?)", (a["id"], b["id"], c["id"]))
        os.makedirs(os.path.join(DATA, "vi-detect"), exist_ok=True)
        rows = [{"id": a["id"], "size": a["size"], "mtime": a["mtime"], "verdict": "tm"},
                {"id": b["id"], "size": b["size"], "mtime": b["mtime"], "verdict": "sub"},
                {"id": c["id"], "size": (c["size"] or 0) + 1, "mtime": c["mtime"], "verdict": "tm"},   # file đã đổi -> bỏ
                {"id": "khong-co", "size": 1, "mtime": 1, "verdict": "tm"}]
        with open(os.path.join(DATA, "vi-detect", "results.jsonl"), "w") as fh:
            fh.write("\n".join(json.dumps(r) for r in rows) + "\nhỏng\n")
        viet._detect_seen["mtime"] = None
        assert viet.ingest_detect() == 2
        assert viet.ingest_detect() == 0   # file kết quả không đổi -> không đọc lại
        got = {r["id"]: dict(r) for r in sql("SELECT id, vi_burn, vi_audio, vi_sub FROM files WHERE id IN (?,?,?)",
                                              (a["id"], b["id"], c["id"]))}
        assert got[a["id"]]["vi_burn"] == "tm" and got[a["id"]]["vi_audio"] == 1
        assert got[b["id"]]["vi_burn"] == "sub" and got[b["id"]]["vi_sub"] == 1
        assert got[c["id"]]["vi_burn"] is None and got[c["id"]]["vi_audio"] == 0
        # kiểm tra tiếng Việt chạy lại vẫn giữ (file_status đọc vi_burn)
        f = sql("SELECT id, root_key, audio, subs, vi_burn FROM files WHERE id=?", (b["id"],))[0]
        assert viet.file_status(f)[1] == 1
    finally:
        for f in fs[:3]:
            sql("UPDATE files SET vi_burn=?, vi_audio=?, vi_sub=? WHERE id=?", (f["vi_burn"], f["vi_audio"], f["vi_sub"], f["id"]))
        os.remove(os.path.join(DATA, "vi-detect", "results.jsonl"))


def test_ocr_line_score():
    import types
    sys.modules.setdefault("numpy", types.ModuleType("numpy"))
    from vi_detect import line_score
    assert line_score("Rõ. Cô có cần chúng tôi cử một xe đến không?") >= 2
    assert line_score("- Tôi xin lỗi. . - Hãy làm số phiếu đó được kiểm.") >= 2
    # chữ rác OCR đọc từ hình (27/11 Toy Story, Giai Điệu Hoang Dại bị nhận nhầm)
    assert line_score("-“# TẢ À2. có, SÁU cá S (Me VÀ “VẢ ' FT sÊ và lồ TẾ s tớ 2 0 — vs” HÀ” và ¬ Là g") == 0
    assert line_score("_ JNÌ- VÀ `. 7S - + ca l8 ẦẲẳ kí) ^ ¬ | ` | A “4 HÀ. $A ^- _Š 1Ñ .. > ra") == 0
    assert line_score("I love you so much my dear friend") == 0
