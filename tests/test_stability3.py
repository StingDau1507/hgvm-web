"""Gói ổn định 3 (06/12/2026) – web đứng trong lúc runner home chạy (10:14–10:44, loopwatch 7 lần/10 phút, healthz p99 1,0 s).

Đo thật trên .178: (1) worker_api.claim 1,4–3,8 s, worker_channels.pull 1,0–1,9 s, admin requests_all 2,3 s chạy NGAY TRÊN vòng
sự kiện; (2) mỗi lượt nhập tự động từ cloud (~2 phút) kéo theo một lượt quét nhanh CẢ thư viện 15–25 s CPU (importer._watch).
Sửa: (b) handler worker đọc body trên vòng sự kiện, phần DB/tệp chạy run_in_threadpool; route() nhận hàm thường -> cả kiểm quyền
và handler chạy luồng phụ (các API quản trị trang Quản trị tự làm mới); (a) gom lượt quét sau nhập tự động: tối đa 1/10 phút.
"""
import asyncio
import json
import threading
import time

import pytest

from app import config, db, importer, security, web, worker_api as wa, worker_channels as wc

REAL_SLEEP = asyncio.sleep


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(security, "is_admin_net", lambda ip: True)
    db.migrate()
    wa.ensure_schema()
    db.x("INSERT INTO users(id, username, pw_hash, role, created_at) VALUES(1,'ad','x','admin',0)")
    yield tmp_path


def W(name, caps=None):
    tok = wa.create_worker(name, caps or {})
    return wa.worker_by_token(tok), tok


# ---------- nhận việc nguyên tử ----------
def test_claim_atomic_many_threads(fresh):
    """6 worker, mỗi worker một luồng (kết nối DB riêng) nhận liên tục: mỗi việc đúng MỘT worker, không sót việc nào."""
    ids = [wa.enqueue("yt.fetch", {"i": i}) for i in range(300)]
    ws = [W("w%d" % i)[0] for i in range(6)]
    got, errs = {}, []
    start = threading.Barrier(len(ws))

    def run(w):
        db._local.conn = None
        start.wait()
        mine = []
        try:
            while True:
                j = wa.claim(w)
                if not j:
                    break
                mine.append(j["id"])
                time.sleep(0.001)   # nhường GIL: không để một luồng nhận hết (câu kiểm tranh chấp chập chờn)
        except Exception as e:  # noqa
            errs.append(repr(e))
        got[w["name"]] = mine

    ths = [threading.Thread(target=run, args=(w,)) for w in ws]
    [t.start() for t in ths]
    [t.join(60) for t in ths]
    assert not errs, errs
    allc = [i for v in got.values() for i in v]
    assert sorted(allc) == sorted(ids)                       # không trùng, không sót
    assert sum(1 for v in got.values() if v) >= 2            # thật sự có tranh chấp giữa các luồng
    for name, v in got.items():
        wid = next(w["id"] for w in ws if w["name"] == name)
        for i in v:
            r = db.q1("SELECT status, worker_id, attempts FROM jobs WHERE id=?", (i,))
            assert (r["status"], r["worker_id"], r["attempts"]) == ("running", wid, 1)


# ---------- gọi ASGI từ luồng khách (như curl / worker thật) ----------
async def _asgi(app, method, path, body=None, headers=()):
    raw = json.dumps(body).encode() if body is not None else b""
    hs = [(b"host", b"t"), (b"content-type", b"application/json")] + [(k.encode(), v.encode()) for k, v in headers]
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "headers": hs,
             "client": ("192.168.88.5", 1234), "server": ("t", 80), "root_path": ""}
    out = {"body": b""}
    sent = [False]

    async def receive():
        if not sent[0]:
            sent[0] = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await REAL_SLEEP(3600)

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"] = m["status"]
        elif m["type"] == "http.response.body":
            out["body"] += m.get("body", b"")
    await app(scope, receive, send)
    return out["status"], (json.loads(out["body"]) if out["body"] else None)


