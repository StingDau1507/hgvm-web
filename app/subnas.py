"""Lưu phụ đề Việt đã xử lý xong ra NAS, cạnh file phim (người dùng yêu cầu 30/11/2026: lần sau khỏi tìm/dịch lại).

- Phụ đề cộng đồng (app/subfind.py)  -> "<tên video>.vi.srt"     (tính là có phụ đề Việt)
- Bản dịch máy Gemini (app/subtr.py) -> "<tên video>.vi.mt.srt"  (hiện "dịch máy", KHÔNG tính là có tiếng Việt)
Website chỉ đọc NAS: nó ghi file .srt vào <data>/import/subs/out và danh sách việc <data>/import/subs/ops.json; runner trên host
(tools/import_runner.py, SubWriter) kiểm tra rồi chép ra cạnh video, KHÔNG ghi đè file có sẵn. Bỏ bản cũ (đã có bản cộng đồng
thay bản dịch máy, quản trị báo sai) -> runner chuyển đúng file nó đã ghi vào <ổ>/.hgvm-trash/subs/, xoá hẳn sau 7 ngày.
Ghi xong -> quét lại thư mục phim để web/app thấy phụ đề mới (nhãn như phụ đề rời thường).
Trạng thái sub_nas: queued -> written -> linked | trash -> trashed (xoá dòng) | skipped (đã có file cùng tên) | error.
"""
import json
import logging
import os
import threading

from . import config, db, subsync

log = logging.getLogger("hgvm.subnas")

