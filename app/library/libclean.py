"""Giữ Xpen dưới ngưỡng: CHUYỂN phim sang Xpen kia khi còn chỗ, chỉ DỌN khi cả hai đã gần đầy. Mọi việc chờ quản trị duyệt.

Khi một ổ dùng quá HI_PCT (mặc định 80%), lập đề xuất để (dự kiến) còn LO_PCT (75%):
1. Ổ kia sau khi nhận vẫn ≤ MOVE_MAX_PCT (70%) -> đề xuất CHUYỂN phim sang (không xoá gì). Phim đã chuyển được ghi
   titles.moved_from và sẽ được dọn ĐẦU TIÊN khi ổ nhận tới ngưỡng (chỉ cần có bản tải được trên TV1K).
2. Phần còn thiếu -> đề xuất DỌN phim đủ điều kiện: có bản TƯƠNG ĐƯƠNG trên TV1K/TV1K1 (cùng độ phân giải trở lên, đủ tập,
   giữ tiếng Việt), đọc thử TỪNG FILE trên TV1K tải được (file bị giới hạn tải/bản quyền thì giữ), không ai xem ≥ LIB_IDLE_DAYS
   ngày; không dọn phim bộ đang phát sóng, phim được Giữ / trong Danh sách / đang tải. LTTA (cloud thuê)/AIOStreams: giữ.
Chọn ÍT PHIM NHẤT: mỗi bước lấy phim nhỏ nhất đủ bù phần còn thiếu, không có thì lấy phim lớn nhất.
Đề xuất gửi Telegram (nút Duyệt/Từ chối) + trang Quản trị; chỉ làm sau khi duyệt.
Dọn = chuyển sang Xpen kia (vẫn xem được như thường; ổ kia không đủ chỗ thì để nguyên tại chỗ), giữ chờ HOLD_DAYS ngày:
có người xem -> giữ lại luôn; không ai xem -> kiểm tra lại TV1K rồi mới xoá hẳn. Phim đã xoá vẫn hiện ở Khám phá để tải lại.
Dịch vụ trên host (tools/import_runner.py) làm phần file: rsync sang ổ kia, đổi đường dẫn trong DB rồi mới xoá bản cũ.
"""
import json
import logging
import os
import random
import re
import subprocess
import threading
import time

from .. import config, db
from . import charts, cleanup, cloud, tmdb

log = logging.getLogger("hgvm.libclean")

DURABLE = cleanup.DURABLE
ONGOING = ("Returning Series", "In Production", "Planned", "Pilot")
REJECT_DAYS = 60         # quản trị từ chối -> không đề xuất lại phim đó trong 60 ngày
MAX_READS = 400          # tối đa số file video đọc thử cho một phim
PASS_BUDGET = 30 * 60    # mỗi lượt chọn phim tối đa 30 phút
# thứ tự dọn (chốt 27/11/2026): phim đã chuyển sang -> điểm thấp/chất lượng thấp (không cần chờ ngày) -> phim thường
# (không ai xem ≥ lib_idle_days) -> phim hot nền tảng / bất hủ TMDB (sau cùng, cũng phải không ai xem ≥ lib_idle_days)
LOW_RATING = 5.5         # điểm TMDB dưới mức này (có ≥ LOW_VOTES phiếu) = điểm thấp
LOW_VOTES = 50
LOW_WIDTH = 1200         # bản tốt nhất rộng dưới 1200 px (dưới 720p) = chất lượng thấp
STAR_RATING = 8.0        # "bất hủ": TMDB ≥ 8.0 với ≥ 1.000 phiếu
STAR_VOTES = 1000
HOT_DAYS = 365           # từng vào top bảng xếp hạng nền tảng trong 1 năm = phim hot
_lock = threading.Lock()
_state = {"last": 0, "running": False, "message": None, "at": None}


# ---------- dung lượng ổ ----------
def disk(root_key):
    """(tổng, đã dùng) byte của ổ; None nếu ổ không đọc được / trống (Xpen nguồn yếu hay rớt ổ)."""
    path = config.settings.roots.get(root_key)
    try:
        if not path or not any(n in ("Movies", "TV_Shows") for n in os.listdir(path)):
            return None
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    return total, total - st.f_bfree * st.f_frsize


OPEN_STATES = ("proposed", "approved", "moving", "switching", "deleting_src", "held", "purging", "error")


def _sum(where, params):
    return db.q1(f"SELECT COALESCE(SUM(size),0) FROM cleanups WHERE {where}", params)[0]


def incoming(root_key):
    """Đang/sẽ chuyển tới ổ này (chưa tới nơi)."""
    return _sum("scope='lib' AND dest_root=? AND state IN ('proposed','approved','moving')", (root_key,))


def projected(root_key, used):
    """Dung lượng dự kiến sau khi xong các việc đã lên lịch: trừ phim sẽ rời ổ / đang giữ chờ xoá / phim thành viên sắp dọn,
    cộng phim sắp chuyển tới."""
    out = _sum("scope='lib' AND src_root=? AND state IN ('proposed','approved','moving','switching','deleting_src')", (root_key,))
    held = _sum("scope='lib' AND action='clean' AND root_key=? AND state IN ('held','purging')", (root_key,))
    member = _sum("scope='member' AND root_key=? AND state IN ('notice','proposed','queued','trashed')", (root_key,))
    return used - out - held - member + incoming(root_key)