def _load(secs, callers):
    """callers: hàm(loop) chạy lặp ở luồng riêng (gọi API chậm); song song đo /healthz mỗi 50 ms. Trả độ trễ healthz."""
    from app import main
    lat, stop = [], threading.Event()

    def healthz(loop):
        while not stop.is_set():
            t0 = time.monotonic()
            st, _ = asyncio.run_coroutine_threadsafe(_asgi(main.app, "GET", "/healthz"), loop).result(timeout=30)
            assert st == 200
            lat.append(time.monotonic() - t0)
            time.sleep(0.05)

    def loop_caller(fn, loop):
        while not stop.is_set():
            fn(loop)

    async def run():
        loop = asyncio.get_running_loop()
        ths = [threading.Thread(target=loop_caller, args=(c, loop), daemon=True) for c in callers]
        ths.append(threading.Thread(target=healthz, args=(loop,), daemon=True))
        [t.start() for t in ths]
        await REAL_SLEEP(secs)
        stop.set()
        while any(t.is_alive() for t in ths):
            await REAL_SLEEP(0.02)
    asyncio.run(run())
    return lat


def _call(method, path, body=None, tok=None):
    from app import main
    hs = [("authorization", "Bearer " + tok)] if tok else []

    def f(loop):
        return asyncio.run_coroutine_threadsafe(_asgi(main.app, method, path, body, hs), loop).result(timeout=60)
    return f


def test_repro_claim_does_not_block_loop(fresh, monkeypatch):
    """claim chậm 1,2 s (chờ khoá DB / tranh CPU với luồng quét như 10:24–10:37): bản CŨ chạy trên vòng sự kiện -> healthz
    chờ ≥ 1 s (test ĐỎ trước khi sửa). Bản mới: healthz < 0,3 s, 2 worker giả gọi liên tục."""
    real = wa.claim

    def slow(*a, **k):
        time.sleep(1.2)
        return real(*a, **k)
    monkeypatch.setattr(wa, "claim", slow)
    _, t1 = W("w1")
    _, t2 = W("w2")
    for i in range(50):
        wa.enqueue("yt.fetch", {"i": i})
    hits = []

    def caller(tok):
        f = _call("POST", "/api/worker/claim", {"kinds": ["yt.fetch"]}, tok)
        return lambda loop: hits.append(f(loop)[0])
    lat = _load(2.6, [caller(t1), caller(t2)])
    assert hits and set(hits) == {200}
    assert max(lat) < 0.3, f"healthz chờ {max(lat):.2f} s trong lúc worker nhận việc"


def test_repro_pull_does_not_block_loop(fresh, monkeypatch):
    """pull kênh chậm 1,2 s (đọc tệp khi CPU bận, đo 1,0–1,9 s): vòng sự kiện không được chờ."""
    real = wc.pull

    def slow(*a, **k):
        time.sleep(1.2)
        return real(*a, **k)
    monkeypatch.setattr(wc, "pull", slow)
    w, tok = W("w1", {"nas_write": True})
    wa.enqueue(wc.kind_of("yt-admin"), {"name": "yt-admin"}, needs=wc.CHANNELS["yt-admin"]["needs"])
    assert wa.claim(w)["kind"] == "channel:yt-admin"
    hits = []
    f = _call("POST", "/api/worker/channel/yt-admin/pull", {"have": {}}, tok)
    lat = _load(2.6, [lambda loop: hits.append(f(loop)[0])])
    assert hits and set(hits) == {200}
    assert max(lat) < 0.3, f"healthz chờ {max(lat):.2f} s trong lúc worker kéo tệp"


