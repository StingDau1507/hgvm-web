"""hgvm-role (GĐ A): chống hai đầu não, nhận quyền đúng điều kiện, không tự trả quyền, NAS mất thì không ai giành."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import hgvm_role as hr  # noqa: E402

S, P = hr.STALE_SEC, hr.PEER_DOWN_SEC
NAS = {"t": 1_000_000.0}      # giờ NAS giả (thay smb_time trong test)
L_HOME = {"holder": "home", "epoch": 3, "seq": 10}
L_178 = {"holder": "178", "epoch": 4, "seq": 0}


def d(me="home", role="secondary", lease=L_178, age=0, unchanged=0, peer_down=0, nas_ok=True, gw_down=0, nas_down=0):
    return hr.decide(me, role, lease, age, unchanged, peer_down, nas_ok, gw_down, nas_down)


def test_brain_renews_own_lease():
    assert d(me="178", role="brain") == ("brain", "renew")


def test_restart_with_own_lease_resumes():
    assert d(me="178", role="secondary") == ("brain", "resume")


def test_takeover_needs_all_conditions():
    assert d(age=S, unchanged=S, peer_down=P) == ("brain", "takeover")
    assert d(age=S - 1, unchanged=S, peer_down=P) == ("secondary", "none")      # giờ NAS chưa đủ
    assert d(age=S, unchanged=S - 1, peer_down=P) == ("secondary", "none")      # monotonic chưa đủ (lease vừa đổi)
    assert d(age=S, unchanged=S, peer_down=P - 1) == ("secondary", "none")      # máy kia còn trả lời
    assert d(age=None, unchanged=S, peer_down=P) == ("secondary", "none")       # không đo được tuổi


def test_nas_down_nobody_takes_over():
    assert d(age=S * 10, unchanged=S * 10, peer_down=P * 10, nas_ok=False) == ("secondary", "none")


def test_brain_keeps_serving_when_only_nas_down():
    assert d(me="178", role="brain", nas_ok=False, nas_down=999, gw_down=0) == ("brain", "none")


def test_isolated_brain_fences_itself():
    assert d(me="178", role="brain", nas_ok=False, nas_down=hr.ISOLATED_SEC, gw_down=hr.ISOLATED_SEC) == ("fenced", "none")
    assert d(me="178", role="brain", nas_ok=False, nas_down=hr.ISOLATED_SEC, gw_down=5) == ("brain", "none")


def test_brain_that_lost_lease_fences():
    assert d(me="178", role="brain", lease=L_HOME) == ("fenced", "none")


def test_returning_old_brain_does_not_grab_back():
    # .178 sống lại sau khi home đã nhận quyền: dù home đang khoẻ hay lease home còn mới -> secondary, không giành
    assert d(me="178", role="secondary", lease=L_HOME, age=10, unchanged=10, peer_down=0) == ("secondary", "none")


def test_no_lease_nobody_is_brain():
    assert d(lease=None, age=None, unchanged=999, peer_down=999) == ("secondary", "none")
    assert d(me="178", role="brain", lease=None) == ("fenced", "none")


# ---------- vòng chạy với "NAS" là thư mục tạm
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    NAS["t"] = 1_000_000.0
    monkeypatch.setattr(hr, "make_nas_clock", lambda cfg: lambda: NAS["t"])
    state = {"peer": True, "gw": True}
    monkeypatch.setattr(hr, "peer_alive", lambda cfg: state["peer"])
    monkeypatch.setattr(hr, "ping_ok", lambda ip: state["gw"])
    lease_dir = tmp_path / "nas" / "brain"
    lease_dir.mkdir(parents=True)

    def mk(me):
        cfg = {"me": me, "lease_dir": str(lease_dir), "run_dir": str(tmp_path / ("run-" + me)),
               "hooks_dir": str(tmp_path / "hooks"), "peer_ips": ["x"]}
        return hr.Daemon(cfg, clock=Clock(), nas_clock=lambda: NAS["t"])
    return mk, state, lease_dir


def nas_age(lease_dir, seconds):
    """Thời gian trôi trên NAS (lease không được gia hạn thì già đi)."""
    NAS["t"] += seconds


def put(lease_dir, data, nas_offset=0):
    """Ghi lease như máy ghi đúng cách: đóng dấu giờ NAS (nas_offset ≠ 0 = máy ghi đóng dấu sai)."""
    hr.Lease(str(lease_dir)).write(dict(data, renewed_nas=NAS["t"] + nas_offset))


def test_daemon_failover_and_no_grab_back(env):
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "178", "epoch": 1, "seq": 0})
    a, h = mk("178"), mk("home")
    a.step()
    assert a.role == "brain"
    assert json.loads((lease_dir / "lease.json").read_text())["seq"] == 1
    assert open(os.path.join(a.cfg["run_dir"], "prio")).read().strip() == "50"
    h.step()
    assert h.role == "secondary"
    # .178 chết: không gia hạn; home thấy máy kia im lặng
    state["peer"] = False
    nas_age(lease_dir, S + 5)
    h.clock.t += P + 1
    h.step()
    assert h.role == "secondary"                 # monotonic: nội dung lease mới "đứng yên" P giây < S
    h.clock.t += S
    h.step()
    assert h.role == "brain"
    lease = json.loads((lease_dir / "lease.json").read_text())
    assert lease["holder"] == "home" and lease["epoch"] == 2
    # .178 sống lại (đang tưởng mình brain) -> fenced -> secondary, không giành lại
    state["peer"] = True
    a.step()
    assert a.role == "secondary"
    assert open(os.path.join(a.cfg["run_dir"], "prio")).read().strip() == "0"
    a.clock.t += 10000
    a.step()
    assert a.role == "secondary"
    h.step()
    assert h.role == "brain"


def test_daemon_hooks_run_on_change(env, tmp_path):
    mk, state, lease_dir = env
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    out = tmp_path / "hook.log"
    for r in ("brain", "secondary", "fenced"):
        f = hooks / r
        f.write_text("#!/bin/sh\necho \"$0 $1 $2\" >> %s\n" % out)
        f.chmod(0o755)
    put(lease_dir, {"holder": "178", "epoch": 1, "seq": 0})
    a = mk("178")
    a.step()
    a.step()                                     # không đổi vai -> không chạy hook lại
    put(lease_dir, {"holder": "home", "epoch": 2, "seq": 0})
    a.step()
    lines = out.read_text().split("\n")
    assert lines[0].endswith("brain  brain") or "brain" in lines[0]
    assert any(l.endswith("brain fenced") for l in lines)
    assert a.role == "secondary"


def test_observe_mode_writes_nothing(env):
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "178", "epoch": 1, "seq": 0})
    a = mk("178")
    a.observe = True
    a.step()
    assert json.loads((lease_dir / "lease.json").read_text())["seq"] == 0   # không gia hạn
    assert not os.path.exists(a.cfg["run_dir"])


def test_nas_unreadable_keeps_secondary(env):
    mk, state, lease_dir = env
    h = mk("home")
    h.lease = hr.Lease(str(lease_dir / "khong-co"))
    state["peer"] = False
    h.clock.t += 10000
    h.step()
    assert h.role == "secondary"


def test_cli_init_refuses_overwrite(env, tmp_path):
    mk, state, lease_dir = env
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"me": "178", "lease_dir": str(lease_dir)}))
    hr.main(["--config", str(cfg), "init", "--holder", "home"])
    assert json.loads((lease_dir / "lease.json").read_text())["holder"] == "home"
    with pytest.raises(SystemExit):
        hr.main(["--config", str(cfg), "init", "--holder", "178"])
    hr.main(["--config", str(cfg), "handback-lease", "--to", "178"])
    l = json.loads((lease_dir / "lease.json").read_text())
    assert l["holder"] == "178" and l["epoch"] == 2


def test_maintenance_on_off_and_expiry(tmp_path):
    d = str(tmp_path / "run")
    assert hr.maint(d, "status") == "không bảo trì"
    assert hr.maint(d, "on", "10m", now=1000).startswith("bảo trì BẬT")
    assert open(os.path.join(d, "maintenance")).read().strip() == str(1000 + 600)
    assert hr.maint(d, "status", now=1100) == "bảo trì còn 500 s"
    assert hr.maint(d, "status", now=2000) == "bảo trì đã hết hạn"
    assert hr.maint(d, "off") == "bảo trì TẮT" and hr.maint(d, "status") == "không bảo trì"
    with pytest.raises(ValueError):
        hr.maint(d, "on", "3h")


def test_web_check_honours_maintenance(tmp_path):
    """hgvm-web-check.sh: bảo trì còn hạn -> khoẻ (0) dù web chết; hết hạn -> kiểm tra thật (web không có -> 1)."""
    import subprocess, time as _t
    script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "..", "deploy", "keepalived", "hgvm-web-check.sh")
    if not os.path.exists(script):
        pytest.skip("không có deploy/ (chạy trong container)")
    src = open(script).read().replace("/run/hgvm-role/maintenance", str(tmp_path / "maintenance"))
    s = tmp_path / "chk.sh"
    s.write_text(src)
    run = lambda: subprocess.run(["sh", str(s), "127.0.0.9"], capture_output=True).returncode
    assert run() == 1
    (tmp_path / "maintenance").write_text(str(int(_t.time()) + 60))
    assert run() == 0
    (tmp_path / "maintenance").write_text(str(int(_t.time()) - 1))
    assert run() == 1


def test_auto_takeover_false_stays_secondary(env):
    """.178 trước GĐ C: home chết, lease cũ -> đủ điều kiện nhưng auto_takeover=false -> KHÔNG nhận quyền."""
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "home", "epoch": 1, "seq": 0})
    a = mk("178")
    a.cfg["auto_takeover"] = False
    a.step()
    state["peer"] = False
    nas_age(lease_dir, S + 5)
    a.clock.t += S + P + 1
    a.step()
    assert a.role == "secondary"
    assert json.loads((lease_dir / "lease.json").read_text())["holder"] == "home"     # lease không bị ghi
    assert open(os.path.join(a.cfg["run_dir"], "prio")).read().strip() == "0"
    a.cfg["auto_takeover"] = True                                                     # bật (GĐ C) -> nhận
    a.step()
    assert a.role == "brain"


# ---------- giờ NAS qua SMB + lệch giờ (thử thật 04/12/2026: mtime theo máy ghi, lệch +300 s)
def test_lease_age_rules():
    assert hr.lease_age({"renewed_nas": 100.0}, 130.0) == (30.0, None)
    assert hr.lease_age({"renewed_nas": 103.0}, 100.0) == (0.0, None)          # lệch ≤ 5 s: chấp nhận (độ trễ đọc)
    age, bad = hr.lease_age({"renewed_nas": 400.0}, 100.0)
    assert age is None and "vượt giờ NAS 300" in bad
    for l in ({}, {"renewed_nas": "x"}, {"renewed_nas": True}, {"renewed_at": 100.0}):
        assert hr.lease_age(l, 100.0)[0] is None and hr.lease_age(l, 100.0)[1]


def test_writer_clock_plus300_does_not_matter(env, monkeypatch):
    """Home lệch đồng hồ +300 s vẫn đóng dấu GIỜ NAS -> .178 đo tuổi đúng: không nhận sớm, nhận đúng lúc khi home chết."""
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "home", "epoch": 1, "seq": 0})
    h, a = mk("home"), mk("178")
    real = hr.time.time
    monkeypatch.setattr(hr.time, "time", lambda: real() + 300)
    h.step()
    monkeypatch.setattr(hr.time, "time", real)
    lease = json.loads((lease_dir / "lease.json").read_text())
    assert lease["renewed_nas"] == NAS["t"] and lease["renewed_at"] - real() > 290
    a.step()
    assert a.role == "secondary" and a.anomaly is None
    state["peer"] = False                                   # home chết
    nas_age(lease_dir, S - 10)
    a.clock.t += S + P
    a.step()
    assert a.role == "secondary"                            # chưa đủ S theo giờ NAS
    nas_age(lease_dir, 11)
    a.step()
    assert a.role == "brain"


def test_lease_stamped_300s_in_future_is_anomaly(env, caplog):
    """Máy ghi đóng dấu theo đồng hồ +300 s của nó -> mốc vượt giờ NAS: cảnh báo, không tin, không nhận quyền."""
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "home", "epoch": 1, "seq": 0}, nas_offset=300)
    a = mk("178")
    state["peer"] = False
    a.step()
    a.clock.t += 10 * S
    nas_age(lease_dir, 200)                                 # vẫn còn vượt 100 s
    a.step()
    assert a.role == "secondary" and "vượt giờ NAS" in a.anomaly
    assert json.loads((lease_dir / "lease.json").read_text())["holder"] == "home"      # không bị ghi
    st = json.loads(open(os.path.join(a.cfg["run_dir"], "state.json")).read())
    assert "vượt giờ NAS" in st["lease_anomaly"]
    assert any("LEASE BẤT THƯỜNG" in r.message for r in caplog.records)


def test_lease_stamped_300s_in_past_but_renewing_no_takeover(env):
    """Máy giữ quyền đóng dấu lùi 300 s nhưng VẪN gia hạn (seq đổi) -> lớp monotonic chặn nhận quyền nhầm."""
    mk, state, lease_dir = env
    a = mk("178")
    state["peer"] = False
    for seq in range(12):
        put(lease_dir, {"holder": "home", "epoch": 1, "seq": seq}, nas_offset=-300)
        a.clock.t += 30
        nas_age(lease_dir, 30)
        a.step()
        assert a.role == "secondary", seq


def test_lease_without_nas_stamp_never_stale(env):
    """Lease kiểu cũ (không renewed_nas) -> bất thường, không nhận quyền dù máy kia chết lâu."""
    mk, state, lease_dir = env
    hr.Lease(str(lease_dir)).write({"holder": "home", "epoch": 1, "seq": 0})
    a = mk("178")
    state["peer"] = False
    a.step()
    a.clock.t += 10 * S
    nas_age(lease_dir, 10 * S)
    a.step()
    assert a.role == "secondary" and "renewed_nas" in a.anomaly


def test_own_clock_plus300_only_warns(env, monkeypatch, caplog):
    """.178 tự lệch +300 s: quyết định không đổi (gia hạn lease bình thường), chỉ cảnh báo lệch giờ."""
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "178", "epoch": 1, "seq": 0})
    a = mk("178")
    real = hr.time.time
    NAS["t"] = real()
    monkeypatch.setattr(hr.time, "time", lambda: real() + 300)
    a.step()
    assert a.role == "brain"
    lease = json.loads((lease_dir / "lease.json").read_text())
    assert lease["seq"] == 1 and abs(lease["renewed_nas"] - NAS["t"]) < 1
    assert any("lệch NAS +300" in r.message for r in caplog.records)


def test_nas_clock_unreadable_means_nas_down(env):
    mk, state, lease_dir = env
    put(lease_dir, {"holder": "home", "epoch": 1, "seq": 0})
    a = mk("178")

    def boom():
        raise OSError("SMB không trả lời")
    a.nas_clock = boom
    state["peer"] = False
    a.clock.t += 10 * S
    a.step()
    assert a.role == "secondary"


def test_smb_time_parses_negotiate_response(monkeypatch):
    """smb_time: đọc SystemTime trong gói SMB2 NEGOTIATE trả về (máy chủ giả)."""
    import socket, struct, threading
    import smb_time
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    want = 1796398149.5

    def serve():
        c, _ = srv.accept()
        n = struct.unpack(">I", c.recv(4))[0]
        c.recv(n)
        body = bytearray(65)
        struct.pack_into("<Q", body, 40, int((want + smb_time.EPOCH_DIFF) * 1e7))
        pkt = b"\xfeSMB" + bytes(60) + bytes(body)
        c.sendall(struct.pack(">I", len(pkt)) + pkt)
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    assert abs(smb_time.smb_server_time("127.0.0.1", port) - want) < 1e-3
    srv.close()
