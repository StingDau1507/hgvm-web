"""Chuyển video YouTube đã tải sang mục khác (tải nhầm mục: Âm nhạc / Karaoke / Video) – người dùng yêu cầu 01/12/2026.

Website chỉ đọc NAS: ghi việc vào <data>/import/yt/move.json; runner trên host (tools/import_runner.py, YtMove) kiểm tra lại
đường dẫn (chỉ <ổ>/Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt-ID}> -> <ổ>/Media/<mục khác>/<cùng tên>) rồi ĐỔI TÊN thư mục
(cùng ổ, không chép, không xoá; đích đã có thì báo lỗi). Runner báo xong (move-state.json) -> website đổi đường dẫn trong DB
(giữ nguyên mã phim/mã file -> giữ lịch sử xem) rồi quét lại thư mục mới.
Trạng thái: queued -> moved | error.
"""
import os
import re

from starlette.routing import Route

from . import db, youtube
from .web import ApiError, body, ok, route

FOLDER = {"video": "Video", "music": "Am-Nhac", "karaoke": "Karaoke"}
SLUG = {"video": "youtube-video", "music": "am-nhac", "karaoke": "karaoke"}   # youtube.CATEGORIES
RE_DIR = re.compile(r"^Media/(Video|Am-Nhac|Karaoke)/([^/]+\{tmdb-(?:yt|fb)-([A-Za-z0-9_-]{11}|[0-9]{12,25})\})$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_moves (
    id INTEGER PRIMARY KEY,
    title_id TEXT NOT NULL, yt_id TEXT NOT NULL, root_key TEXT NOT NULL,
    from_dir TEXT NOT NULL, to_dir TEXT NOT NULL, kind TEXT NOT NULL, title TEXT,
    state TEXT NOT NULL DEFAULT 'queued', error TEXT, who TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
)
"""


def ensure_schema():
    db.x(SCHEMA)
    db.x("CREATE INDEX IF NOT EXISTS yt_moves_state ON yt_moves(state)")


def _path(name):
    return os.path.join(youtube.yt_dir(), name)


def export():
    ops = [{"id": r["id"], "root_key": r["root_key"], "from": r["from_dir"], "to": r["to_dir"], "yt_id": r["yt_id"]}
           for r in db.q("SELECT * FROM yt_moves WHERE state='queued' ORDER BY id")]
    youtube._write_json(_path("move.json"), {"updated": db.now(), "ops": ops})


def request_move(tids, kind, who):
    """Giao runner chuyển các video đã chọn sang mục `kind`. Trả về (số nhận chuyển, số đã ở đúng mục)."""
    if kind not in FOLDER:
        raise ApiError(400, "Chọn mục đích: Âm nhạc / Karaoke / Video")
    now, n, same = db.now(), 0, 0
    for tid in tids:
        t = db.q1("SELECT id, ext_id, root_key, rel_dir, title_vi, title_en, status FROM titles WHERE id=?", (str(tid),))
        if not t or not (t["ext_id"] or "")[:3] in ("yt-", "fb-") or t["status"] not in ("active", "review", "hidden"):
            continue
        m = RE_DIR.match(t["rel_dir"] or "")
        if not m or m.group(3) != t["ext_id"][3:]:
            continue
        if m.group(1) == FOLDER[kind]:
            same += 1
            continue
        if db.q1("SELECT 1 FROM yt_moves WHERE title_id=? AND state='queued'", (t["id"],)) or \
                db.q1("SELECT 1 FROM yt_deletes WHERE title_id=? AND rel_dir=? AND state IN ('queued','trashed','restore')", (t["id"], t["rel_dir"])):
            continue
        db.x("""INSERT INTO yt_moves(title_id, yt_id, root_key, from_dir, to_dir, kind, title, who, created_at, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
             (t["id"], m.group(3), t["root_key"], t["rel_dir"], f"Media/{FOLDER[kind]}/{m.group(2)}", kind,
              t["title_vi"] or t["title_en"], who, now, now))
        n += 1
    if n:
        export()
    return n, same


def _apply(r):
    """Runner đã đổi tên thư mục -> đổi đường dẫn trong DB (giữ mã phim, mã file), danh mục mới, loại của yêu cầu."""
    now, old, new = db.now(), r["from_dir"] + "/", r["to_dir"] + "/"
    cat = db.q1("SELECT id FROM categories WHERE kind='movie' AND slug=?", (SLUG[r["kind"]],))
    db.x("UPDATE files SET rel_path=? || substr(rel_path, ?) WHERE root_key=? AND substr(rel_path,1,?)=?",
         (new, len(old) + 1, r["root_key"], len(old), old))
    db.x("UPDATE titles SET rel_dir=?, category_id=COALESCE(?, category_id), updated_at=? WHERE id=?",
         (r["to_dir"], cat and cat["id"], now, r["title_id"]))
    db.x("DELETE FROM dir_state WHERE root_key=? AND rel_dir=?", (r["root_key"], r["from_dir"]))
    db.x("UPDATE yt_requests SET kind=?, updated_at=? WHERE yt_id=? AND status IN ('ready','importing')", (r["kind"], now, r["yt_id"]))


def sync():
    """Đọc move-state.json của runner -> cập nhật yt_moves + DB."""
    st = youtube._read_json(_path("move-state.json")) or {}
    changed, moved = False, []
    for sid, js in (st.get("items") or {}).items():
        try:
            r = db.q1("SELECT * FROM yt_moves WHERE id=?", (int(sid),))
        except ValueError:
            continue
        if not r or r["state"] != "queued":
            continue
        if js.get("status") == "moved":
            _apply(r)
            db.x("UPDATE yt_moves SET state='moved', error=NULL, updated_at=? WHERE id=?", (db.now(), r["id"]))
            moved.append(r["title_id"])
            changed = True
        elif js.get("status") == "error":
            db.x("UPDATE yt_moves SET state='error', error=?, updated_at=? WHERE id=?", (str(js.get("error") or "")[:300], db.now(), r["id"]))
            changed = True
    if changed:
        export()
    if moved:
        from . import subnas
        for tid in moved:
            if not subnas._rescan(tid):   # đang quét dở -> lần quét định kỳ sau tự cập nhật
                break
    return len(moved)


@route("admin")
async def admin_move(request):
    user = request.state.user
    d = await body(request)
    ids = [str(i) for i in (d.get("ids") or [])][:1000]
    if not ids:
        raise ApiError(400, "Chưa chọn video nào")
    n, same = request_move(ids, d.get("kind"), user["display_name"] or user["username"])
    if n:
        db.audit("yt_move", user["id"], {"ids": ids, "kind": d.get("kind")})
    return ok({"n": n, "same": same})


@route("admin")
async def admin_moves(request):
    rs = db.q("""SELECT id, title_id, yt_id, title, from_dir, to_dir, kind, state, error, who, created_at, updated_at FROM yt_moves
                 WHERE state IN ('queued','error') OR updated_at > ? ORDER BY id DESC LIMIT 300""", (db.now() - 3 * 86400,))
    return ok({"items": [dict(r) for r in rs]})


routes = [
    Route("/api/admin/yt/move", admin_move, methods=["POST"]),
    Route("/api/admin/yt/moves", admin_moves),
]
