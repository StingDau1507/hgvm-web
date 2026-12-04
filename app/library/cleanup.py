"""Dọn phim đã xem để tiết kiệm chỗ trên Xpen.

Chỉ áp dụng cho phim TẢI VỀ THEO YÊU CẦU CỦA THÀNH VIÊN (fetch_jobs xong, không phải tồn đọng/nâng cấp) mà trước khi tải
thư viện chưa có file nào của phim đó. Thư viện gốc không bao giờ bị đụng tới.

- Chỉ dọn khi tải lại được chắc chắn: phim phải có ở cloud CHÍNH (TV1K/TV1K1 – của nhà, lâu dài). Các cloud LTTA là đi thuê,
  có thời hạn -> không tính; nguồn AIOStreams (debrid) cũng không tính. Ưu tiên tiếng Việt: bản đang có tiếng Việt thì nguồn
  TV1K cũng phải có tiếng Việt. Không đạt = "hiếm" -> giữ vĩnh viễn.
- Phim phổ biến: mọi người yêu cầu đã xem xong -> giữ thêm KEEP_DAYS ngày kể từ lần xem cuối của bất kỳ ai
  (có người xem lại thì tính lại). Không ai xem trong IDLE_DAYS ngày kể từ khi tải về cũng được dọn.
- Báo Telegram trước NOTICE_DAYS ngày, quản trị bấm "Giữ lại" ở trang Quản Trị. Tới hạn thì kiểm tra lại mọi điều kiện
  (nguồn cloud vẫn còn trong chỉ mục mới) rồi mới giao cho dịch vụ trên host (tools/import_runner.py) CHUYỂN thư mục phim
  vào <ổ>/.hgvm-trash; sau TRASH_DAYS ngày dịch vụ mới xoá hẳn. Trong thời gian đó khôi phục được.
Website chỉ đọc NAS: nó ghi yêu cầu vào data/import/fetch/cleanup.json, dịch vụ kiểm tra lại theo luật riêng rồi làm.
"""
import json
import logging
import os
import re
import threading
import time

from .. import config, db

log = logging.getLogger("hgvm.cleanup")

DEFAULTS = {"enabled": True, "keep_days": 14, "idle_days": 60, "notice_days": 3, "trash_days": 7,
            # dọn thư viện theo dung lượng ổ (libclean.py): vượt hi_pct thì dọn tới lo_pct
            "lib_enabled": True, "hi_pct": 80, "lo_pct": 75, "lib_idle_days": 180, "lib_batch": 40,
            "move_max_pct": 70,  # chuyển phim sang ổ kia khi ổ đó sau khi nhận vẫn ≤ 70%
            "hold_days": 14,     # phim bị dọn giữ chờ (vẫn xem được) – không ai xem trong N ngày mới xoá hẳn
            "move_wait_ltta": True}  # còn phim chờ tải từ LTTA (cloud thuê, có hạn) thì hoãn chuyển ổ – để dành chỗ cho phim tải về     # phim bị dọn giữ chờ (vẫn xem được) – không ai xem trong N ngày mới xoá hẳn
DURABLE = ("TV1K", "TV1K1")  # cloud chính của nhà; LTTA_* là cloud thuê (có hạn) -> không đủ để dọn
INDEX_MAX_AGE = 2 * 86400  # chỉ mục cloud cũ hơn -> chưa kiểm chứng được nguồn, hoãn dọn
_last_tick = [0.0]
_export_lock = threading.Lock()


def settings():
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (db.get_setting("cleanup") or {}).items() if k in DEFAULTS})
    return s


def save_settings(d):
    s = settings()
    for k in ("enabled", "lib_enabled", "move_wait_ltta"):
        if k in d:
            s[k] = bool(d[k])
    for k, lo, hi in (("keep_days", 1, 365), ("idle_days", 7, 3650), ("notice_days", 0, 30), ("trash_days", 1, 60),
                      ("hi_pct", 50, 98), ("lo_pct", 40, 95), ("lib_idle_days", 30, 3650), ("lib_batch", 1, 500),
                      ("move_max_pct", 30, 95), ("hold_days", 1, 365)):
        if k in d:
            s[k] = max(lo, min(hi, int(d[k])))
    if s["lo_pct"] >= s["hi_pct"]:
        raise ValueError("Mức dọn tới phải thấp hơn ngưỡng bắt đầu dọn")
    db.set_setting("cleanup", s)
    return s


