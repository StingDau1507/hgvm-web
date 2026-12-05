"""Hàng đợi việc worker (GĐ B): nhận theo khả năng, lease, heartbeat, hết lease, thử lại, dedupe, API + xác thực."""
import json
import os
import tempfile

import pytest

from app import config, db, worker_api as wa


@pytest.fixture
def fresh(monkeypatch):
    d = tempfile.mkdtemp(prefix="hgvm-wa-")
    monkeypatch.setattr(config.settings, "data_dir", d)
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    wa.ensure_schema()
    yield d


def W(name, caps):
    tok = wa.create_worker(name, caps)
    return wa.worker_by_token(tok), tok


def test_caps_ok():
    caps = {"vaapi": True, "gpu_nvenc": False, "wan_ips": ["192.168.88.221"], "site": "home"}
    assert wa.caps_ok([], caps)
    assert wa.caps_ok(["vaapi"], caps)
    assert not wa.caps_ok(["gpu_nvenc"], caps)
    assert not wa.caps_ok(["khong_co"], caps)
    assert wa.caps_ok(["wan_ips=192.168.88.221", "site=home"], caps)
    assert not wa.caps_ok(["wan_ips=192.168.88.222"], caps)


def test_claim_matches_caps_and_priority(fresh):
    a, _ = W("mini", {"vaapi": True})
    g, _ = W("home", {"vaapi": True, "gpu_nvenc": True})
    j_gpu = wa.enqueue("transcode", {"f": 1}, needs=["gpu_nvenc"])
    j_low = wa.enqueue("yt", {"v": 1}, priority=200)
    j_hi = wa.enqueue("yt", {"v": 2}, priority=10)
    got = wa.claim(a)
    assert got["id"] == j_hi and got["payload"] == {"v": 2} and got["status"] == "running"
    assert wa.claim(a)["id"] == j_low
    assert wa.claim(a) is None                       # việc GPU không giao cho máy không có GPU
    assert wa.claim(g)["id"] == j_gpu
    assert wa.claim(g, kinds=["yt"]) is None


def test_lease_expiry_requeues(fresh, monkeypatch):
    a, _ = W("a", {})
    b, _ = W("b", {})
    j = wa.enqueue("yt")
    assert wa.claim(a)["id"] == j
    t = db.now()
    monkeypatch.setattr(db, "now", lambda: t + wa.LEASE_SEC + 1)
    got = wa.claim(b)                                # worker a im lặng -> việc về hàng đợi -> b nhận
    assert got["id"] == j and got["worker_id"] == b["id"] and got["attempts"] == 2
    with pytest.raises(wa.ApiError) as e:
        wa.heartbeat(a, j)                           # a không còn giữ việc
    assert e.value.status == 409


def test_heartbeat_extends_and_complete(fresh, monkeypatch):
    a, _ = W("a", {})
    j = wa.enqueue("yt")
    wa.claim(a)
    t = db.now()
    monkeypatch.setattr(db, "now", lambda: t + 100)
    assert wa.heartbeat(a, j, {"pct": 50}) == t + 100 + wa.LEASE_SEC
    monkeypatch.setattr(db, "now", lambda: t + 200)  # quá lease ban đầu nhưng đã gia hạn
    assert wa.requeue_expired() == 0
    wa.complete(a, j, {"path": "/x"})
    r = wa.job_dict(db.q1("SELECT * FROM jobs WHERE id=?", (j,)))
    assert r["status"] == "done" and r["result"] == {"path": "/x"} and r["progress"] == {"pct": 50}


def test_fail_retry_then_failed(fresh, monkeypatch):
    a, _ = W("a", {})
    j = wa.enqueue("yt", max_attempts=2)
    wa.claim(a)
    assert wa.fail(a, j, "mạng lỗi") == "queued"
    assert wa.claim(a) is None                       # chờ not_before (giãn cách)
    t = db.now()
    monkeypatch.setattr(db, "now", lambda: t + wa.RETRY_BASE_SEC + 1)
    assert wa.claim(a)["id"] == j
    assert wa.fail(a, j, "vẫn lỗi") == "failed"
    j2 = wa.enqueue("yt")
    wa.claim(a)
    assert wa.fail(a, j2, "lỗi cố định", retry=False) == "failed"


def test_dedupe(fresh):
    a, _ = W("a", {})
    j = wa.enqueue("yt", {"v": 1}, dedupe_key="yt:abc")
    assert wa.enqueue("yt", {"v": 1}, dedupe_key="yt:abc") == j
    wa.claim(a)
    assert wa.enqueue("yt", dedupe_key="yt:abc") == j   # đang chạy vẫn tính là trùng
    wa.complete(a, j)
    assert wa.enqueue("yt", dedupe_key="yt:abc") != j   # xong rồi thì xếp mới được


def test_token_and_disabled(fresh):
    a, tok = W("a", {})
    assert wa.worker_by_token(tok)["name"] == "a"
    assert wa.worker_by_token("hw_sai") is None and wa.worker_by_token("") is None
    assert db.q1("SELECT token_hash FROM workers WHERE name='a'")["token_hash"] != tok  # chỉ lưu sha256
    db.x("UPDATE workers SET enabled=0 WHERE id=?", (a["id"],))
    assert wa.worker_by_token(tok) is None


