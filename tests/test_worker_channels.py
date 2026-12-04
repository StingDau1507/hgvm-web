"""GĐ B: kênh file qua API – runner trên worker dùng nguyên logic cũ, file yêu cầu/trạng thái đi qua đầu não.
Thử bằng HTTP thật (TestClient) + ChannelSync thật (tools/hgvm_worker.py)."""
import json
import os
import sys
import tempfile

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app import config, db, security, worker_api as wa, worker_channels as wc

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import hgvm_worker as hw  # noqa: E402


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(monkeypatch, tmp_path):
    d = tempfile.mkdtemp(prefix="hgvm-ch-")
    monkeypatch.setattr(config.settings, "data_dir", d)
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(security, "is_admin_net", lambda ip: True)
    monkeypatch.setenv("HGVM_WORKER_CHANNELS", "fetch,yt-admin,subs,import,khong-co")
    wa.ensure_schema()
    monkeypatch.setattr(wa, "CLAIM_HOOKS", [wc.ensure_channels])
    tc = TestClient(Starlette(routes=wa.routes + wc.routes))

    def mk(name, caps, base):
        tok = wa.create_worker(name, caps)
        c = hw.WorkerClient("http://t", tok, caps)

        def _post(path, data=None):
            r = tc.post(path, json=data or {}, headers={"Authorization": "Bearer " + tok})
            return r.status_code, r.json()
        c._post = _post
        os.makedirs(base, exist_ok=True)
        return hw.ChannelSync(c, str(base), ["fetch", "yt-admin", "subs", "import"], clock=Clock())
    return d, tmp_path, mk


