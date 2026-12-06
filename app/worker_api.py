"""Hàng đợi việc cho worker (GĐ B – docs/ha-plan.md trên máy .178).

Worker (mini PC, vuminh-home, chính .178) KHÔNG đụng file SQLite qua mạng: kéo việc qua API của đầu não.
- Xác thực: header `Authorization: Bearer <token>` (token riêng mỗi worker, DB chỉ lưu sha256) + IP trong mạng quản trị
  (LAN/NetBird). Không dùng cookie nên không cần header CSRF.
- Mỗi worker khai khả năng (caps), ví dụ {"vaapi": true, "gpu_nvenc": true, "wan_ips": ["192.168.88.221"],
  "nas_write": true, "cloud_mounts": ["LTTA_New"], "yt_cookies": true}.
- Mỗi việc có `needs`: danh sách khả năng bắt buộc. "x" = caps["x"] có giá trị đúng; "x=v" = caps["x"] == v
  hoặc v nằm trong danh sách caps["x"].
- Việc được nhận có lease LEASE_SEC giây; worker gửi heartbeat để gia hạn. Hết lease → việc về hàng đợi (worker chết).
- Lỗi: thử lại sau 60 s × số lần đã thử, tối đa max_attempts; hết lượt → failed.
Ở chế độ dự phòng (HGVM_STANDBY) StandbyGuard trả 503 cho mọi POST /api/worker/* – worker chỉ làm việc với đầu não.

Tạo token (chạy trong container đầu não):  python3 -m app.worker_api create <tên> ['{"vaapi": true}']
"""
import hashlib
import json
import secrets
import sys

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.routing import Route

from . import db, security
from .web import ApiError, body, ip_of, ok, route

LEASE_SEC = 120
CLAIM_HOOKS = []   # gọi trước mỗi lần worker nhận việc (vd worker_channels.ensure_channels: tạo lại kênh nếu thiếu)
RETRY_BASE_SEC = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS workers (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    caps TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    version TEXT,
    created_at INTEGER NOT NULL,
    last_seen_at INTEGER,
    last_ip TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    needs TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'queued',      -- queued | running | done | failed | cancelled
    priority INTEGER NOT NULL DEFAULT 100,      -- nhỏ hơn = làm trước
    dedupe_key TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    not_before INTEGER NOT NULL DEFAULT 0,
    worker_id INTEGER REFERENCES workers(id),
    lease_until INTEGER,
    progress TEXT,
    result TEXT,
    error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS jobs_pick ON jobs(status, priority, id);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe_key) WHERE dedupe_key IS NOT NULL AND status IN ('queued', 'running')
