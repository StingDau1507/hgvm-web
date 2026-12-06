"""Xoá video YouTube tải nhầm (quản trị chọn trên trang YouTube & Âm nhạc).

Website chỉ đọc NAS: nó ẩn video ngay, ghi việc vào <data>/import/yt/delete.json; runner trên host (tools/import_runner.py,
YtTrash) kiểm tra lại đường dẫn (chỉ <ổ>/Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt-ID}>) rồi CHUYỂN thư mục vào
<ổ>/.hgvm-trash/yt-<id>-<tên> (cùng ổ: chỉ đổi tên). Sau TRASH_DAYS ngày runner mới xoá hẳn; trong thời gian đó khôi phục được.
Trạng thái: queued -> trashed -> purged | restore -> restored | error.
"""
import os
import re

from starlette.routing import Route

from . import db, youtube
from .web import ApiError, body, ok, route

TRASH_DAYS = 7
RE_DIR = re.compile(r"^Media/(?:Video|Am-Nhac|Karaoke)/[^/]+\{tmdb-(?:yt|fb)-([A-Za-z0-9_-]{11}|[0-9]{12,25})\}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_deletes (
    id INTEGER PRIMARY KEY,
    title_id TEXT NOT NULL, yt_id TEXT NOT NULL, root_key TEXT NOT NULL, rel_dir TEXT NOT NULL,
    title TEXT, cat TEXT, size INTEGER, state TEXT NOT NULL DEFAULT 'queued', error TEXT,
    who TEXT, created_at INTEGER NOT NULL, trashed_at INTEGER, updated_at INTEGER NOT NULL
)
"""


def ensure_schema():
    db.x(SCHEMA)
    db.x("CREATE INDEX IF NOT EXISTS yt_deletes_state ON yt_deletes(state)")


def _path(name):
    return os.path.join(youtube.yt_dir(), name)


def export():
    ops = [{"id": r["id"], "op": "trash" if r["state"] == "queued" else "restore", "root_key": r["root_key"],
            "rel_dir": r["rel_dir"], "yt_id": r["yt_id"], "title": r["title"]}
           for r in db.q("SELECT * FROM yt_deletes WHERE state IN ('queued','restore') ORDER BY id")]
    youtube._write_json(_path("delete.json"), {"updated": db.now(), "trash_days": TRASH_DAYS, "ops": ops})


def request_delete(tids, who):
    """Ẩn ngay các video đã chọn và giao runner chuyển vào thùng rác. Trả về số video nhận xoá."""
    now, n = db.now(), 0
    for tid in tids:
        t = db.q1("""SELECT t.id, t.ext_id, t.root_key, t.rel_dir, t.title_vi, t.title_en, t.status, c.slug
                     FROM titles t LEFT JOIN categories c ON c.id=t.category_id WHERE t.id=?""", (str(tid),))
        if not t or not (t["ext_id"] or "")[:3] in ("yt-", "fb-") or t["status"] not in ("active", "review", "hidden"):
            continue
        m = RE_DIR.match(t["rel_dir"] or "")
        if not m or m.group(1) != t["ext_id"][3:] or t["root_key"] != "xpen240":
            continue
        # cùng title có thể đã xoá 1 lần rồi tải lại vào thư mục khác -> chỉ coi là trùng khi cùng thư mục
        if db.q1("SELECT 1 FROM yt_deletes WHERE title_id=? AND rel_dir=? AND state IN ('queued','trashed','restore')", (t["id"], t["rel_dir"])):
            continue
        size = db.q1("SELECT COALESCE(SUM(size),0) FROM files WHERE title_id=? AND status='active'", (t["id"],))[0]
        db.x("""INSERT INTO yt_deletes(title_id, yt_id, root_key, rel_dir, title, cat, size, who, created_at, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
             (t["id"], m.group(1), t["root_key"], t["rel_dir"], t["title_vi"] or t["title_en"], t["slug"], size, who, now, now))
        db.x("UPDATE titles SET status='hidden' WHERE id=?", (t["id"],))   # ẩn ngay khỏi web/app
        youtube.skip_add(m.group(1), "deleted", t["title_vi"] or t["title_en"])   # lưu cả danh sách phát sau này bỏ qua
        db.x("UPDATE yt_requests SET status='deleted', updated_at=? WHERE yt_id=? AND status IN ('ready','importing')",
             (now, m.group(1)))
        n += 1
    if n:
        export()
    return n