# ---------- độ hiếm ----------
def _candidates(kind, tmdb_id):
    r = db.q1("""SELECT candidates FROM requests WHERE kind=? AND tmdb_id=? AND candidates IS NOT NULL
                 ORDER BY resolved_at DESC LIMIT 1""", (kind, tmdb_id))
    try:
        return json.loads(r["candidates"]) if r else None
    except (TypeError, ValueError):
        return None


def _has_vi(c):
    """Nguồn có tiếng Việt: kết quả kiểm tra file thật (vi.ok); nguồn tìm từ trước khi có bước đó -> theo nhãn chất lượng."""
    if isinstance(c.get("vi"), dict):
        return bool(c["vi"].get("ok"))
    q = c.get("quality") or {}
    return bool(q.get("vi_audio") or q.get("vi_subs"))


def rarity(kind, tmdb_id, title_id, verify=False):
    """{rare, count, vi, sources[], why}. verify=True: chỉ tính nguồn còn trong chỉ mục cloud mới + không bị chặn."""
    from . import cloud
    cands = _candidates(kind, tmdb_id)
    have_vi = bool(db.q1("""SELECT 1 FROM titles t WHERE t.id=? AND (t.vi_ok=1 OR EXISTS (SELECT 1 FROM files f WHERE f.title_id=t.id
                            AND f.status='active' AND (f.vi_audio=1 OR f.vi_sub=1)))""", (title_id,)))
    if cands is None:
        return {"rare": True, "count": 0, "vi": have_vi, "sources": [], "why": "Không có dữ liệu nguồn – giữ cho chắc"}
    blocked = cloud.blocked_sources() if verify else {}
    fresh = None
    if verify:
        st = cloud.index_status()
        if time.time() - (st.get("updated") or 0) > INDEX_MAX_AGE:
            return {"rare": True, "count": 0, "vi": have_vi, "sources": [], "unverified": True,
                    "why": "Chỉ mục cloud đã cũ – chưa kiểm chứng được nguồn, hoãn dọn"}
        fresh = {(r["source"], r["rel"]) for r in db.q("SELECT source, rel FROM cloud_items WHERE seen_at>=?",
                                                       (int(st.get("updated") or 0) - 6 * 3600,))}
    usable = []
    for c in cands:
        if not c.get("exact") or c.get("rejected") or (c.get("score") is not None and c["score"] <= -100):
            continue
        if verify and ((c["source"], c["rel"]) not in fresh or f"{c['source']}/{c['rel']}" in blocked):
            continue
        usable.append(c)
    vi = have_vi or any(_has_vi(c) for c in usable)
    pool = [c for c in usable if _has_vi(c)] if vi else usable
    srcs = sorted({c["source"] for c in pool})
    main = [x for x in srcs if x in DURABLE]
    rented = [x for x in srcs if x not in DURABLE]
    tag = "có tiếng Việt " if vi else ""
    if main:
        why = f"Có bản {tag}ở cloud chính {', '.join(main)} – tải lại được"
    elif rented:
        why = f"Chỉ có bản {tag}ở cloud thuê ({', '.join(rented)}) – giữ vĩnh viễn"
    else:
        why = f"Không cloud nào còn bản {tag}– hiếm, giữ vĩnh viễn"
    return {"rare": not main, "count": len(srcs), "vi": vi, "sources": srcs, "main": main, "why": why}


# ---------- đánh giá từng phim ----------
def _family(user_id):
    """Tài khoản + mọi hồ sơ của nó (xem bằng hồ sơ nào cũng tính)."""
    r = db.q1("SELECT id, parent_id FROM users WHERE id=?", (user_id,))
    if not r:
        return []
    acc = r["parent_id"] or r["id"]
    return [x["id"] for x in db.q("SELECT id FROM users WHERE id=? OR parent_id=?", (acc, acc))]