def pending(root_key):
    d = disk(root_key)
    return (d[1] - projected(root_key, d[1])) if d else 0


def history_since():
    v = db.get_setting("watch_history_since")
    if not v:
        r = db.q1("SELECT MIN(started_at) FROM plays")[0]
        v = int(r or time.time())
        db.set_setting("watch_history_since", v)
    return int(v)


# ---------- chọn phim ----------
def pool(root_key):
    """Phim trên ổ có thư mục ở TV1K/TV1K1 (chưa xét ngày xem/tương đương) – truy vấn rẻ."""
    q = ",".join("?" * len(DURABLE))
    return db.q(f"""SELECT t.id, t.kind, t.tmdb_id, t.title_vi, t.title_en, t.year, t.root_key, t.rel_dir, t.vi_ok, t.moved_from,
          (SELECT COALESCE(SUM(size),0) FROM files f WHERE f.title_id=t.id AND f.status='active') AS size,
          (SELECT MAX(added_at) FROM files f WHERE f.title_id=t.id AND f.status='active') AS added,
          (SELECT MAX(COALESCE(last_seen, started_at)) FROM plays p WHERE p.title_id=t.id) AS last_play,
          (SELECT MAX(updated_at) FROM progress g WHERE g.title_id=t.id) AS last_prog,
          (SELECT COUNT(*) FROM plays p WHERE p.title_id=t.id) AS nplays,
          (SELECT MAX(width) FROM files f WHERE f.title_id=t.id AND f.status='active') AS width,
          t.rating, t.vote_count
        FROM titles t WHERE t.status='active' AND t.keep=0 AND t.root_key=? AND t.tmdb_id IS NOT NULL
          AND EXISTS (SELECT 1 FROM cloud_items c WHERE c.kind=t.kind AND c.tmdb_id=t.tmdb_id AND c.source IN ({q}))
          AND NOT EXISTS (SELECT 1 FROM cleanups x WHERE x.title_id=t.id AND x.state='rejected' AND x.updated_at>?)""",
                (root_key, *DURABLE, db.now() - REJECT_DAYS * 86400))


def move_pool(root_key):
    """Phim chuyển được sang ổ khác (không cần có ở TV1K – chuyển không mất gì)."""
    return db.q("""SELECT t.id, t.kind, t.tmdb_id, t.title_vi, t.title_en, t.year, t.root_key, t.rel_dir, t.moved_from,
          (SELECT COALESCE(SUM(size),0) FROM files f WHERE f.title_id=t.id AND f.status='active') AS size
        FROM titles t WHERE t.status='active' AND t.keep=0 AND t.root_key=? AND t.tmdb_id IS NOT NULL AND t.rel_dir IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM cleanups x WHERE x.title_id=t.id AND x.state='rejected' AND x.updated_at>?)""",
                (root_key, db.now() - REJECT_DAYS * 86400))


def low_reason(r):
    """Điểm TMDB thấp / chất lượng thấp -> dọn trước, không cần chờ ngày không ai xem (None = không thấp)."""
    why = []
    if r.get("rating") is not None and (r.get("vote_count") or 0) >= LOW_VOTES and r["rating"] < LOW_RATING:
        why.append(f"điểm TMDB thấp ({r['rating']:.1f})")
    if r.get("width") and r["width"] < LOW_WIDTH:
        why.append(f"chất lượng thấp ({r['width']} px)")
    return ", ".join(why) or None


def star_reason(r, hot):
    """Phim hot trên nền tảng (1 năm) hoặc bất hủ trên TMDB -> dọn sau cùng."""
    if (r["kind"], r["tmdb_id"]) in hot:
        return "phim hot trên nền tảng"
    if (r.get("rating") or 0) >= STAR_RATING and (r.get("vote_count") or 0) >= STAR_VOTES:
        return f"phim bất hủ TMDB ({r['rating']:.1f})"
    return None


def last_seen(r, since):
    return max(r["last_play"] or 0, r["last_prog"] or 0, r["added"] or 0, since)


def _member_keys():
    return {(r["kind"], r["tmdb_id"]) for r in cleanup.candidates()}


def _dir_problem(t):
    rel = t["rel_dir"] or ""
    if not re.search(r"\{tmdb-%d\}$" % t["tmdb_id"], rel) or rel.count("/") < 2 or rel.split("/")[0] not in ("Movies", "TV_Shows"):
        return "Thư mục phim không theo quy ước {tmdb-ID}"
    if db.q1("""SELECT 1 FROM files WHERE title_id=? AND status='active' AND (root_key<>? OR substr(rel_path,1,?)<>?)""",
             (t["id"], t["root_key"], len(rel) + 1, rel + "/")):
        return "File của phim nằm ở nhiều thư mục"
    if db.q1("SELECT 1 FROM files WHERE title_id<>? AND root_key=? AND substr(rel_path,1,?)=?",
             (t["id"], t["root_key"], len(rel) + 1, rel + "/")):
        return "Thư mục có lẫn phim khác"
    return None