"""


def ensure_schema():
    for stmt in SCHEMA.strip().split(";"):
        if stmt.strip():
            db.x(stmt)


def _hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def _j(v, default):
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


# ---------- quản lý worker ----------
def create_worker(name, caps=None):
    """Tạo worker, trả token (chỉ hiện một lần)."""
    tok = "hw_" + secrets.token_urlsafe(32)
    db.x("INSERT INTO workers(name, token_hash, caps, created_at) VALUES(?,?,?,?)",
         (name, _hash(tok), json.dumps(caps or {}), db.now()))
    return tok


def revoke_worker(name):
    """Thu hồi worker: token hết dùng được ngay (xác thực chỉ nhận enabled=1). Việc đang giữ tự về hàng đợi khi hết lease
    (LEASE_SEC) như worker chết. Trả số worker vừa bị tắt (0 = không có / đã thu hồi)."""
    return db.x("UPDATE workers SET enabled=0 WHERE name=? AND enabled=1", (name,)).rowcount


SEEN_EVERY = 30   # giây


def worker_by_token(tok):
    if not tok:
        return None
    r = db.q1("SELECT * FROM workers WHERE token_hash=? AND enabled=1", (_hash(tok),))
    return dict(r) if r else None


def caps_ok(needs, caps):
    for n in needs or []:
        k, eq, v = str(n).partition("=")
        have = caps.get(k)
        if not eq:
            if not have:
                return False
        elif not (have == v or (isinstance(have, list) and v in have)):
            return False
    return True


# ---------- hàng đợi ----------
def enqueue(kind, payload=None, needs=(), priority=100, dedupe_key=None, max_attempts=3, not_before=0):
    """Xếp việc; dedupe_key trùng với việc đang chờ/chạy -> trả id việc cũ."""
    now = db.now()
    if dedupe_key:
        r = db.q1("SELECT id FROM jobs WHERE dedupe_key=? AND status IN ('queued','running')", (dedupe_key,))
        if r:
            return r["id"]
    cur = db.x("""INSERT INTO jobs(kind, payload, needs, priority, dedupe_key, max_attempts, not_before, created_at, updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?)""",
               (kind, json.dumps(payload or {}), json.dumps(list(needs)), priority, dedupe_key, max_attempts,
                not_before, now, now))
    return cur.lastrowid


def requeue_expired(now=None):
    now = now or db.now()
    return db.x("""UPDATE jobs SET status='queued', worker_id=NULL, lease_until=NULL, updated_at=?,
                   error=COALESCE(error,'') || CASE WHEN error IS NULL OR error='' THEN '' ELSE ' | ' END || 'mất lease (worker im lặng)'
                   WHERE status='running' AND lease_until < ?""", (now, now)).rowcount


def job_dict(r):
    d = dict(r)
    d["payload"] = _j(d.get("payload"), {})
    d["needs"] = _j(d.get("needs"), [])
    d["progress"] = _j(d.get("progress"), None)
    d["result"] = _j(d.get("result"), None)
    return d


def claim(worker, kinds=None):
    """Nhận một việc khớp khả năng worker (giao dịch IMMEDIATE: hai worker không nhận trùng)."""
    caps = _j(worker.get("caps"), {}) if isinstance(worker.get("caps"), str) else (worker.get("caps") or {})
    now = db.now()
    with db.tx():
        requeue_expired(now)
        sql = "SELECT * FROM jobs WHERE status='queued' AND not_before<=?"
        params = [now]
        if kinds:
            sql += " AND kind IN (%s)" % ",".join("?" * len(kinds))
            params += list(kinds)
        for r in db.q(sql + " ORDER BY priority, id LIMIT 200", params):
            if caps_ok(_j(r["needs"], []), caps):
                db.x("""UPDATE jobs SET status='running', worker_id=?, lease_until=?, attempts=attempts+1,
                        started_at=?, updated_at=? WHERE id=?""",
                     (worker["id"], now + LEASE_SEC, now, now, r["id"]))
                return job_dict(db.q1("SELECT * FROM jobs WHERE id=?", (r["id"],)))
    return None


def _own(worker, job_id):
    r = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not r:
        raise ApiError(404, "Không có việc này")
    if r["status"] != "running" or r["worker_id"] != worker["id"]:
        raise ApiError(409, "Việc không còn thuộc worker này (mất lease hoặc đã xong)", "lease_lost")
    return r


def heartbeat(worker, job_id, progress=None):
    _own(worker, job_id)
    now = db.now()
    db.x("UPDATE jobs SET lease_until=?, progress=COALESCE(?, progress), updated_at=? WHERE id=?",
         (now + LEASE_SEC, json.dumps(progress) if progress is not None else None, now, job_id))
    return now + LEASE_SEC


def complete(worker, job_id, result=None):
    _own(worker, job_id)
    now = db.now()
    db.x("""UPDATE jobs SET status='done', result=?, lease_until=NULL, finished_at=?, updated_at=? WHERE id=?""",
         (json.dumps(result or {}), now, now, job_id))


def fail(worker, job_id, error, retry=True):
    r = _own(worker, job_id)
    now = db.now()
    if retry and r["attempts"] < r["max_attempts"]:
        db.x("""UPDATE jobs SET status='queued', worker_id=NULL, lease_until=NULL, error=?, not_before=?, updated_at=?
                WHERE id=?""", (str(error)[:2000], now + RETRY_BASE_SEC * r["attempts"], now, job_id))
        return "queued"
    db.x("UPDATE jobs SET status='failed', error=?, lease_until=NULL, finished_at=?, updated_at=? WHERE id=?",
         (str(error)[:2000], now, now, job_id))
    return "failed"


def release(worker, job_id, delay=0):
    """Trả việc về hàng đợi KHÔNG tính một lần thử (vd bị chặn bot YouTube: nghỉ rồi tải lại)."""
    _own(worker, job_id)
    now = db.now()
    db.x("""UPDATE jobs SET status='queued', worker_id=NULL, lease_until=NULL, attempts=MAX(attempts-1,0),
            not_before=?, updated_at=? WHERE id=?""", (now + max(0, int(delay)), now, job_id))


def cancel(job_id, reason="huỷ"):
    """Huỷ việc chờ/đang chạy (đầu não). Worker đang làm sẽ nhận 409 ở heartbeat kế tiếp và dừng."""
    db.x("""UPDATE jobs SET status='cancelled', error=?, lease_until=NULL, finished_at=?, updated_at=?
            WHERE id=? AND status IN ('queued','running')""", (reason, db.now(), db.now(), job_id))


# ---------- API ----------
def _worker(request: Request):
    if not security.is_admin_net(ip_of(request)):
        raise ApiError(403, "API worker chỉ mở trong mạng nhà/NetBird")
    h = request.headers.get("authorization") or ""
    w = worker_by_token(h[7:].strip() if h.lower().startswith("bearer ") else "")
    if not w:
        raise ApiError(401, "Token worker không hợp lệ")
    # ghi "lần cuối thấy" tối đa 1 lần / SEEN_EVERY giây (hoặc khi đổi IP): lời gọi này chạy TRÊN vòng sự kiện, mỗi
    # lệnh ghi phải chờ khoá DB khi luồng nền đang ghi -> trước đây mọi heartbeat/pull đều ghi (gói ổn định 05/12/2026)
    now, ip = db.now(), ip_of(request)
    if now - (w.get("last_seen_at") or 0) >= SEEN_EVERY or w.get("last_ip") != ip:
        db.x("UPDATE workers SET last_seen_at=?, last_ip=? WHERE id=?", (now, ip, w["id"]))
    return w


# Gói ổn định 3 (06/12/2026): mọi lời gọi worker đọc body trên vòng sự kiện (await), còn phần DB (xác thực token, nhận/gia hạn/
# chốt việc) chạy trên LUỒNG PHỤ. Trước đây claim (đọc tới 200 việc chờ + giao dịch) chạy ngay trên vòng sự kiện và làm web đứng
# 1,4–3,8 s khi luồng quét giữ CPU. claim vẫn nguyên tử: BEGIN IMMEDIATE trên kết nối riêng của từng luồng (db.conn()).
def _hello(request, b):
    w = _worker(request)
    caps = b.get("caps")
    if isinstance(caps, dict):
        db.x("UPDATE workers SET caps=?, version=? WHERE id=?", (json.dumps(caps), str(b.get("version") or "")[:40], w["id"]))
    return ok({"id": w["id"], "name": w["name"], "lease_sec": LEASE_SEC})


def _claim(request, b):
    w = _worker(request)
    kinds = b.get("kinds")
    for hook in CLAIM_HOOKS:
        hook()
    job = claim(w, kinds if isinstance(kinds, list) and kinds else None)
    return ok({"job": job})


def _heartbeat(request, b):
    w = _worker(request)
    return ok({"lease_until": heartbeat(w, request.path_params["id"], b.get("progress"))})


def _complete(request, b):
    w = _worker(request)
    complete(w, request.path_params["id"], b.get("result"))
    return ok()


def _fail(request, b):
    w = _worker(request)
    return ok({"status": fail(w, request.path_params["id"], b.get("error") or "lỗi không rõ", b.get("retry", True) is not False)})


def _release(request, b):
    w = _worker(request)
    release(w, request.path_params["id"], min(int(b.get("delay") or 0), 3600))
    return ok()


def offload(sync_fn):
    """Handler worker: đọc body trên vòng sự kiện, phần còn lại (DB) trên luồng phụ."""
    @route("public", csrf=False)
    async def handler(request):
        b = await body(request)
        return await run_in_threadpool(sync_fn, request, b)
    handler.__name__ = "api" + sync_fn.__name__
    handler.offloaded = True
    return handler


api_hello = offload(_hello)
api_claim = offload(_claim)
api_heartbeat = offload(_heartbeat)
api_complete = offload(_complete)
api_fail = offload(_fail)
api_release = offload(_release)


@route("admin")
def admin_overview(request):
    ws = [dict(r) for r in db.q("SELECT id, name, caps, enabled, version, last_seen_at, last_ip FROM workers ORDER BY name")]
    for w in ws:
        w["caps"] = _j(w["caps"], {})
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    recent = [job_dict(r) for r in db.q("SELECT * FROM jobs ORDER BY updated_at DESC LIMIT 50")]
    return ok({"workers": ws, "counts": counts, "jobs": recent})


routes = [
    Route("/api/worker/hello", api_hello, methods=["POST"]),
    Route("/api/worker/claim", api_claim, methods=["POST"]),
    Route("/api/worker/jobs/{id:int}/heartbeat", api_heartbeat, methods=["POST"]),
    Route("/api/worker/jobs/{id:int}/complete", api_complete, methods=["POST"]),
    Route("/api/worker/jobs/{id:int}/fail", api_fail, methods=["POST"]),
    Route("/api/worker/jobs/{id:int}/release", api_release, methods=["POST"]),
    Route("/api/admin/workers", admin_overview),
]


if __name__ == "__main__":  # python3 -m app.worker_api create <tên> ['{"caps": ...}'] | revoke <tên> | list
    if len(sys.argv) >= 3 and sys.argv[1] == "create":
        ensure_schema()
        print(create_worker(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}))
    elif len(sys.argv) == 3 and sys.argv[1] == "revoke":
        ensure_schema()
        n = revoke_worker(sys.argv[2])
        print(f"đã thu hồi {sys.argv[2]}" if n else f"không có worker đang bật tên {sys.argv[2]}")
        sys.exit(0 if n else 1)
    elif len(sys.argv) == 2 and sys.argv[1] == "list":   # không in token (DB chỉ có sha256)
        ensure_schema()
        for r in db.q("SELECT name, enabled, last_seen_at, last_ip FROM workers ORDER BY name"):
            print(r["name"], "bật" if r["enabled"] else "ĐÃ THU HỒI", r["last_seen_at"] or "-", r["last_ip"] or "-")
    else:
        print(__doc__)
        sys.exit(2)