def _finished(uids, t):
    if not uids:
        return False
    q = ",".join("?" * len(uids))
    if t["kind"] == "movie":
        return bool(db.q1(f"SELECT 1 FROM progress WHERE title_id=? AND finished=1 AND user_id IN ({q})", (t["id"], *uids)))
    eps = {r["episode_id"] for r in db.q("""SELECT DISTINCT episode_id FROM files WHERE title_id=? AND status='active'
                                            AND episode_id IS NOT NULL""", (t["id"],))}
    done = {r["episode_id"] for r in db.q(f"SELECT DISTINCT episode_id FROM progress WHERE title_id=? AND finished=1 AND user_id IN ({q})",
                                          (t["id"], *uids))}
    return bool(eps) and eps <= done


def candidates():
    """Mọi phim tải theo yêu cầu thành viên: [{kind, tmdb_id, title_id, ...}] (chưa xét độ hiếm/ngày)."""
    return db.q("""SELECT j.kind, j.tmdb_id, MIN(j.created_at) AS first_job, MAX(j.finished_at) AS fetched_at,
                          MAX(j.backlog) AS any_backlog, MAX(j.upgrade) AS any_upgrade, SUM(j.bytes_total) AS bytes
                   FROM fetch_jobs j WHERE j.status='done' GROUP BY j.kind, j.tmdb_id
                   HAVING SUM(j.backlog=0 AND j.upgrade=0) > 0""")