def test_repro_admin_poll_does_not_block_loop(fresh, monkeypatch):
    """Trang Quản trị tự làm mới (/api/admin/requests 2,3 s đo 10:28): kiểm quyền + handler chạy luồng phụ."""
    def slow_user(request):
        time.sleep(1.2)
        return {"id": 1, "role": "admin", "username": "ad", "display_name": None}
    monkeypatch.setattr(web, "_load_user", slow_user)
    hits = []
    f = _call("GET", "/api/admin/requests")
    lat = _load(2.6, [lambda loop: hits.append(f(loop)[0])])
    assert hits and set(hits) == {200}
    assert max(lat) < 0.3, f"healthz chờ {max(lat):.2f} s trong lúc trang Quản trị làm mới"


def test_claim_atomic_through_api_three_workers(fresh):
    """3 worker giả gọi /api/worker/claim cùng lúc (nay chạy song song trên các luồng phụ): không nhận trùng, nhận hết."""
    from app import main
    n = 90
    ids = {wa.enqueue("yt.fetch", {"i": i}) for i in range(n)}
    toks = [W("w%d" % i)[1] for i in range(3)]
    got, lock = [], threading.Lock()

    async def run():
        loop = asyncio.get_running_loop()

        def worker(tok):
            while True:
                st, b = asyncio.run_coroutine_threadsafe(
                    _asgi(main.app, "POST", "/api/worker/claim", {}, [("authorization", "Bearer " + tok)]), loop).result(timeout=60)
                assert st == 200
                if not b["job"]:
                    return
                with lock:
                    got.append((tok, b["job"]["id"]))
        ths = [threading.Thread(target=worker, args=(t,), daemon=True) for t in toks]
        [t.start() for t in ths]
        while any(t.is_alive() for t in ths):
            await REAL_SLEEP(0.01)
    asyncio.run(run())
    jids = [j for _, j in got]
    assert len(jids) == n and set(jids) == ids
    assert db.q1("SELECT COUNT(*) FROM jobs WHERE attempts<>1")[0] == 0


def test_worker_errors_still_mapped(fresh):
    """Lỗi trong luồng phụ vẫn ra đúng mã HTTP (401 token sai, 409 việc không thuộc worker – runner 5g dựa vào 409)."""
    from app import main
    w, tok = W("w1")
    _, tok2 = W("w2")
    j = wa.enqueue("yt.fetch")
    assert wa.claim(w)["id"] == j

    async def run():
        r1 = await _asgi(main.app, "POST", "/api/worker/claim", {}, [("authorization", "Bearer sai")])
        r2 = await _asgi(main.app, "POST", f"/api/worker/jobs/{j}/complete", {}, [("authorization", "Bearer " + tok2)])
        r3 = await _asgi(main.app, "POST", f"/api/worker/jobs/{j}/heartbeat", {"progress": {"pct": 5}}, [("authorization", "Bearer " + tok)])
        r4 = await _asgi(main.app, "POST", f"/api/worker/jobs/{j}/complete", {"result": {"path": "/x"}}, [("authorization", "Bearer " + tok)])
        r5 = await _asgi(main.app, "POST", f"/api/worker/jobs/{j}/complete", {}, [("authorization", "Bearer " + tok)])
        return r1, r2, r3, r4, r5
    r1, r2, r3, r4, r5 = asyncio.run(run())
    assert r1[0] == 401 and r2[0] == 409 and r2[1]["code"] == "lease_lost"
    assert r3[0] == 200 and r4[0] == 200 and r5[0] == 409
    r = db.q1("SELECT status, result FROM jobs WHERE id=?", (j,))
    assert r["status"] == "done" and json.loads(r["result"]) == {"path": "/x"}


def test_sync_route_runs_off_loop_and_maps_errors():
    loop_tid, seen = [], []

    @web.route("public")
    def ok_h(request):
        seen.append(threading.get_ident())
        return web.ok({"x": 1})

    @web.route("public")
    def bad_h(request):
        raise web.ApiError(418, "ấm trà")

    async def run():
        loop_tid.append(threading.get_ident())
        req = type("R", (), {"method": "GET", "headers": {}})()
        return await ok_h(req), await bad_h(req)
    a, b = asyncio.run(run())
    assert seen and seen[0] != loop_tid[0] and ok_h.offloaded
    assert a.status_code == 200 and b.status_code == 418 and json.loads(b.body)["error"] == "ấm trà"