def blockers(t):
    """Lý do không được dọn (None = được) – điều kiện không cần đọc cloud."""
    if t["kind"] == "tv" and not t["rel_dir"]:
        return "Không rõ thư mục"
    if db.q1("""SELECT 1 FROM fetch_jobs WHERE kind=? AND tmdb_id=? AND status IN ('preparing','queued','copying','importing')""",
             (t["kind"], t["tmdb_id"])):
        return "Đang tải bản khác"
    if db.q1("SELECT 1 FROM watchlist WHERE title_id=?", (t["id"],)):
        return "Có người để trong Danh sách"
    if db.q1(f"""SELECT 1 FROM cleanups WHERE kind=? AND tmdb_id=? AND state IN ('notice','queued','trashed','restore',
                 {",".join("?" * len(OPEN_STATES))})""", (t["kind"], t["tmdb_id"], *OPEN_STATES)):
        return "Đã có việc dọn/chuyển"
    if _playing(t["id"]):
        return "Đang có người xem"
    return _dir_problem(t)


def ongoing(t):
    if t["kind"] != "tv":
        return False
    try:
        d = tmdb.get(f"/tv/{t['tmdb_id']}", {"language": "en-US"}, max_age=7 * 86400)
    except Exception:  # noqa – không biết thì coi như còn chiếu (giữ cho chắc)
        return True
    return (d.get("status") or "") in ONGOING or bool(d.get("in_production"))


# ---------- kiểm tra bản trên TV1K ----------
def _res_class(h, w=0):
    h = max(h or 0, int((w or 0) * 9 / 16))
    return 2160 if h >= 1900 else 1080 if h >= 950 else 720 if h >= 650 else 480 if h else None


def nas_info(t):
    files = db.q("""SELECT f.size, f.width, f.height, f.vi_audio, f.vi_sub, e.season, e.episode FROM files f
                    LEFT JOIN episodes e ON e.id=f.episode_id WHERE f.title_id=? AND f.status='active'""", (t["id"],))
    res = max([_res_class(f["height"], f["width"]) or 0 for f in files] or [0]) or None
    eps = {f"S{f['season']:02d}E{f['episode']:02d}" for f in files if f["season"] is not None}
    vi = bool(t["vi_ok"]) or any(f["vi_audio"] or f["vi_sub"] for f in files)
    return {"res": res, "eps": eps, "vi": vi, "size": sum(f["size"] or 0 for f in files),
            "main": max([f["size"] or 0 for f in files] or [0])}