def test_http_api(fresh, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from app import security
    monkeypatch.setattr(security, "is_admin_net", lambda ip: True)
    _, tok = W("mini", {})
    c = TestClient(Starlette(routes=wa.routes))
    H = {"Authorization": "Bearer " + tok}
    assert c.post("/api/worker/claim", json={}).status_code == 401
    assert c.post("/api/worker/claim", json={}, headers={"Authorization": "Bearer hw_sai"}).status_code == 401
    r = c.post("/api/worker/hello", json={"caps": {"vaapi": True}, "version": "1"}, headers=H).json()
    assert r["name"] == "mini" and r["lease_sec"] == wa.LEASE_SEC
    jid = wa.enqueue("yt", {"v": 9}, needs=["vaapi"])
    job = c.post("/api/worker/claim", json={"kinds": ["yt"]}, headers=H).json()["job"]
    assert job["id"] == jid and job["payload"] == {"v": 9}
    assert c.post(f"/api/worker/jobs/{jid}/heartbeat", json={"progress": {"pct": 10}}, headers=H).status_code == 200
    assert c.post(f"/api/worker/jobs/{jid}/complete", json={"result": {"ok": 1}}, headers=H).status_code == 200
    assert c.post(f"/api/worker/jobs/{jid}/heartbeat", json={}, headers=H).status_code == 409
    monkeypatch.setattr(security, "is_admin_net", lambda ip: False)
    assert c.post("/api/worker/claim", json={}, headers=H).status_code == 403


def test_standby_blocks_worker_api(monkeypatch):
    from app import main
    from tests.test_standby import call, ok_app
    monkeypatch.setattr(config.settings, "standby", True)
    assert call(main.StandbyGuard(ok_app), "POST", "/api/worker/claim") == 503
    assert call(main.StandbyGuard(ok_app), "GET", "/api/admin/workers") == 503


def test_revoke(fresh, monkeypatch):
    """Thu hồi theo tên: token hết dùng được ngay (HTTP 401), worker khác không bị ảnh hưởng; việc đang giữ về hàng đợi khi hết lease."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from app import security
    monkeypatch.setattr(security, "is_admin_net", lambda ip: True)
    _, tok = W("home", {"yt": True})
    _, tok2 = W("mini", {"yt": True})
    c = TestClient(Starlette(routes=wa.routes))
    H = {"Authorization": "Bearer " + tok}
    jid = wa.enqueue("yt", {}, needs=["yt"])
    assert c.post("/api/worker/claim", json={"kinds": ["yt"]}, headers=H).json()["job"]["id"] == jid
    assert wa.revoke_worker("home") == 1
    assert wa.revoke_worker("home") == 0 and wa.revoke_worker("khong-co") == 0
    assert c.post("/api/worker/hello", json={}, headers=H).status_code == 401
    assert c.post(f"/api/worker/jobs/{jid}/heartbeat", json={}, headers=H).status_code == 401
    assert wa.worker_by_token(tok2)["name"] == "mini"
    now = db.now()
    monkeypatch.setattr(db, "now", lambda: now + wa.LEASE_SEC + 1)   # hết lease -> mini nhận lại được
    H2 = {"Authorization": "Bearer " + tok2}
    assert c.post("/api/worker/claim", json={"kinds": ["yt"]}, headers=H2).json()["job"]["id"] == jid


def test_cli_create_revoke_list_no_token_leak(fresh):
    """CLI: create in token (chỉ khi tạo – C-5a ghi thẳng vào file 600), list không in token/sha, revoke trả mã 0/1."""
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, HGVM_DATA_DIR=fresh, PYTHONPATH=root)
    run = lambda *a: subprocess.run([sys.executable, "-m", "app.worker_api", *a], cwd=root, env=env, capture_output=True, text=True)
    r = run("create", "home", '{"yt": true}')
    tok = r.stdout.strip()
    assert r.returncode == 0 and tok.startswith("hw_") and len(tok) > 40
    lst = run("list")
    assert lst.returncode == 0 and "home bật" in lst.stdout and tok not in lst.stdout
    h = db.q1("SELECT token_hash FROM workers WHERE name='home'")
    assert h and h["token_hash"] not in lst.stdout
    assert run("revoke", "home").returncode == 0
    assert "ĐÃ THU HỒI" in run("list").stdout
    assert run("revoke", "home").returncode == 1


def test_client_brain_connect_ip(monkeypatch):
    """NX1: HGVM_BRAIN_CONNECT -> nối TCP tới IP đã cho (không phân giải tên), SNI vẫn là tên trong URL."""
    import socket
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import hgvm_worker
    seen = {}

    def fake_conn(addr, timeout=None, *a, **k):
        seen["addr"] = addr
        raise ConnectionRefusedError("thử")
    monkeypatch.setattr(socket, "create_connection", fake_conn)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("không được phân giải tên"))
    monkeypatch.setenv("HGVM_BRAIN_CONNECT", "192.168.88.244")
    w = hgvm_worker.WorkerClient("https://phim.hgvm.io.vn", token="t")
    with pytest.raises(Exception):
        w._post("/api/worker/hello", {})
    assert seen["addr"] == ("192.168.88.244", 443)
    monkeypatch.delenv("HGVM_BRAIN_CONNECT")
    assert hgvm_worker.WorkerClient("https://phim.hgvm.io.vn", token="t")._opener is None   # không đặt: như cũ
