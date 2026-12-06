"""Gói ổn định 2 (06/12/2026) – /healthz chậm 1–4,5 s mỗi phút sau gói 1.

Đo thật trên .178 (loopwatch, 06/12 07:21–07:38): vòng scheduler gọi ~15 tác vụ ĐỒNG BỘ ngay trên vòng sự kiện mỗi phút
(youtube.tick -> _api_state đọc + giải JSON 1.535 việc yt.fetch; cloud.sync_state 4,5 s; viet.ingest_detect 4,1 s lúc khởi động)
-> mọi request đứng theo -> healthz p99 1,37 s, max 4,8 s (điều kiện C-7: p99 < 1 s).
Sửa: main.minute_tasks() chạy bằng asyncio.to_thread; _api_state chỉ đọc việc của yêu cầu đang approved/downloading/importing;
youtube.tick ghi có điều kiện trạng thái (luồng phụ có thể chạy xen với handler quản trị); tệp JSON tạm riêng mỗi luồng.
"""
import asyncio
import inspect
import json
import os
import random
import tempfile
import threading
import time

import pytest

from app import config, db, worker_api as wa, youtube

REAL_SLEEP = asyncio.sleep


@pytest.fixture
def fresh(monkeypatch):
    d = tempfile.mkdtemp(prefix="hgvm-st2-")
    monkeypatch.setattr(config.settings, "data_dir", d)
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setenv("HGVM_YT_TRANSPORT", "api")
    db.migrate()
    youtube.ensure_schema()
    wa.ensure_schema()
    db.x("INSERT INTO users(id, username, pw_hash, role, created_at) VALUES(1,'u','x','user',0)")
    yield d