def evaluate(row, s=None, verify=False):
    """Trạng thái dọn của một phim: state = rare | protected | waiting | scheduled (+ due_at) | gone."""
    s = s or settings()
    kind, tmdb_id = row["kind"], row["tmdb_id"]
    t = db.q1("""SELECT id, kind, tmdb_id, title_vi, title_en, year, root_key, rel_dir, status, keep FROM titles
                 WHERE kind=? AND tmdb_id=? ORDER BY status='active' DESC LIMIT 1""", (kind, tmdb_id))
    out = {"kind": kind, "tmdb_id": tmdb_id, "fetched_at": row["fetched_at"]}
    if not t or t["status"] != "active":
        return {**out, "state": "gone", "why": "Không còn trong thư viện"}
    t = dict(t)
    size = db.q1("SELECT COALESCE(SUM(size),0) FROM files WHERE title_id=? AND status='active'", (t["id"],))[0]
    out.update(title_id=t["id"], title=t["title_vi"] or t["title_en"], year=t["year"], root_key=t["root_key"], rel_dir=t["rel_dir"],
               size=size)

    def prot(why):
        return {**out, "state": "protected", "why": why}

    if t["keep"]:
        return prot("Quản trị chọn giữ lại")
    if row["any_backlog"]:
        return prot("Cũng nằm trong danh sách tồn đọng của quản trị")
    if row["any_upgrade"]:
        return prot("Đã được tải bản nâng cấp – coi như phim của thư viện")
    if db.q1("SELECT 1 FROM fetch_jobs WHERE kind=? AND tmdb_id=? AND status IN ('preparing','queued','copying','importing')", (kind, tmdb_id)):
        return prot("Đang tải thêm")
    # chỉ dọn khi chắc chắn mọi file của phim là do hệ thống tải về và nằm gọn trong một thư mục riêng của phim
    if db.q1("SELECT 1 FROM files WHERE title_id=? AND added_at < ?", (t["id"], row["first_job"] - 3600)):
        return prot("Thư viện đã có phim này trước khi tải – không dọn")
    rel = t["rel_dir"] or ""
    if not t["root_key"] or not re.search(r"\{tmdb-%d\}$" % tmdb_id, rel) or rel.count("/") < 2 \
            or rel.split("/")[0] not in ("Movies", "TV_Shows"):
        return prot("Thư mục phim không theo quy ước {tmdb-ID} – cần dọn tay")
    if db.q1("""SELECT 1 FROM files WHERE title_id=? AND status='active' AND (root_key<>? OR substr(rel_path,1,?)<>?)""",
             (t["id"], t["root_key"], len(rel) + 1, rel + "/")):
        return prot("File của phim nằm ở nhiều thư mục – cần dọn tay")
    if db.q1("SELECT 1 FROM files WHERE title_id<>? AND root_key=? AND substr(rel_path,1,?)=?",
             (t["id"], t["root_key"], len(rel) + 1, rel + "/")):
        return prot("Thư mục có lẫn phim khác – cần dọn tay")
    rar = rarity(kind, tmdb_id, t["id"], verify)
    out["rarity"] = rar
    if rar["rare"]:
        return {**out, "state": "rare", "why": rar["why"]}
    # ai yêu cầu, đã xem xong chưa
    reqs = db.q("SELECT DISTINCT user_id FROM requests WHERE kind=? AND tmdb_id=? AND backlog=0", (kind, tmdb_id))
    fams = [_family(r["user_id"]) for r in reqs]
    all_done = bool(fams) and all(_finished(f, t) for f in fams)
    last = max([row["fetched_at"] or 0]
               + [r[0] or 0 for r in db.q("SELECT MAX(updated_at) FROM progress WHERE title_id=?", (t["id"],))]
               + [r[0] or 0 for r in db.q("SELECT MAX(COALESCE(last_seen, started_at)) FROM plays WHERE title_id=?", (t["id"],))])
    out["last_watch"] = last
    out["requesters"] = len(fams)
    out["finished"] = sum(1 for f in fams if _finished(f, t))
    # còn người để trong "Danh sách của tôi" mà chưa xem xong -> giữ
    for w in db.q("SELECT user_id FROM watchlist WHERE title_id=?", (t["id"],)):
        if not _finished(_family(w["user_id"]), t):
            return {**out, "state": "waiting", "why": "Có người để trong Danh sách nhưng chưa xem xong"}
    if all_done:
        return {**out, "state": "scheduled", "due_at": last + s["keep_days"] * 86400,
                "why": f"Đã xem xong – giữ {s['keep_days']} ngày sau lần xem cuối ({rar['why']})"}
    if time.time() - last > s["idle_days"] * 86400:
        return {**out, "state": "scheduled", "due_at": last + s["idle_days"] * 86400,
                "why": f"Không ai xem {s['idle_days']} ngày ({rar['why']})"}
    return {**out, "state": "waiting", "why": f"Chờ người yêu cầu xem xong ({out['finished']}/{len(fams)})"}


# ---------- giao tiếp với dịch vụ trên host ----------
def _dir():
    d = os.path.join(config.settings.data_dir, "import", "fetch")
    os.makedirs(d, exist_ok=True)
    return d


def export():
    """cleanup.json: việc chuyển vào thùng rác / khôi phục + số ngày giữ trong thùng rác (dịch vụ tự xoá hẳn)."""
    ops = []
    for r in db.q("SELECT * FROM cleanups WHERE scope='member' AND state IN ('queued','restore') ORDER BY id"):
        ops.append({"id": r["id"], "op": "trash" if r["state"] == "queued" else "restore",
                    "root_key": r["root_key"], "rel_dir": r["rel_dir"], "tmdb_id": r["tmdb_id"], "title": r["title"]})
    from . import libclean
    ops += libclean.ops()
    path = os.path.join(_dir(), "cleanup.json")
    with _export_lock:  # luồng lập đề xuất + scheduler cùng ghi
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"updated": db.now(), "trash_days": settings()["trash_days"], "ops": ops}, f, ensure_ascii=False)
        os.replace(tmp, path)