def restore(did):
    r = db.q1("SELECT * FROM yt_deletes WHERE id=?", (did,))
    if not r or r["state"] not in ("trashed", "error", "queued"):
        raise ApiError(409, "Video này không còn trong thùng rác")
    if r["state"] == "queued" or (r["state"] == "error" and not r["trashed_at"]):
        # runner chưa chuyển đi -> chỉ cần bỏ việc và hiện lại
        db.x("UPDATE yt_deletes SET state='restored', error=NULL, updated_at=? WHERE id=?", (db.now(), did))
        _reactivate(r)
    else:
        db.x("UPDATE yt_deletes SET state='restore', error=NULL, updated_at=? WHERE id=?", (db.now(), did))
    export()


def _reactivate(r):
    now = db.now()
    db.x("DELETE FROM yt_skip WHERE yt_id=? AND reason='deleted'", (r["yt_id"],))
    pre = r["rel_dir"] + "/"
    db.x("UPDATE files SET status='active', missing_since=NULL WHERE root_key=? AND substr(rel_path,1,?)=? AND status='missing'",
         (r["root_key"], len(pre), pre))
    db.x("UPDATE titles SET status='active', missing_since=NULL WHERE id=? AND status IN ('hidden','missing')", (r["title_id"],))
    db.x("UPDATE yt_requests SET status='ready', title_id=?, updated_at=? WHERE yt_id=? AND status='deleted'", (r["title_id"], now, r["yt_id"]))


def sync():
    """Đọc delete-state.json của runner -> cập nhật yt_deletes."""
    st = youtube._read_json(_path("delete-state.json")) or {}
    changed = False
    for sid, js in (st.get("items") or {}).items():
        try:
            r = db.q1("SELECT * FROM yt_deletes WHERE id=?", (int(sid),))
        except ValueError:
            continue
        if not r:
            continue
        s, now = js.get("status"), db.now()
        if s == "trashed" and r["state"] == "queued":
            db.x("UPDATE yt_deletes SET state='trashed', trashed_at=?, error=NULL, updated_at=? WHERE id=?", (js.get("at") or now, now, r["id"]))
            pre = r["rel_dir"] + "/"
            db.x("UPDATE files SET status='missing', missing_since=? WHERE root_key=? AND substr(rel_path,1,?)=? AND status='active'",
                 (now, r["root_key"], len(pre), pre))
            db.x("UPDATE titles SET status='missing', missing_since=? WHERE id=? AND status='hidden'", (now, r["title_id"]))
            changed = True
        elif s == "purged" and r["state"] == "trashed":
            db.x("UPDATE yt_deletes SET state='purged', updated_at=? WHERE id=?", (now, r["id"]))
        elif s == "restored" and r["state"] == "restore":
            db.x("UPDATE yt_deletes SET state='restored', updated_at=? WHERE id=?", (now, r["id"]))
            _reactivate(r)
            changed = True
        elif s == "error" and r["state"] in ("queued", "restore") and js.get("error") != r["error"]:
            db.x("UPDATE yt_deletes SET state=?, error=?, updated_at=? WHERE id=?",
                 ("error" if r["state"] == "queued" else "trashed", js.get("error"), now, r["id"]))
            changed = True
    if changed:
        export()


# ---------- API (chỉ admin) ----------
@route("admin")
async def admin_delete(request):
    user = request.state.user
    d = await body(request)
    ids = [str(i) for i in (d.get("ids") or [])][:500]
    if not ids:
        raise ApiError(400, "Chưa chọn video nào")
    n = request_delete(ids, user["display_name"] or user["username"])
    if n:
        db.audit("yt_delete", user["id"], {"ids": ids})
    return ok({"n": n})


@route("admin")
def admin_trash(request):   # luồng phụ (gói ổn định 3)
    rs = db.q("""SELECT id, title_id, yt_id, title, cat, size, state, error, who, created_at, trashed_at, updated_at
                 FROM yt_deletes WHERE state IN ('queued','trashed','restore','error') OR updated_at > ?
                 ORDER BY id DESC LIMIT 300""", (db.now() - 3 * 86400,))
    items = [dict(r, thumb=youtube._thumb(r["yt_id"]),
                  purge_at=(r["trashed_at"] + TRASH_DAYS * 86400) if r["trashed_at"] and r["state"] == "trashed" else None) for r in rs]
    return ok({"items": items, "trash_days": TRASH_DAYS})


@route("admin")
async def admin_restore(request):
    restore(int(request.path_params["id"]))
    db.audit("yt_restore", request.state.user["id"], {"id": int(request.path_params["id"])})
    return ok()


routes = [
    Route("/api/admin/yt/delete", admin_delete, methods=["POST"]),
    Route("/api/admin/yt/trash", admin_trash),
    Route("/api/admin/yt/trash/{id:int}/restore", admin_restore, methods=["POST"]),
]