def add_req(rid, vid, decided_at=100, status="approved"):
    db.x("""INSERT INTO yt_requests(id, user_id, kind, yt_id, title, status, decided_at, created_at, updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (rid, 1, "video", vid, "t%d" % rid, status, decided_at, 0, 0))


def add_job(rid, gen, status, path=None, pct=None, err=None):
    jid = db.x("""INSERT INTO jobs(kind, payload, needs, status, result, progress, error, created_at, updated_at)
                  VALUES('yt.fetch', ?, '["yt"]', ?, ?, ?, ?, 0, 0)""",
               (json.dumps({"id": rid, "yt_id": "v%d" % rid, "kind": "video", "gen": gen}), status,
                json.dumps({"path": path}) if path else None, json.dumps({"pct": pct}) if pct is not None else None, err)).lastrowid
    return jid


def old_api_state():
    """Bản CŨ (trước gói 2) – chép nguyên văn để so kết quả."""
    out = {}
    for r in db.q("SELECT * FROM jobs WHERE kind=? AND status<>'cancelled' ORDER BY id", (youtube.YT_JOB,)):
        try:
            p = json.loads(r["payload"] or "{}")
            res = json.loads(r["result"] or "{}") if r["result"] else {}
            prog = json.loads(r["progress"] or "null") if r["progress"] else None
        except ValueError:
            continue
        st = {"running": "downloading", "done": "done", "failed": "error"}.get(r["status"])
        if not st or "id" not in p:
            continue
        js = {"gen": p.get("gen", 0), "status": st, "error": r["error"]}
        if st == "downloading":
            js["progress"] = (prog or {}).get("pct") if isinstance(prog, dict) else None
        if st == "done":
            js["path"] = res.get("path")
        out[str(p["id"])] = js
    return out


# ---------- tái hiện: healthz chậm khi scheduler chạy ----------
MINUTE_TASKS = [("app.backup", "maybe_run"), ("app.notify", "check_nas"), ("app.library.charts", "maybe_refresh"),
                ("app.library.theatrical", "maybe_refresh"), ("app.library.viet", "maybe_audit"),
                ("app.library.discover", "maybe_refresh"), ("app.library.cloud", "maybe_refresh"),
                ("app.library.cloud", "sync_state"), ("app.library.wishes", "fulfill"), ("app.library.aio_fetch", "mark_burned"),
                ("app.library.viet", "ingest_detect"), ("app.subnas", "tick"), ("app.library.aio_fetch", "requeue_failed"),
                ("app.yt_play", "cookie_tick"), ("app.youtube", "tick"), ("app.library.cleanup", "tick")]


def _patch_minute(monkeypatch, slow, seen):
    import importlib
    from app import main
    for mod, name in MINUTE_TASKS:
        monkeypatch.setattr(importlib.import_module(mod), name, lambda *a, **k: None)

    def slow_tick():
        seen.append(threading.get_ident())
        time.sleep(slow)          # như _api_state đọc 1.535 việc / cloud.sync_state 4,5 s đo được trên .178
    monkeypatch.setattr(youtube, "tick", slow_tick)
    monkeypatch.setattr(main.scanner, "start", lambda *a, **k: True)

    async def fast_sleep(sec, *a, **k):
        await REAL_SLEEP(0.01)    # 8 s lúc đầu và 60 s giữa các lượt -> rút ngắn
    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    return main


async def _asgi_get(app, path):
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "headers": [(b"host", b"t")],
             "client": ("192.168.88.5", 1234), "server": ("t", 80), "root_path": ""}
    out = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"] = m["status"]
    await app(scope, receive, send)
    return out.get("status")


def _measure_healthz(main, secs=2.5):
    """Khách ở LUỒNG RIÊNG gửi /healthz mỗi 50 ms vào vòng sự kiện (như curl của chk_web): đo từ lúc gửi tới lúc có trả lời."""
    lat, codes = [], []

    def client(loop, stop):
        while not stop.is_set():
            t0 = time.monotonic()
            fut = asyncio.run_coroutine_threadsafe(_asgi_get(main.app, "/healthz"), loop)
            codes.append(fut.result(timeout=20))
            lat.append(time.monotonic() - t0)
            time.sleep(0.05)

    async def run():
        task = asyncio.create_task(main.scheduler())
        stop = threading.Event()
        th = threading.Thread(target=client, args=(asyncio.get_running_loop(), stop), daemon=True)
        th.start()
        await REAL_SLEEP(secs)
        stop.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        while th.is_alive():          # khách đang chờ trả lời: để vòng sự kiện chạy tiếp tới khi khách xong
            await REAL_SLEEP(0.02)
    asyncio.run(run())
    return lat, codes


def test_repro_healthz_slow_while_scheduler_runs(fresh, monkeypatch):
    """Tác vụ mỗi phút chậm 1,5 s: bản CŨ (chạy trên vòng sự kiện) làm /healthz chờ ≥ 1 s -> test này ĐỎ trước khi sửa.
    Bản mới (luồng phụ): healthz luôn < 0,3 s trong lúc tác vụ chạy."""
    seen = []
    main = _patch_minute(monkeypatch, 1.5, seen)
    lat, codes = _measure_healthz(main)
    assert seen, "scheduler chưa chạy tác vụ mỗi phút"
    assert set(codes) == {200}
    assert max(lat) < 0.3, f"healthz chậm {max(lat):.2f} s trong lúc scheduler chạy tác vụ đồng bộ"


def test_minute_tasks_run_on_worker_thread(fresh, monkeypatch):
    seen = []
    main = _patch_minute(monkeypatch, 0.01, seen)
    loop_tid = []

    async def run():
        loop_tid.append(threading.get_ident())
        t = asyncio.create_task(main.scheduler())
        await REAL_SLEEP(0.3)
        t.cancel()
    asyncio.run(run())
    assert seen and all(tid != loop_tid[0] for tid in seen)


def test_minute_tasks_cover_every_old_task():
    """Đủ 16 tác vụ cũ, chạy tuần tự trong minute_tasks; scheduler không còn gọi trực tiếp tác vụ nào trong số đó."""
    from app import main
    body = inspect.getsource(main.minute_tasks)
    sched = inspect.getsource(main.scheduler)
    for mod, name in MINUTE_TASKS:
        short = mod.rsplit(".", 1)[1]
        assert f"{short}.{name}(" in body, f"{short}.{name} thiếu trong minute_tasks"
        assert f"{short}.{name}(" not in sched, f"{short}.{name} còn chạy trên vòng sự kiện"
    assert "await asyncio.to_thread(minute_tasks)" in sched


# ---------- _api_state chỉ đọc việc cần ----------
def test_api_state_same_result_for_relevant_requests(fresh):
    rnd = random.Random(6122026)
    statuses = ["pending", "approved", "downloading", "importing", "ready", "rejected", "error"]
    for rid in range(1, 301):
        add_req(rid, "v%d" % rid, decided_at=100 + rid % 3, status=rnd.choice(statuses))
        for _ in range(rnd.randint(0, 3)):
            st = rnd.choice(["queued", "running", "done", "failed", "cancelled"])
            add_job(rid, 100 + rnd.randint(0, 3), st, path=f"/m/Video/x{rid}" if st == "done" else None,
                    pct=rnd.randint(0, 99) if st == "running" else None, err="lỗi" if st == "failed" else None)
    db.x("""INSERT INTO jobs(kind, payload, needs, status, created_at, updated_at) VALUES('yt.fetch', '{"yt_id": "x"}', '[]', 'done', 0, 0)""")
    old, new = old_api_state(), youtube._api_state()
    live = {str(r["id"]) for r in db.q("SELECT id FROM yt_requests WHERE status IN ('approved','downloading','importing')")}
    assert set(new) <= live
    for k in live:
        assert new.get(k) == old.get(k), k
    assert len(new) > 20                     # dữ liệu thử có đủ trường hợp


def test_api_state_skips_queued_and_finished_requests(fresh):
    """Như .178 sáng 06/12: 1.136 việc chờ + 397 việc xong của yêu cầu đã 'ready' -> bản mới không đọc dòng nào, nhanh hơn hẳn."""
    for rid in range(1, 1137):
        add_req(rid, "v%d" % rid)
        add_job(rid, 100, "queued")
    for rid in range(2000, 2397):
        add_req(rid, "v%d" % rid, status="ready")
        add_job(rid, 100, "done", path=f"/m/Video/x{rid}")
    add_req(3000, "v3000", status="downloading")
    add_job(3000, 100, "running", pct=42)
    t0 = time.perf_counter(); old = old_api_state(); t_old = time.perf_counter() - t0
    t0 = time.perf_counter(); new = youtube._api_state(); t_new = time.perf_counter() - t0
    assert new == {"3000": {"gen": 100, "status": "downloading", "error": None, "progress": 42}}
    assert len(old) == 398
    assert t_new < t_old / 2, (t_old, t_new)


def test_importing_rescan_still_sees_old_done_job(fresh, monkeypatch):
    """Yêu cầu 'importing' mà lần quét trước bận: tick vẫn thấy đường dẫn việc 'done' để quét lại (như bản cũ)."""
    add_req(1, "v1", status="importing")
    add_job(1, 100, "done", path="/m/Video/x1")
    db.x("UPDATE yt_requests SET updated_at=? WHERE id=1", (db.now() - 600,))
    _quiet_tick(monkeypatch)
    scanned = []
    monkeypatch.setattr(youtube, "_scan", lambda p: scanned.append(p) or True)
    youtube.tick()
    assert scanned == ["/m/Video/x1"]


def _quiet_tick(monkeypatch):
    from app import yt_move, yt_series, yt_trash
    for m, n in [(yt_trash, "sync"), (yt_move, "sync"), (yt_series, "sync"), (youtube, "fill_channels"),
                 (youtube, "prewarm"), (youtube, "batches_tick"), (youtube, "export_queue")]:
        monkeypatch.setattr(m, n, lambda *a, **k: None)


def test_tick_does_not_override_admin_reject(fresh, monkeypatch):
    """Luồng phụ chạy xen với handler: quản trị từ chối yêu cầu ngay sau khi tick đọc dòng -> tick KHÔNG ghi đè, không quét."""
    add_req(1, "v1")
    add_job(1, 100, "done", path="/m/Video/x1")
    _quiet_tick(monkeypatch)
    scanned = []
    monkeypatch.setattr(youtube, "_scan", lambda p: scanned.append(p) or True)
    real_q1 = db.q1

    def q1_then_reject(sql, params=()):
        r = real_q1(sql, params)
        if "FROM yt_requests WHERE id=?" in sql:
            db.x("UPDATE yt_requests SET status='rejected' WHERE id=?", params)   # handler quản trị chen vào
        return r
    monkeypatch.setattr(youtube.db, "q1", q1_then_reject)
    youtube.tick()
    assert db.q1("SELECT status FROM yt_requests WHERE id=1")["status"] == "rejected"
    assert scanned == []


def test_tick_done_flow_unchanged(fresh, monkeypatch):
    add_req(1, "v1")
    add_job(1, 100, "done", path="/m/Video/x1")
    add_req(2, "v2")
    add_job(2, 100, "failed", err="Video unavailable")
    add_req(3, "v3")
    add_job(3, 100, "running", pct=30)
    _quiet_tick(monkeypatch)
    scanned = []
    monkeypatch.setattr(youtube, "_scan", lambda p: scanned.append(p) or True)
    youtube.tick()
    st = {r["id"]: (r["status"], r["progress"]) for r in db.q("SELECT id, status, progress FROM yt_requests")}
    assert st[1][0] == "importing" and st[2][0] == "error" and st[3] == ("downloading", 30)
    assert scanned == ["/m/Video/x1"]


# ---------- ghi JSON đồng thời ----------
def test_write_json_concurrent_threads(tmp_path):
    p = str(tmp_path / "queue.json")
    errs = []

    def w(i):
        try:
            for k in range(200):
                youtube._write_json(p, {"t": i, "k": k, "pad": "x" * 2000})
        except Exception as e:  # noqa
            errs.append(e)
    ths = [threading.Thread(target=w, args=(i,)) for i in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errs
    assert json.load(open(p))["k"] == 199
    assert [f for f in os.listdir(tmp_path) if f.endswith(".tmp")] == []