POLLED_ADMIN = ["/api/admin/overview", "/api/admin/tunnel", "/api/admin/users/{id:int}/stats", "/api/admin/fetch", "/api/admin/yt",
                "/api/admin/yt/trash", "/api/admin/requests", "/api/admin/subfind", "/api/admin/subtr", "/api/admin/import",
                "/api/admin/errors", "/api/admin/workers"]
WORKER = ["/api/worker/hello", "/api/worker/claim", "/api/worker/jobs/{id:int}/heartbeat", "/api/worker/jobs/{id:int}/complete",
          "/api/worker/jobs/{id:int}/fail", "/api/worker/jobs/{id:int}/release", "/api/worker/channel/{name}/pull",
          "/api/worker/channel/{name}/push", "/api/worker/channel/{name}/ack"]


def test_polled_admin_and_worker_routes_offloaded():
    """Mọi API trang Quản trị tự làm mới (admin.jsx useInterval/setInterval) và mọi API worker đều chạy luồng phụ."""
    from app import main
    by = {}
    for r in main.app.routes:
        if getattr(r, "path", None):
            by.setdefault(r.path, []).append(r)
    for p in POLLED_ADMIN + WORKER:
        assert p in by, p
        for r in by[p]:
            if p in POLLED_ADMIN and "GET" not in (r.methods or ()):
                continue
            assert getattr(r.endpoint, "offloaded", False), p
    for p in POLLED_ADMIN:   # hàm thường = chỉ GET (không đọc body được trên luồng phụ)
        for r in by[p]:
            if not __import__("inspect").iscoroutinefunction(r.endpoint.__wrapped__):
                assert set(r.methods) <= {"GET", "HEAD"}, p


# ---------- (a) gom lượt quét sau nhập tự động ----------
def _simulate(events, gap=600, horizon=1800, busy=()):
    """events: [(giây, trigger)] lượt nhập xong; vòng _watch mỗi 5 s. Trả các mốc bắt đầu quét."""
    pending, last_scan, scans = None, float("-inf"), []
    ev = sorted(events)
    for t in range(0, horizon + 1, 5):
        while ev and ev[0][0] <= t:
            pending = importer.note_finished(pending, {"trigger": ev.pop(0)[1], "finished_at": t})
        if importer.scan_due(pending, last_scan, t, gap) and t not in busy:
            scans.append(t)
            pending, last_scan = None, t
    return scans


def test_auto_imports_coalesced():
    # runner tải từ cloud mỗi ~2 phút trong 30 phút (16 lượt như 10:14–10:50): trước đây 16 lượt quét cả thư viện
    ev = [(i * 120, "cloud") for i in range(16)]
    scans = _simulate(ev)
    assert len(scans) <= 4 and scans[0] == 0
    assert all(b - a >= 600 for a, b in zip(scans, scans[1:]))
    # lượt nhập cuối vẫn được quét (không bỏ sót phim mới): lượt quét cuối sau lượt nhập cuối
    assert scans[-1] >= ev[-1][0]


def test_manual_import_scans_now_and_busy_retries():
    assert _simulate([(0, "cloud"), (100, "admin")]) == [0, 100]           # người bấm -> quét ngay dù chưa đủ 10 phút
    assert _simulate([(0, "cloud"), (100, "cloud")], horizon=700) == [0, 600]
    assert _simulate([(0, "cron")], busy=(0, 5, 10)) == [15]               # đang quét (ScanBusy) -> thử lại vòng sau
    assert _simulate([]) == []


def test_watch_uses_coalescing():
    import inspect
    src = inspect.getsource(importer._watch)
    assert "note_finished(pending, last)" in src and "scan_due(pending, last_scan, time.monotonic())" in src
    assert importer.AUTO_TRIGGERS == ("cloud", "cron") and importer.SCAN_GAP == 600
    assert "for _ in range(120)" not in src