def brain(d, *parts):
    p = os.path.join(d, "import", *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def test_only_known_channels_created_once(env):
    d, tmp, mk = env
    w = mk("mini", {"nas_write": True, "cloud_mounts": True}, tmp / "w")
    w.sync_in()
    w.sync_in()
    kinds = sorted(r["kind"] for r in db.q("SELECT kind FROM jobs"))
    assert kinds == ["channel:fetch", "channel:import", "channel:subs", "channel:yt-admin"]
    assert w.held.keys() == {"fetch", "yt-admin", "subs", "import"}


def test_caps_decide_which_channels(env):
    d, tmp, mk = env
    w = mk("mini", {"nas_write": True}, tmp / "w")          # không có cloud_mounts -> không nhận fetch/import
    assert w.sync_in() == {"yt-admin", "subs"}


def test_in_files_flow_and_update_and_delete(env):
    d, tmp, mk = env
    open(brain(d, "yt", "delete.json"), "w").write('{"ops":[1]}')
    open(brain(d, "subs", "ops.json"), "w").write('{"ops":[]}')
    open(brain(d, "subs", "out", "abcd1234.comm.srt"), "w").write("1\n00:00:01,000 --> 00:00:02,000\nxin chao\n")
    open(brain(d, "subs", "out", "khong-hop-le.txt"), "w").write("x")
    w = mk("mini", {"nas_write": True}, tmp / "w")
    w.sync_in()
    assert open(tmp / "w" / "yt" / "delete.json").read() == '{"ops":[1]}'
    assert (tmp / "w" / "subs" / "out" / "abcd1234.comm.srt").exists()
    assert not (tmp / "w" / "subs" / "out" / "khong-hop-le.txt").exists()
    # đổi nội dung -> kéo lại; xoá ở đầu não -> xoá ở worker
    open(brain(d, "yt", "delete.json"), "w").write('{"ops":[2]}')
    os.remove(brain(d, "subs", "out", "abcd1234.comm.srt"))
    w.sync_in()
    assert open(tmp / "w" / "yt" / "delete.json").read() == '{"ops":[2]}'
    assert not (tmp / "w" / "subs" / "out" / "abcd1234.comm.srt").exists()


def test_out_files_pushed_only_allowed_and_changed(env):
    d, tmp, mk = env
    w = mk("mini", {"nas_write": True, "cloud_mounts": True}, tmp / "w")
    w.sync_in()
    (tmp / "w" / "yt" / "delete-state.json").write_text('{"items":{"1":"trashed"}}')
    (tmp / "w" / "yt" / "khac.json").write_text("bí mật")
    (tmp / "w" / "run-2026-12-04-1000.log").write_text("dòng 1")
    w.sync_out()
    assert json.load(open(brain(d, "yt", "delete-state.json"))) == {"items": {"1": "trashed"}}
    assert not os.path.exists(brain(d, "yt", "khac.json"))
    assert open(brain(d, "run-2026-12-04-1000.log")).read() == "dòng 1"
    # log đổi ngay -> chưa đẩy (10 s); hết 10 s -> đẩy
    (tmp / "w" / "run-2026-12-04-1000.log").write_text("dòng 1\ndòng 2")
    w.sync_out()
    assert open(brain(d, "run-2026-12-04-1000.log")).read() == "dòng 1"
    w.clock.t += 11
    w.sync_out()
    assert open(brain(d, "run-2026-12-04-1000.log")).read().endswith("dòng 2")


def test_push_rejects_path_outside_channel(env):
    d, tmp, mk = env
    w = mk("mini", {"nas_write": True}, tmp / "w")
    w.sync_in()
    for bad in ["../../hgvm.db", "/etc/passwd", "out/../../x.json", "delete.json"]:
        st, _ = w.c._post("/api/worker/channel/yt-admin/push", {"files": {bad: "eA=="}})
        assert st == 400, bad
    assert open(os.path.join(d, "hgvm.db"), "rb").read(6) == b"SQLite"   # DB thật không bị ghi đè
    assert db.q1("SELECT COUNT(*) n FROM jobs")["n"] >= 1


def test_consume_request_acked_and_removed_not_redelivered(env):
    d, tmp, mk = env
    open(brain(d, "request.json"), "w").write('{"by":"admin"}')
    w = mk("home", {"cloud_mounts": True}, tmp / "w")
    w.sync_in()
    assert (tmp / "w" / "request.json").exists()
    assert not os.path.exists(brain(d, "request.json"))      # như runner cũ tự xoá -> web hết "đang chờ"
    os.remove(tmp / "w" / "request.json")                    # runner xử lý xong, xoá
    w.sync_in()
    assert not (tmp / "w" / "request.json").exists()         # không gửi lại


def test_consume_not_removed_if_changed_before_ack(env):
    d, tmp, mk = env
    open(brain(d, "stop"), "w").write("1")
    assert wc.ack("import", {"stop": wc.sha(b"khac")}) == 0
    assert os.path.exists(brain(d, "stop"))


def test_not_holder_cannot_pull_or_push(env):
    d, tmp, mk = env
    a = mk("a", {"nas_write": True}, tmp / "a")
    b = mk("b", {"nas_write": True}, tmp / "b")
    a.sync_in()
    assert b.sync_in() == set()                              # kênh đã có người giữ
    st, _ = b.c._post("/api/worker/channel/yt-admin/pull", {"have": {}})
    assert st == 409
    st, _ = b.c._post("/api/worker/channel/yt-admin/push", {"files": {"delete-state.json": "eA=="}})
    assert st == 409


def test_failover_when_holder_silent(env):
    d, tmp, mk = env
    a = mk("a", {"nas_write": True}, tmp / "a")
    b = mk("b", {"nas_write": True}, tmp / "b")
    a.sync_in()
    db.x("UPDATE jobs SET lease_until=? WHERE status='running'", (db.now() - 1,))   # a im lặng quá lease
    assert b.sync_in() == {"yt-admin", "subs"}
    a.clock.t += 31                                          # a tỉnh lại: heartbeat 409 -> bỏ kênh, ngừng khối
    assert a.sync_in() == set()


def test_disabled_by_default(env, monkeypatch):
    d, tmp, mk = env
    monkeypatch.setenv("HGVM_WORKER_CHANNELS", "")
    w = mk("mini", {"nas_write": True, "cloud_mounts": True}, tmp / "w")
    assert w.sync_in() == set() and db.q1("SELECT COUNT(*) n FROM jobs")["n"] == 0


def test_runner_runs_only_held_blocks(env, monkeypatch):
    import types
    import import_runner as R
    d, tmp, mk = env
    r = R.Runner.__new__(R.Runner)
    r.a = types.SimpleNamespace(yt_api="")
    r.chsync = types.SimpleNamespace(held={"yt-admin"})
    assert [b for b in ("tick", "fetcher", "cleaner", "yt", "yt_trash", "yt_move", "yt_series", "subs") if r.runs(b)] \
        == ["yt_trash", "yt_move", "yt_series"]
    r.chsync = None                                          # không chế độ kênh: chạy hết như cũ
    assert all(r.runs(b) for b in ("tick", "fetcher", "yt", "subs"))