def read_ok(path, size, timeout=60):
    """Đọc 256 KB ở vị trí ngẫu nhiên, bỏ qua bộ nhớ đệm (iflag=direct) -> buộc rclone hỏi Google thật."""
    bs = 256 * 1024
    skip = random.randint(1, max(1, int((size or 0) // bs) - 2))
    try:
        out = subprocess.run(["dd", f"if={path}", f"bs={bs}", "count=1", f"skip={skip}", "iflag=direct", "status=none"],
                             capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)[:200]
    if out.returncode == 0 and len(out.stdout) == bs:
        return True, None
    return False, (out.stderr or b"").decode("utf-8", "replace").strip()[:200] or "đọc không đủ dữ liệu"


def verify(t, deep=True):
    """Bản trên TV1K có tương đương + tải được không. Trả {"ok": True, source, rel, ...} | {"ok": False, why, wait?}."""
    st = cloud.index_status()
    if time.time() - (st.get("updated") or 0) > cleanup.INDEX_MAX_AGE:
        return {"ok": False, "wait": True, "why": "Chỉ mục cloud đã cũ – hoãn"}
    q = ",".join("?" * len(DURABLE))
    items = db.q(f"""SELECT source, rel FROM cloud_items WHERE kind=? AND tmdb_id=? AND source IN ({q}) AND seen_at>=?
                     ORDER BY source DESC""", (t["kind"], t["tmdb_id"], *DURABLE, int(st.get("updated") or 0) - 6 * 3600))
    if not items:
        return {"ok": False, "why": "TV1K không còn thư mục phim này"}
    blocked = cloud.blocked_sources()
    paused = cloud.quota_paused()
    nas = nas_info(t)
    why = []
    for it in items:
        src, rel = it["source"], it["rel"]
        if f"{src}/{rel}" in blocked:
            why.append(f"{src}: thư mục đang bị chặn tải")
            continue
        if src in paused:
            return {"ok": False, "wait": True, "why": f"{src} đang hết quota – hoãn"}
        if not cloud.mounted(src):
            return {"ok": False, "wait": True, "why": f"{src} chưa mount trên máy này – hoãn"}
        try:
            p = cloud.probe(src, rel)
        except OSError as e:
            why.append(f"{src}: không đọc được thư mục ({e.__class__.__name__})")
            continue
        vids = [f for f in p["files"] if f["rel"].lower().endswith(cloud.VIDEO)]
        if not vids:
            why.append(f"{src}: không có file video")
            continue
        if t["kind"] == "tv":
            miss = nas["eps"] - set(p["eps"])
            if miss:
                why.append(f"{src}: thiếu {len(miss)} tập ({', '.join(sorted(miss)[:4])}…)")
                continue
        else:
            cres = p.get("res")
            if nas["res"] and cres and cres < nas["res"]:
                why.append(f"{src}: chỉ có {cres}p (Xpen {nas['res']}p)")
                continue
            if not cres and p["max_file"] < 0.6 * nas["main"]:
                why.append(f"{src}: bản nhẹ hơn nhiều, không rõ độ phân giải")
                continue
        if p["size"] < 0.5 * nas["size"]:
            why.append(f"{src}: dung lượng chỉ {p['size'] / 1e9:.1f}/{nas['size'] / 1e9:.1f} GB")
            continue
        if nas["vi"]:
            try:
                v = cloud.vi_check(t["kind"], t["tmdb_id"], src, rel)
            except Exception as e:  # noqa
                v = {"ok": False, "how": str(e)[:100]}
            if not v.get("ok"):
                why.append(f"{src}: không có tiếng Việt như bản trên Xpen")
                continue
        if deep:
            base = os.path.join(cloud.mount_root(), src, rel)
            bad = None
            for f in vids[:MAX_READS]:
                ok, err = read_ok(os.path.join(base, f["rel"]), f["size"])
                if not ok:
                    bad = (f, err)
                    break
            if bad:
                f, err = bad
                k, _ = cloud.classify_unreadable(src, f"{rel}/{f['rel']}", err, os.path.join(base, f["rel"]))
                if k == "source":
                    return {"ok": False, "wait": True, "why": f"{src} đang hết quota – hoãn"}
                why.append(f"{src}: file {os.path.basename(f['rel'])} không cho tải (giới hạn tải/bản quyền)")
                continue
        return {"ok": True, "source": src, "rel": rel, "videos": len(vids), "read": min(len(vids), MAX_READS) if deep else 0,
                "why": f"Có bản tương đương ở {src}" + (f", đã đọc thử {min(len(vids), MAX_READS)} file" if deep else "")}
    return {"ok": False, "why": "; ".join(why)[:400] or "Không có bản tương đương trên TV1K"}




def _playing(title_id, within=180):
    return bool(db.q1("SELECT 1 FROM plays WHERE title_id=? AND ended_at IS NULL AND COALESCE(last_seen, started_at)>?",
                      (title_id, db.now() - within)))


def _exists_on(root_key, rel):
    path = config.settings.roots.get(root_key)
    return bool(path) and os.path.exists(os.path.join(path, rel))


def pick_fewest(cands, need, ok=lambda c: True, cap=None):
    """Ít phim nhất để bù `need` byte: mỗi bước lấy phim nhỏ nhất đủ bù phần còn thiếu, không có thì lấy phim lớn nhất.
    ok(c) kiểm tra (đắt) chỉ chạy với phim sắp được chọn. cap: tổng tối đa được lấy (chỗ trống ổ nhận)."""
    rest = sorted((c for c in cands if (c["size"] or 0) > 0), key=lambda c: c["size"])
    out, got = [], 0
    while need > 0 and rest:
        room = None if cap is None else cap - got
        fit = [c for c in rest if room is None or c["size"] <= room]
        if not fit:
            break
        cover = [c for c in fit if c["size"] >= need]
        c = cover[0] if cover else fit[-1]
        rest.remove(c)
        if not ok(c):
            continue
        out.append(c)
        got += c["size"]
        need -= c["size"]
    return out, need


# ---------- lập đề xuất (luồng nền, mỗi giờ) ----------
def tick(force=False):
    """Gọi từ cleanup.tick mỗi phút: tiến trình việc đã duyệt (nhanh); lập đề xuất ở luồng nền mỗi giờ."""
    try:
        step()
    except Exception:  # noqa
        log.exception("libclean step")
    if _state["running"] or (not force and time.time() - _state["last"] < 3600):
        return
    _state["last"] = time.time()
    threading.Thread(target=_run_safe, daemon=True, name="libclean").start()


def _run_safe():
    if not _lock.acquire(blocking=False):
        return
    _state["running"] = True
    try:
        purge_checks()
        run()
    except Exception as e:  # noqa
        log.exception("dọn thư viện lỗi")
        _state["message"] = f"Lỗi: {e}"
    finally:
        _state["running"] = False
        _state["at"] = db.now()
        _lock.release()


def ltta_waiting():
    """Số phim còn chờ tải từ LTTA: việc tải LTTA đang chạy/chờ + yêu cầu chưa tải mà chỉ có nguồn khớp ở LTTA."""
    n = db.q1("""SELECT COUNT(*) FROM fetch_jobs WHERE source LIKE 'LTTA%' AND status IN ('preparing','queued','copying','importing')""")[0]
    for r in db.q("SELECT candidates FROM requests WHERE status IN ('pending','approved') AND hold=0 AND candidates LIKE '%LTTA%'"):
        try:
            cs = [c for c in json.loads(r["candidates"] or "[]") if c.get("exact") and not c.get("rejected")]
        except (TypeError, ValueError):
            continue
        if any(c["source"].startswith("LTTA") for c in cs) and not any(c["source"] in DURABLE for c in cs):
            n += 1
    return n


def cancel_batch(bid, why):
    """Huỷ đề xuất chưa duyệt (không tính là từ chối – phim vẫn được đề xuất lại sau)."""
    b = db.q1("SELECT * FROM clean_batches WHERE id=? AND state='proposed'", (bid,))
    if not b:
        return
    now = db.now()
    db.x("UPDATE cleanups SET state='cancelled', reason=?, updated_at=? WHERE batch=? AND state='proposed'", (why, now, bid))
    db.x("UPDATE clean_batches SET state='cancelled', decided_at=?, decided_by='hệ thống' WHERE id=?", (now, bid))
    if b["tg_mid"]:
        from .. import notify
        notify.edit_message(b["tg_mid"], (b["text"] or "") + f"\n\n⏸ Đã huỷ: {why}")
    log.info("huỷ đề xuất #%s: %s", bid, why)


def _others(rk):
    return [x for x in config.settings.roots if x != rk]


def run():
    s = cleanup.settings()
    if not s["enabled"] or not s["lib_enabled"]:
        _state["message"] = "Đang tắt"
        return
    now = time.time()
    since = history_since()
    started = time.time()
    msgs = []
    member = _member_keys()
    disks = {rk: disk(rk) for rk in config.settings.roots}
    wait = ltta_waiting() if s["move_wait_ltta"] else 0
    if wait:
        for b in db.q("""SELECT DISTINCT b.id FROM clean_batches b JOIN cleanups c ON c.batch=b.id
                         WHERE b.scope='lib' AND b.state='proposed' AND c.action='move'"""):
            cancel_batch(b["id"], f"còn {wait} phim chờ tải từ LTTA – hoãn chuyển ổ tới khi tải xong")
    for rk, d in disks.items():
        if not d:
            msgs.append(f"{rk}: không đọc được ổ – bỏ qua")
            continue
        total, used = d
        if used <= s["hi_pct"] / 100 * total:
            continue
        if db.q1("SELECT 1 FROM clean_batches WHERE scope='lib' AND root_key=? AND state='proposed'", (rk,)):
            msgs.append(f"{rk}: đang chờ duyệt đề xuất")
            continue
        need = projected(rk, used) - s["lo_pct"] / 100 * total
        if need <= 0:
            continue
        plan = []  # (row, action, dest)
        # 1) chuyển sang ổ khác còn chỗ (ổ nhận sau khi chuyển ≤ move_max_pct)
        dests = sorted(((o, disks[o]) for o in _others(rk) if disks.get(o)), key=lambda x: x[1][1] / x[1][0])
        if wait and any(s["move_max_pct"] / 100 * ot - (ou + incoming(o)) > 0 for o, (ot, ou) in dests):
            # ổ kia còn chỗ nhận nhưng đang để dành cho phim tải từ LTTA: hoãn chuyển, KHÔNG dọn thay cho chuyển
            msgs.append(f"{rk}: {used / total * 100:.0f}% – hoãn chuyển ổ vì còn {wait} phim chờ tải từ LTTA")
            continue
        for o, (ot, ou) in dests:
            if need <= 0:
                break
            room = s["move_max_pct"] / 100 * ot - (ou + incoming(o))
            if room <= 0:
                continue
            cands = [dict(r) for r in move_pool(rk) if (r["kind"], r["tmdb_id"]) not in member]

            def movable(c, o=o):
                return not blockers(c) and not ongoing(c) and not _exists_on(o, c["rel_dir"])
            got, need = pick_fewest(cands, need, movable, cap=room)
            plan += [(c, "move", o) for c in got]
        # 2) còn thiếu: dọn. Phim từng được chuyển sang ổ này dọn trước (chỉ cần có bản tải được trên TV1K)
        if need > 0:
            taken = {c["id"] for c, _, _ in plan}
            rows = [dict(r) for r in pool(rk) if (r["kind"], r["tmdb_id"]) not in member and r["id"] not in taken]
            hot = charts.hot_keys(HOT_DAYS)
            first, low, rest, stars = [], [], [], []
            for r in rows:
                idle = now - last_seen(r, since) >= s["lib_idle_days"] * 86400
                r["star"] = star_reason(r, hot)
                r["low"] = None if r["star"] else low_reason(r)
                if r["moved_from"]:
                    first.append(r)
                elif r["low"]:
                    low.append(r)  # điểm thấp/chất lượng thấp: không cần chờ ngày không ai xem
                elif idle:
                    (stars if r["star"] else rest).append(r)
            checked = {}

            def cleanable(c):
                if time.time() - started > PASS_BUDGET or blockers(c) or ongoing(c):
                    return False
                v = verify(c)
                checked[c["id"]] = v
                return v["ok"]
            for group in (first, low, rest, stars):
                if need <= 0:
                    break
                got, need = pick_fewest(group, need, cleanable)
                for c in got:
                    # giữ chờ ở ổ khác nếu còn chỗ dưới ngưỡng dọn của ổ đó (vẫn xem được), không thì giữ tại chỗ
                    hold = next((o for o, (ot, ou) in dests
                                 if ou + incoming(o) + sum(x["size"] for x, a, dd in plan if dd == o) + c["size"]
                                 <= (s["hi_pct"] - 2) / 100 * ot and not _exists_on(o, c["rel_dir"])), None)
                    plan.append((c, "clean", hold))
                    c["verify"] = checked.get(c["id"])
        if plan:
            propose(rk, total, used, plan, s)
        if need > 0:
            msgs.append(f"{rk}: {used / total * 100:.0f}% – chưa đủ phim đủ điều kiện để xuống {s['lo_pct']}% (còn thiếu ~{need / 1e12:.1f} TB)")
    _state["message"] = "; ".join(msgs) or None
    cleanup.export()


def _gb(b):
    return f"{b / 1e12:.1f} TB" if b >= 1e12 else f"{b / 1e9:.0f} GB"


def propose(rk, total, used, plan, s):
    now = db.now()
    bid = db.x("INSERT INTO clean_batches(scope, root_key, state, created_at) VALUES('lib', ?, 'proposed', ?)", (rk, now)).lastrowid
    for c, action, dest in plan:
        title = c["title_vi"] or c["title_en"]
        v = c.get("verify") or {}
        if action == "move":
            why = f"Ổ {rk} {used / total * 100:.0f}% – chuyển sang {dest} (không xoá)"
        else:
            why = (f"Ổ {rk} {used / total * 100:.0f}% – " + ("phim đã từng được chuyển sang, dọn trước · " if c.get("moved_from") else "")
                   + (f"{c['low']}, dọn trước · " if c.get("low") and not c.get("moved_from") else "")
                   + (f"{c['star']}, dọn sau cùng · " if c.get("star") and not c.get("moved_from") else "")
                   + (v.get("why") or "") + (f" · giữ chờ ở {dest}" if dest else " · giữ chờ tại chỗ"))
        db.x("""INSERT INTO cleanups(kind,tmdb_id,title_id,title,root_key,rel_dir,size,state,reason,rarity,created_at,updated_at,
                scope,source,action,batch,src_root,dest_root) VALUES(?,?,?,?,?,?,?,'proposed',?,?,?,?,'lib',?,?,?,?,?)""",
             (c["kind"], c["tmdb_id"], c["id"], title, rk, c["rel_dir"], c["size"], why, json.dumps(v, ensure_ascii=False) if v else None,
              now, now, v.get("source"), action, bid, rk, dest))
    text = batch_text(bid)
    db.x("UPDATE clean_batches SET text=? WHERE id=?", (text, bid))
    _ask(bid, text)


def batch_text(bid):
    b = db.q1("SELECT * FROM clean_batches WHERE id=?", (bid,))
    rows = db.q("SELECT * FROM cleanups WHERE batch=? ORDER BY action DESC, size DESC", (bid,))
    s = cleanup.settings()
    lines = []
    if b["scope"] == "member":
        lines.append(f"🧹 Đề xuất dọn {len(rows)} phim thành viên đã xem xong (vào thùng rác {s['trash_days']} ngày):")
        lines += [f"• {r['title']} – {_gb(r['size'] or 0)}" for r in rows[:40]]
    else:
        d = disk(b["root_key"])
        lines.append(f"💾 Ổ {b['root_key']} " + (f"{d[1] / d[0] * 100:.1f}%" if d else "") + f" (ngưỡng {s['hi_pct']}% → {s['lo_pct']}%). Đề xuất:")
        mv = [r for r in rows if r["action"] == "move"]
        cl = [r for r in rows if r["action"] == "clean"]
        if mv:
            lines.append(f"\n📦 CHUYỂN sang {mv[0]['dest_root']} (không xoá, vẫn xem bình thường): {len(mv)} phim · {_gb(sum(r['size'] or 0 for r in mv))}")
            lines += [f"• {r['title']} – {_gb(r['size'] or 0)}" for r in mv[:30]] + ([f"… và {len(mv) - 30} phim nữa"] if len(mv) > 30 else [])
        if cl:
            lines.append(f"\n🧹 DỌN {len(cl)} phim · {_gb(sum(r['size'] or 0 for r in cl))} – đã có bản tải được trên TV1K; giữ chờ {s['hold_days']} ngày"
                         " (vẫn xem được), không ai xem mới xoá hẳn:")
            lines += [f"• {r['title']} – {_gb(r['size'] or 0)}" + (f" (giữ chờ ở {r['dest_root']})" if r["dest_root"] else "") for r in cl[:30]]
            lines += [f"… và {len(cl) - 30} phim nữa"] if len(cl) > 30 else []
    lines.append("\nBấm Duyệt để thực hiện, hoặc vào Quản trị → Dọn phim để duyệt/bỏ từng phim.")
    return "\n".join(lines)


def _ask(bid, text):
    from .. import notify
    mid = notify.send_buttons(text, [[("✅ Duyệt", f"cb:{bid}:ok"), ("❌ Từ chối", f"cb:{bid}:no")]])
    if mid:
        db.x("UPDATE clean_batches SET tg_mid=? WHERE id=?", (mid, bid))
    _listen()


def _listen():
    from .. import notify
    notify.on_callback("cb", _tg_decide, lambda: bool(db.q1("SELECT 1 FROM clean_batches WHERE state='proposed'")))


def _tg_decide(arg, who):
    bid, _, ok = arg.partition(":")
    return decide(int(bid), ok == "ok", who)


def decide(bid, ok, who, only=None):
    """Duyệt/từ chối một đề xuất. only: danh sách id cleanups được duyệt (còn lại bị bỏ)."""
    b = db.q1("SELECT * FROM clean_batches WHERE id=?", (bid,))
    if not b:
        raise ValueError("Không có đề xuất này")
    if b["state"] != "proposed":
        return f"Đề xuất #{bid} đã được xử lý trước đó"
    now = db.now()
    rows = db.q("SELECT id FROM cleanups WHERE batch=? AND state='proposed'", (bid,))
    n = 0
    for r in rows:
        yes = ok and (only is None or r["id"] in only)
        st = ("queued" if b["scope"] == "member" else "approved") if yes else "rejected"
        db.x("UPDATE cleanups SET state=?, approved_at=?, approved_by=?, updated_at=? WHERE id=?",
             (st, now if yes else None, who, now, r["id"]))
        n += yes
    db.x("UPDATE clean_batches SET state=?, decided_at=?, decided_by=? WHERE id=?", ("approved" if n else "rejected", now, who, bid))
    db.audit("cleanup_decide", None, {"batch": bid, "ok": bool(n), "n": n, "by": who})
    from .. import notify
    res = f"✅ Đã duyệt {n}/{len(rows)} việc ({who})" if n else f"❌ Đã từ chối ({who})"
    if b["tg_mid"]:
        notify.edit_message(b["tg_mid"], (b["text"] or "") + "\n\n" + res)
    step()
    cleanup.export()
    return res


# ---------- tiến trình việc đã duyệt (mỗi phút) ----------
def step():
    s = cleanup.settings()
    now = db.now()
    changed = False
    for c in db.q("SELECT * FROM cleanups WHERE scope='lib' AND state='approved'"):
        if c["dest_root"]:
            db.x("UPDATE cleanups SET state='moving', updated_at=? WHERE id=?", (now, c["id"]))
        else:  # giữ chờ tại chỗ
            db.x("UPDATE cleanups SET state='held', held_at=?, hold_until=?, updated_at=? WHERE id=?",
                 (now, now + s["hold_days"] * 86400, now, c["id"]))
        changed = True
    for c in db.q("SELECT * FROM cleanups WHERE scope='lib' AND state='switching'"):
        if not _playing(c["title_id"]):  # không ai đang mở file cũ -> cho xoá bản ở ổ cũ
            db.x("UPDATE cleanups SET state='deleting_src', updated_at=? WHERE id=?", (now, c["id"]))
            changed = True
    for c in db.q("SELECT * FROM cleanups WHERE scope='lib' AND state='held'"):
        if watched_since(c["title_id"], c["held_at"]):
            db.x("UPDATE cleanups SET state='kept', reason=?, updated_at=? WHERE id=?",
                 ("Có người xem trong thời gian giữ chờ – giữ lại", now, c["id"]))
            changed = True
    if changed:
        cleanup.export()
    if db.q1("SELECT 1 FROM clean_batches WHERE state='proposed'"):
        _listen()


def watched_since(title_id, t0):
    return bool(db.q1("SELECT 1 FROM plays WHERE title_id=? AND COALESCE(last_seen, started_at)>?", (title_id, t0 or 0))
                or db.q1("SELECT 1 FROM progress WHERE title_id=? AND updated_at>?", (title_id, t0 or 0)))


def purge_checks():
    """Hết hạn giữ chờ, không ai xem: kiểm tra lại bản TV1K (đọc thử từng file) rồi mới cho xoá hẳn."""
    now = db.now()
    for c in db.q("SELECT * FROM cleanups WHERE scope='lib' AND state='held' AND hold_until<=?", (now,)):
        if watched_since(c["title_id"], c["held_at"]):
            continue  # step() sẽ chuyển sang 'kept'
        t = db.q1("SELECT * FROM titles WHERE id=?", (c["title_id"],))
        if not t or t["status"] != "active" or t["root_key"] != c["root_key"] or t["rel_dir"] != c["rel_dir"]:
            db.x("UPDATE cleanups SET state='kept', reason='Phim đã đổi chỗ – không xoá', updated_at=? WHERE id=?", (now, c["id"]))
            continue
        if t["keep"]:
            db.x("UPDATE cleanups SET state='kept', reason='Quản trị chọn giữ lại', updated_at=? WHERE id=?", (now, c["id"]))
            continue
        v = verify(dict(t))
        if not v["ok"]:
            if v.get("wait"):
                continue
            db.x("UPDATE cleanups SET state='kept', reason=?, updated_at=? WHERE id=?", ("Không xoá: " + v["why"], now, c["id"]))
            continue
        if not cleanup.runner_alive():
            return
        db.x("UPDATE cleanups SET state='purging', rarity=?, updated_at=? WHERE id=?", (json.dumps(v, ensure_ascii=False), now, c["id"]))
    cleanup.export()


def ops():
    """Việc giao cho dịch vụ trên host (ghi vào cleanup.json)."""
    out = []
    for r in db.q("SELECT * FROM cleanups WHERE scope='lib' AND state IN ('moving','deleting_src','purging') ORDER BY id"):
        base = {"id": r["id"], "rel_dir": r["rel_dir"], "tmdb_id": r["tmdb_id"], "title": r["title"], "size": r["size"] or 0}
        if r["state"] == "moving":
            out.append({**base, "op": "move", "src_root": r["src_root"], "dst_root": r["dest_root"]})
        elif r["state"] == "deleting_src":
            out.append({**base, "op": "delete_src", "src_root": r["src_root"], "dst_root": r["root_key"]})
        else:
            out.append({**base, "op": "purge", "root_key": r["root_key"]})
    return out


def sync_item(r, js):
    """Kết quả từ dịch vụ trên host cho việc scope='lib'. Trả True nếu có đổi."""
    st, now = js.get("status"), db.now()
    if st == "copied" and r["state"] == "moving":
        _switch(r)
        db.x("UPDATE cleanups SET state='switching', root_key=?, updated_at=? WHERE id=?", (r["dest_root"], now, r["id"]))
        return True
    if st == "src_deleted" and r["state"] == "deleting_src":
        pre = r["rel_dir"] + "/"
        # lượt quét trong lúc chờ xoá có thể đã thêm lại dòng cho bản cũ -> bỏ, giữ phim ở ổ mới
        db.x("DELETE FROM files WHERE root_key=? AND substr(rel_path,1,?)=? AND title_id=?", (r["src_root"], len(pre), pre, r["title_id"]))
        db.x("UPDATE titles SET root_key=?, rel_dir=? WHERE id=?", (r["root_key"], r["rel_dir"], r["title_id"]))
        if r["action"] == "move":
            db.x("UPDATE cleanups SET state='moved', updated_at=? WHERE id=?", (now, r["id"]))
        else:
            hd = cleanup.settings()["hold_days"]
            db.x("UPDATE cleanups SET state='held', held_at=?, hold_until=?, updated_at=? WHERE id=?", (now, now + hd * 86400, now, r["id"]))
        return True
    if st == "purged" and r["state"] == "purging":
        db.x("UPDATE cleanups SET state='purged', purged_at=?, updated_at=? WHERE id=?", (js.get("at") or now, now, r["id"]))
        cleanup._mark_missing(r)
        try:
            from .. import notify
            notify.send("requests", f"🧹 Đã xoá hẳn (giữ chờ hết hạn, không ai xem): {r['title']} – giải phóng {_gb(r['size'] or 0)} trên {r['root_key']}."
                                    " Muốn xem lại thì Yêu cầu ở mục Khám phá (tải lại từ TV1K).")
        except Exception:  # noqa
            pass
        return True
    if st == "error" and r["state"] in ("moving", "deleting_src", "purging") and js.get("error") != r["error"]:
        db.x("UPDATE cleanups SET state='error', error=?, updated_at=? WHERE id=?", (js.get("error"), now, r["id"]))
        return True
    return False


def _switch(r):
    """Bản ở ổ mới đã đủ: chuyển file/phim trong DB sang ổ mới (giữ nguyên id -> tiến độ xem, phụ đề… không đổi)."""
    src, dst, rel = r["src_root"], r["dest_root"], r["rel_dir"]
    pre = rel + "/"
    n = len(pre)
    # lượt quét có thể đã thấy bản mới và thêm dòng trùng -> bỏ dòng mới, giữ dòng cũ (có lịch sử)
    db.x("DELETE FROM files WHERE root_key=? AND substr(rel_path,1,?)=? AND title_id=?", (dst, n, pre, r["title_id"]))
    db.x("UPDATE files SET root_key=?, status='active', missing_since=NULL WHERE root_key=? AND substr(rel_path,1,?)=?", (dst, src, n, pre))
    db.x("UPDATE titles SET root_key=?, moved_from=?, moved_at=?, status='active', missing_since=NULL WHERE id=?",
         (dst, src, db.now(), r["title_id"]))
    log.info("đã chuyển %s: %s -> %s", rel, src, dst)


# ---------- quản trị ----------
def overview():
    s = cleanup.settings()
    since = history_since()
    now = time.time()
    disks = []
    for rk in config.settings.roots:
        d = disk(rk)
        row = {"root": rk, "ok": bool(d)}
        if d:
            total, used = d
            pj = projected(rk, used)
            rows = pool(rk)
            idle = [r for r in rows if now - last_seen(r, since) >= s["lib_idle_days"] * 86400]
            first = db.q1("SELECT COUNT(*), COALESCE(SUM((SELECT SUM(size) FROM files f WHERE f.title_id=t.id AND f.status='active')),0)"
                          " FROM titles t WHERE t.root_key=? AND t.moved_from IS NOT NULL AND t.status='active'", (rk,))
            row.update(total=total, used=used, pct=round(used / total * 100, 1), after=round(pj / total * 100, 1),
                       over=used > s["hi_pct"] / 100 * total, pool=len(rows), pool_size=sum(r["size"] or 0 for r in rows),
                       idle=len(idle), idle_size=sum(r["size"] or 0 for r in idle), moved_in=first[0], moved_in_size=first[1],
                       room=max(0, s["move_max_pct"] / 100 * total - used - incoming(rk)),
                       need=max(0, pj - s["lo_pct"] / 100 * total))
        disks.append(row)
    items = [dict(r) for r in db.q(f"""SELECT id, kind, tmdb_id, title_id, title, root_key, src_root, dest_root, size, state, action, batch,
                                       reason, error, source, held_at, hold_until, approved_by, updated_at FROM cleanups
                                       WHERE scope='lib' AND (state IN ({",".join("?" * len(OPEN_STATES))}) OR updated_at>?)
                                       ORDER BY batch DESC, action DESC, size DESC LIMIT 300""", (*OPEN_STATES, db.now() - 30 * 86400))]
    batches = [dict(b) for b in db.q("SELECT * FROM clean_batches WHERE state='proposed' OR created_at>? ORDER BY id DESC LIMIT 20",
                                     (db.now() - 30 * 86400,))]
    return {"disks": disks, "items": items, "batches": batches, "history_since": since, "ltta_waiting": ltta_waiting(),
            "first_due": since + s["lib_idle_days"] * 86400, "running": _state["running"], "message": _state["message"], "at": _state["at"]}