def _mark_missing(r):
    now = db.now()
    pre = r["rel_dir"] + "/"
    db.x("UPDATE files SET status='missing', missing_since=? WHERE root_key=? AND substr(rel_path,1,?)=? AND status='active'",
         (now, r["root_key"], len(pre), pre))
    db.x("""UPDATE titles SET status='missing', missing_since=? WHERE kind=? AND tmdb_id=? AND status IN ('active','review','hidden')
            AND NOT EXISTS (SELECT 1 FROM files f WHERE f.title_id=titles.id AND f.status='active')""", (now, r["kind"], r["tmdb_id"]))
    db.x("UPDATE requests SET status='cleaned', updated_at=? WHERE kind=? AND tmdb_id=? AND status='available'",
         (now, r["kind"], r["tmdb_id"]))


def sync():
    """Đọc cleanup-state.json của dịch vụ -> cập nhật bảng cleanups."""
    try:
        with open(os.path.join(_dir(), "cleanup-state.json"), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return
    changed = False
    for sid, js in (st.get("items") or {}).items():
        r = db.q1("SELECT * FROM cleanups WHERE id=?", (int(sid),))
        if not r:
            continue
        status = js.get("status")
        now = db.now()
        if r["scope"] == "lib":
            from . import libclean
            changed = libclean.sync_item(r, js) or changed
            continue
        if status == "trashed" and r["state"] == "queued":
            db.x("UPDATE cleanups SET state='trashed', trashed_at=?, trash_rel=?, error=NULL, updated_at=? WHERE id=?",
                 (js.get("at") or now, js.get("trash"), now, r["id"]))
            _mark_missing(r)
            log.info("đã chuyển vào thùng rác: %s (%s)", r["title"], r["rel_dir"])
            try:
                from .. import notify
                notify.send("requests", f"🧹 Đã dọn phim (vào thùng rác {settings()['trash_days']} ngày): {r['title']}"
                                        f" – giải phóng {(r['size'] or 0) / 1e9:.1f} GB")
            except Exception:  # noqa
                pass
            changed = True
        elif status == "purged" and r["state"] == "trashed":
            db.x("UPDATE cleanups SET state='purged', purged_at=?, updated_at=? WHERE id=?", (js.get("at") or now, now, r["id"]))
            changed = True
        elif status == "restored" and r["state"] == "restore":
            db.x("UPDATE cleanups SET state='restored', updated_at=? WHERE id=?", (now, r["id"]))
            _reactivate(r)
            changed = True
        elif status == "error" and r["state"] in ("queued", "restore") and js.get("error") != r["error"]:
            # lỗi khi khôi phục: vẫn còn trong thùng rác
            db.x("UPDATE cleanups SET state=?, error=?, updated_at=? WHERE id=?",
                 ("error" if r["state"] == "queued" else "trashed", js.get("error"), now, r["id"]))
            changed = True
    if changed:
        export()


def _reactivate(r):
    """Khôi phục xong: file có lại trên NAS -> bật lại ngay (lượt quét sau tự cập nhật phần còn lại)."""
    root = config.settings.roots.get(r["root_key"])
    now = db.now()
    pre = r["rel_dir"] + "/"
    for f in db.q("SELECT id, rel_path FROM files WHERE root_key=? AND substr(rel_path,1,?)=? AND status='missing'",
                  (r["root_key"], len(pre), pre)):
        if root and os.path.exists(os.path.join(root, f["rel_path"])):
            db.x("UPDATE files SET status='active', missing_since=NULL WHERE id=?", (f["id"],))
    db.x("""UPDATE titles SET status='active', missing_since=NULL WHERE kind=? AND tmdb_id=? AND status='missing'
            AND EXISTS (SELECT 1 FROM files f WHERE f.title_id=titles.id AND f.status='active')""", (r["kind"], r["tmdb_id"]))
    db.x("UPDATE requests SET status='available', updated_at=? WHERE kind=? AND tmdb_id=? AND status='cleaned'",
         (now, r["kind"], r["tmdb_id"]))
    db.x("UPDATE titles SET keep=1 WHERE kind=? AND tmdb_id=?", (r["kind"], r["tmdb_id"]))  # đã khôi phục = muốn giữ


def runner_alive():
    try:
        with open(os.path.join(_dir(), "cleanup-state.json"), encoding="utf-8") as f:
            return time.time() - (json.load(f).get("heartbeat") or 0) < 120
    except (OSError, ValueError):
        return False


def tick(force=False):
    """Gọi mỗi phút từ scheduler; tính lại mỗi giờ."""
    sync()
    if not force and time.time() - _last_tick[0] < 3600:
        return
    _last_tick[0] = time.time()
    s = settings()
    if not s["enabled"]:
        return
    from . import libclean
    libclean.tick(force)
    now = time.time()
    new_notice, to_approve = [], []
    for row in candidates():
        open_ = db.q1("""SELECT * FROM cleanups WHERE kind=? AND tmdb_id=? AND state IN ('notice','proposed','queued','trashed','restore','error')
                         ORDER BY id DESC LIMIT 1""", (row["kind"], row["tmdb_id"]))
        if open_ and open_["state"] in ("proposed", "queued", "trashed", "restore", "error"):
            continue
        ev = evaluate(row, s)
        if ev["state"] != "scheduled":
            if open_:  # có người xem lại / quản trị giữ / thành hiếm -> huỷ lịch
                db.x("UPDATE cleanups SET state='cancelled', reason=?, updated_at=? WHERE id=?", (ev["why"], db.now(), open_["id"]))
            continue
        due = ev["due_at"]
        if not open_:
            if due - s["notice_days"] * 86400 > now:
                continue
            due = max(due, now + s["notice_days"] * 86400)  # luôn báo trước đủ số ngày
            db.x("""INSERT INTO cleanups(kind,tmdb_id,title_id,title,root_key,rel_dir,size,state,reason,rarity,due_at,notified_at,
                    created_at,updated_at) VALUES(?,?,?,?,?,?,?,'notice',?,?,?,?,?,?)""",
                 (row["kind"], row["tmdb_id"], ev["title_id"], ev["title"], ev["root_key"], ev["rel_dir"], ev["size"], ev["why"],
                  json.dumps(ev.get("rarity"), ensure_ascii=False), int(due), db.now(), db.now(), db.now()))
            new_notice.append(ev)
            continue
        due = max(due, open_["notified_at"] + s["notice_days"] * 86400)
        if due > now:
            db.x("UPDATE cleanups SET due_at=?, reason=? WHERE id=?", (int(due), ev["why"], open_["id"]))
            continue
        # tới hạn: kiểm tra lại nguồn trên chỉ mục cloud mới nhất rồi mới giao việc
        ev2 = evaluate(row, s, verify=True)
        if ev2["state"] != "scheduled":
            db.x("UPDATE cleanups SET state='cancelled', reason=?, updated_at=? WHERE id=?", (ev2["why"], db.now(), open_["id"]))
            continue
        if not runner_alive():
            log.info("dọn phim: dịch vụ trên host chưa chạy – hoãn")
            continue
        # tới hạn + kiểm tra lại đạt -> chờ quản trị duyệt (Telegram / trang quản trị) rồi mới giao việc
        db.x("UPDATE cleanups SET state='proposed', reason=?, rarity=?, rel_dir=?, root_key=?, size=?, updated_at=? WHERE id=?",
             (ev2["why"], json.dumps(ev2.get("rarity"), ensure_ascii=False), ev2["rel_dir"], ev2["root_key"], ev2["size"],
              db.now(), open_["id"]))
        to_approve.append(open_["id"])
    if to_approve:
        from . import libclean
        bid = db.x("INSERT INTO clean_batches(scope, state, created_at) VALUES('member', 'proposed', ?)", (db.now(),)).lastrowid
        db.x(f"UPDATE cleanups SET batch=? WHERE id IN ({','.join('?' * len(to_approve))})", (bid, *to_approve))
        text = libclean.batch_text(bid)
        db.x("UPDATE clean_batches SET text=? WHERE id=?", (text, bid))
        libclean._ask(bid, text)
    export()
    if new_notice:
        try:
            from .. import notify
            gb = sum(e["size"] or 0 for e in new_notice) / 1e9
            names = ", ".join(e["title"] for e in new_notice[:8]) + ("…" if len(new_notice) > 8 else "")
            notify.send("requests", f"🧹 Sắp dọn {len(new_notice)} phim đã xem (~{gb:.0f} GB) sau {s['notice_days']} ngày: {names}."
                                    " Muốn giữ phim nào thì vào Quản trị → Yêu cầu phim → Dọn phim → Giữ lại.")
        except Exception:  # noqa
            pass


# ---------- quản trị ----------
def overview():
    s = settings()
    items = []
    seen = set()
    for row in candidates():
        ev = evaluate(row, s)
        if ev["state"] == "gone":
            continue
        c = db.q1("""SELECT * FROM cleanups WHERE kind=? AND tmdb_id=? AND state IN ('notice','proposed','queued','error')
                     ORDER BY id DESC LIMIT 1""", (row["kind"], row["tmdb_id"]))
        if c:
            ev["cleanup"] = {"id": c["id"], "state": c["state"], "due_at": c["due_at"], "error": c["error"]}
        seen.add((row["kind"], row["tmdb_id"]))
        items.append(ev)
    hist = [dict(r) for r in db.q("""SELECT id, kind, tmdb_id, title, size, state, reason, due_at, trashed_at, purged_at, error, updated_at, scope
                                     FROM cleanups WHERE state IN ('trashed','purged','restore','restored') ORDER BY updated_at DESC LIMIT 100""")]
    freed = db.q1("SELECT COALESCE(SUM(size),0) FROM cleanups WHERE state IN ('trashed','purged')")[0]
    order = {"scheduled": 0, "waiting": 1, "rare": 2, "protected": 3}
    items.sort(key=lambda e: (order.get(e["state"], 9), e.get("due_at") or 0))
    from . import libclean
    return {"settings": s, "items": items, "history": hist, "freed": freed, "runner": runner_alive(), "lib": libclean.overview()}


def set_keep(title_id, keep):
    db.x("UPDATE titles SET keep=? WHERE id=?", (int(bool(keep)), title_id))
    if keep:
        db.x("""UPDATE cleanups SET state='cancelled', reason='Quản trị chọn giữ lại', updated_at=? WHERE title_id=?
                AND state IN ('notice','proposed','approved')""", (db.now(), title_id))
        db.x("""UPDATE cleanups SET state='kept', reason='Quản trị chọn giữ lại', updated_at=? WHERE title_id=? AND state='held'""",
             (db.now(), title_id))
    export()


def restore(cid):
    r = db.q1("SELECT * FROM cleanups WHERE id=?", (cid,))
    if not r or r["state"] != "trashed":
        raise ValueError("Chỉ khôi phục được phim còn trong thùng rác")
    db.x("UPDATE cleanups SET state='restore', error=NULL, updated_at=? WHERE id=?", (db.now(), cid))
    export()


def cancel(cid):
    """Huỷ việc đang chờ (notice/queued chưa làm/lỗi)."""
    r = db.q1("SELECT * FROM cleanups WHERE id=?", (cid,))
    if not r or r["state"] not in ("notice", "queued", "error"):
        raise ValueError("Không huỷ được ở trạng thái này")
    db.x("UPDATE cleanups SET state='cancelled', reason='Quản trị huỷ', updated_at=? WHERE id=?", (db.now(), cid))
    if r["title_id"]:
        db.x("UPDATE titles SET keep=1 WHERE id=?", (r["title_id"],))
    export()


def cleaned_keys():
    """{(kind, tmdb_id)} đã bị dọn và chưa có lại trong thư viện – để trang yêu cầu hiện 'Yêu cầu lại'."""
    return {(r["kind"], r["tmdb_id"]) for r in db.q("""SELECT DISTINCT c.kind, c.tmdb_id FROM cleanups c WHERE c.state IN ('trashed','purged')
              AND NOT EXISTS (SELECT 1 FROM titles t WHERE t.kind=c.kind AND t.tmdb_id=c.tmdb_id AND t.status='active')""")}