SUFFIX = {"comm": ".vi.srt", "gen": ".vi.mt.srt"}
TRASH_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS sub_nas (
    file_id TEXT NOT NULL, kind TEXT NOT NULL, title_id TEXT NOT NULL, root_key TEXT NOT NULL, rel TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued', error TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    PRIMARY KEY (file_id, kind)
)
"""


def ensure_schema():
    db.x(SCHEMA)


def _dir(*p):
    d = os.path.join(config.settings.data_dir, "import", "subs", *p)
    os.makedirs(d, exist_ok=True)
    return d


def target_rel(rel_path, kind):
    return os.path.splitext(rel_path)[0] + SUFFIX[kind]


def _src(fid, kind):
    if kind == "comm":
        from .subfind import comm_path
        return comm_path(fid)
    from .subtr import gen_path
    return gen_path(fid)


def _out(fid, kind):
    return os.path.join(_dir("out"), f"{fid}.{kind}.srt")


def _queue(fid, kind):
    f = db.q1("SELECT id, title_id, root_key, rel_path, status FROM files WHERE id=?", (fid,))
    src = _src(fid, kind)
    if not f or f["status"] != "active" or not os.path.exists(src):
        return False
    cues = subsync.parse(open(src, encoding="utf-8", errors="replace").read())
    if len(cues) < 10:
        return False
    with open(_out(fid, kind) + ".tmp", "w", encoding="utf-8") as fo:
        fo.write(subsync.to_srt(cues))
    os.replace(_out(fid, kind) + ".tmp", _out(fid, kind))
    now = db.now()
    db.x("""INSERT OR REPLACE INTO sub_nas(file_id, kind, title_id, root_key, rel, state, created_at, updated_at)
            VALUES(?,?,?,?,?,'queued',?,?)""", (fid, kind, f["title_id"], f["root_key"], target_rel(f["rel_path"], kind), now, now))
    return True


def other_vi_sub(f):
    """File đã có phụ đề Việt KHÔNG phải do HGVM tạo (phụ đề rời của người dùng, phụ đề nhúng, Vietsub dính hình)?"""
    from .library import viet
    mine = {target_rel(f["rel_path"], k) for k in SUFFIX}
    subs = [x for x in json.loads(f["subs"] or "[]") if not x.get("machine") and x.get("rel") not in mine]
    fd = dict(f)
    fd.update(subs=json.dumps(subs), audio="[]")
    return bool(viet.file_status(fd)[1])


_dup_seen = {}   # file_id -> vi_checked_at lần đã xét (chỉ xét lại khi cờ tiếng Việt được tính lại)


def drop_duplicates():
    """Phụ đề HGVM tạo cho file thực ra đã có tiếng Việt (bộ nhận diện cũ đọc sai) -> bỏ: bản trên NAS chuyển vào thùng rác."""
    n = 0
    for f in db.q("""SELECT f.* FROM sub_finds s JOIN files f ON f.id=s.file_id
                     WHERE s.state='done' AND f.vi_sub=1 AND f.vi_checked_at IS NOT NULL"""):
        if _dup_seen.get(f["id"]) == f["vi_checked_at"]:
            continue
        _dup_seen[f["id"]] = f["vi_checked_at"]
        if other_vi_sub(f):
            db.x("UPDATE sub_finds SET state='dup', error='File đã có phụ đề Việt sẵn – bỏ bản tải về', updated_at=? WHERE file_id=?",
                 (db.now(), f["id"]))
            discard(f["id"], "comm")
            n += 1
    for f in db.q("""SELECT f.id FROM sub_jobs j JOIN files f ON f.id=j.file_id
                     WHERE j.state='done' AND (f.vi_sub=1 OR f.vi_audio=1) AND f.vi_checked_at IS NOT NULL"""):
        db.x("UPDATE sub_jobs SET state='dup', error='File đã có tiếng Việt – bỏ bản dịch máy', updated_at=? WHERE file_id=?",
             (db.now(), f["id"]))
        discard(f["id"], "gen")
        n += 1
    if n:
        log.info("phụ đề HGVM thừa (file đã có tiếng Việt): bỏ %d bản", n)
    return n


def plan():
    """Thêm việc ghi cho phụ đề mới xong; đánh dấu bỏ bản dịch máy đã có bản cộng đồng."""
    drop_duplicates()
    n = 0
    for r in db.q("""SELECT s.file_id FROM sub_finds s WHERE s.state='done'
                     AND NOT EXISTS (SELECT 1 FROM sub_nas n WHERE n.file_id=s.file_id AND n.kind='comm')"""):
        n += _queue(r["file_id"], "comm")
    for r in db.q("""SELECT j.file_id FROM sub_jobs j WHERE j.state='done'
                     AND NOT EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=j.file_id AND s.state='done')
                     AND NOT EXISTS (SELECT 1 FROM sub_nas n WHERE n.file_id=j.file_id AND n.kind='gen')"""):
        n += _queue(r["file_id"], "gen")
    db.x("""UPDATE sub_nas SET state='trash', updated_at=? WHERE kind='gen' AND state IN ('written','linked')
            AND EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=sub_nas.file_id AND s.state='done')""", (db.now(),))
    # bản dịch máy chưa kịp ghi mà đã có bản cộng đồng -> bỏ việc
    db.x("""DELETE FROM sub_nas WHERE kind='gen' AND state='queued'
            AND EXISTS (SELECT 1 FROM sub_finds s WHERE s.file_id=sub_nas.file_id AND s.state='done')""")
    return n


def discard(fid, kind):
    """Bản trên NAS sai/không dùng nữa (quản trị báo sai, xoá bản dịch) -> runner chuyển vào thùng rác."""
    r = db.q1("SELECT state FROM sub_nas WHERE file_id=? AND kind=?", (fid, kind))
    if not r:
        return
    if r["state"] in ("written", "linked", "trash"):
        db.x("UPDATE sub_nas SET state='trash', updated_at=? WHERE file_id=? AND kind=?", (db.now(), fid, kind))
    else:
        db.x("DELETE FROM sub_nas WHERE file_id=? AND kind=?", (fid, kind))
    export()


def export():
    ops = []
    for r in db.q("SELECT n.*, f.rel_path FROM sub_nas n JOIN files f ON f.id=n.file_id WHERE n.state IN ('queued','trash')"):
        ops.append({"id": f"{r['file_id']}.{r['kind']}", "op": "write" if r["state"] == "queued" else "trash",
                    "root_key": r["root_key"], "video": r["rel_path"], "target": r["rel"],
                    "src": f"subs/out/{r['file_id']}.{r['kind']}.srt"})
    p = os.path.join(_dir(), "ops.json")
    tmp = f"{p}.{threading.get_ident()}.tmp"   # tệp tạm riêng mỗi luồng (gói ổn định 2: scheduler chạy trên luồng phụ)
    with open(tmp, "w", encoding="utf-8") as fo:
        json.dump({"updated": db.now(), "trash_days": TRASH_DAYS, "ops": ops}, fo, ensure_ascii=False)
    os.replace(tmp, p)


def _rescan(title_id):
    from .library.scanner import ScanBusy, scanner
    t = db.q1("SELECT root_key, rel_dir FROM titles WHERE id=?", (title_id,))
    if not t or not t["rel_dir"] or scanner.progress.get("running"):
        return False
    try:
        scanner.start("quick", (t["root_key"], t["rel_dir"]))
        return True
    except ScanBusy:
        return False


def sync():
    """Đọc trạng thái runner -> cập nhật; quét lại thư mục có phụ đề mới; xong thì ghi lại danh sách việc."""
    try:
        st = json.load(open(os.path.join(_dir(), "state.json"), encoding="utf-8")).get("items") or {}
    except (OSError, ValueError):
        st = {}
    now = db.now()
    rescan = set()
    for r in db.q("SELECT n.*, f.subs FROM sub_nas n JOIN files f ON f.id=n.file_id WHERE n.state NOT IN ('skipped')"):
        s = st.get(f"{r['file_id']}.{r['kind']}") or {}
        key = (r["file_id"], r["kind"])
        if r["state"] == "queued" and s.get("status") in ("written", "skipped", "error") and s.get("target") == r["rel"]:
            db.x("UPDATE sub_nas SET state=?, error=?, updated_at=? WHERE file_id=? AND kind=?",
                 (s["status"], s.get("error"), now, *key))
            if s["status"] == "written":
                rescan.add(r["title_id"])
                try:
                    os.remove(_out(*key))
                except OSError:
                    pass
        elif r["state"] == "written":
            if any(x.get("kind") == "file" and x.get("rel") == r["rel"] for x in json.loads(r["subs"] or "[]")):
                # quét đã thấy phụ đề mới -> kiểm tra lại cờ tiếng Việt của file (bản cộng đồng tính là có Vietsub)
                db.x("UPDATE files SET vi_checked_at=NULL WHERE id=?", (r["file_id"],))
                db.x("UPDATE sub_nas SET state='linked', updated_at=? WHERE file_id=? AND kind=?", (now, *key))
            elif now - r["updated_at"] > 120:
                rescan.add(r["title_id"])
        elif r["state"] == "trash" and s.get("status") == "trashed":
            db.x("DELETE FROM sub_nas WHERE file_id=? AND kind=?", key)
            db.x("UPDATE files SET vi_checked_at=NULL WHERE id=?", (r["file_id"],))
            rescan.add(r["title_id"])
    for tid in rescan:
        _rescan(tid)
    export()


def tick():
    ensure_schema()
    plan()
    sync()

