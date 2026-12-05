"""GĐ B: YouTube trao đổi web <-> runner qua hàng đợi jobs (HGVM_YT_TRANSPORT=api) thay vì queue.json/state.json.
Đủ vòng: duyệt -> jobs -> runner (tick_api) nhận -> xong/lỗi/bị chặn bot/bị huỷ -> web đọc trạng thái như state.json."""
import json
import os
import sys
import tempfile
import threading
import types

import pytest

from app import config, db, worker_api as wa, youtube

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import import_runner as R  # noqa: E402

VID, VID2 = "jNQXAC9IVRw", "dQw4w9WgXcQ"


class FakeClient:
    """Như hgvm_worker.WorkerClient nhưng gọi thẳng worker_api (không HTTP)."""

    def __init__(self, worker):
        self.w = worker
        self.calls = []

    def hello(self):
        return {}

    def claim(self, kinds=None):
        return wa.claim(self.w, kinds)

    def heartbeat(self, job_id, progress=None):
        self.calls.append(("hb", job_id))
        try:
            wa.heartbeat(self.w, job_id, progress)
            return True
        except wa.ApiError as e:
            assert e.status == 409
            return False

    def complete(self, job_id, result=None):
        self.calls.append(("complete", job_id))
        wa.complete(self.w, job_id, result)

    def fail(self, job_id, error, retry=True):
        self.calls.append(("fail", job_id))
        wa.fail(self.w, job_id, error, retry)

    def release(self, job_id, delay=0):
        self.calls.append(("release", job_id, round(delay)))
        wa.release(self.w, job_id, delay)


@pytest.fixture
def env(monkeypatch, tmp_path):
    d = tempfile.mkdtemp(prefix="hgvm-ytapi-")
    monkeypatch.setattr(config.settings, "data_dir", d)
    monkeypatch.setattr(config.settings, "standby", False)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setenv("HGVM_YT_TRANSPORT", "api")
    db.migrate()
    youtube.ensure_schema()
    wa.ensure_schema()
    db.x("INSERT INTO users(id, username, pw_hash, role, created_at) VALUES(1,'u','x','user',0)")
    tok = wa.create_worker("mini", {"yt": True})
    media = tmp_path / "Media"
    media.mkdir()
    a = types.SimpleNamespace(data=str(tmp_path / "rdata"), media_root=str(media), python=sys.executable,
                              ffprobe="ffprobe", min_free_gb=0, node="", yt_cookies="", yt_sources="", yt_api="")
    y = R.YtFetcher(None, a)
    y.api = FakeClient(wa.worker_by_token(tok))
    monkeypatch.setattr(R, "nas_ok", lambda paths: None)
    return y


def add_req(rid, vid, decided_at=100, status="approved"):
    db.x("""INSERT INTO yt_requests(id, user_id, kind, yt_id, title, status, decided_at, created_at, updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (rid, 1, "video", vid, "t%d" % rid, status, decided_at, 0, 0))


def run_with(y, monkeypatch, outcome):
    """_run giả: đặt kết quả cho việc rồi kết thúc luồng."""
    def fake_run(self, j, slot):
        js = self.jobs[j["id"]]
        js.update(outcome(j))
    monkeypatch.setattr(R.YtFetcher, "_run", fake_run)


def wait_threads(y):
    for s in y.slots:
        if s.thread:
            s.thread.join(5)


def test_file_mode_unchanged(env, monkeypatch):
    monkeypatch.setenv("HGVM_YT_TRANSPORT", "file")
    add_req(1, VID)
    youtube.export_queue()
    q = json.load(open(os.path.join(youtube.yt_dir(), "queue.json")))
    assert [j["yt_id"] for j in q["jobs"]] == [VID]
    assert db.q1("SELECT COUNT(*) n FROM jobs")["n"] == 0


def test_api_mode_exports_jobs_and_empties_queue_json(env):
    add_req(1, VID)
    youtube.export_queue()
    youtube.export_queue()                              # gọi lại không xếp trùng
    q = json.load(open(os.path.join(youtube.yt_dir(), "queue.json")))
    assert q["jobs"] == []                              # runner kiểu file không tải trùng
    rows = db.q("SELECT * FROM jobs")
    assert len(rows) == 1 and rows[0]["kind"] == "yt.fetch" and rows[0]["dedupe_key"] == "yt:1:100"
    assert json.loads(rows[0]["needs"]) == ["yt"]


def test_done_flows_back_to_web(env, monkeypatch):
    y = env
    add_req(1, VID)
    youtube.export_queue()
    run_with(y, monkeypatch, lambda j: {"status": "done", "path": "/m/Video/x {tmdb-yt-%s}" % j["yt_id"], "progress": 100})
    y.tick()                                            # nhận việc, chạy
    wait_threads(y)
    y.tick()                                            # báo xong
    assert ("complete", 1) in y.api.calls
    st = youtube._api_state()
    assert st["1"]["status"] == "done" and st["1"]["path"].endswith("{tmdb-yt-%s}" % VID) and st["1"]["gen"] == 100
    assert not y.api_jobs and "1" not in y.jobs


def test_error_reported_without_retry(env, monkeypatch):
    y = env
    add_req(1, VID)
    youtube.export_queue()
    run_with(y, monkeypatch, lambda j: {"status": "error", "error": "Video unavailable"})
    y.tick(); wait_threads(y); y.tick()
    r = db.q1("SELECT * FROM jobs")
    assert r["status"] == "failed" and "unavailable" in r["error"]
    assert youtube._api_state()["1"]["status"] == "error"


def test_botwall_release_does_not_count_attempt(env, monkeypatch):
    y = env
    add_req(1, VID)
    youtube.export_queue()

    def botwall(j):
        y.slots[0].pause_until = R.time.time() + 1800
        return {"status": "queued"}
    run_with(y, monkeypatch, botwall)
    y.tick(); wait_threads(y); y.tick()
    r = db.q1("SELECT * FROM jobs")
    assert r["status"] == "queued" and r["attempts"] == 0 and r["not_before"] >= db.now() + 1700
    assert y.api.calls[-1][0] == "release"
    y.tick()                                            # đang nghỉ: không nhận lại
    assert not y.api_jobs


def test_cancel_on_web_stops_download(env, monkeypatch):
    y = env
    add_req(1, VID)
    youtube.export_queue()
    stop = threading.Event()
    killed = []

    class P:
        def terminate(self):
            killed.append(1)
            stop.set()

    def long_run(self, j, slot):
        slot.cur = (j["id"], P())
        stop.wait(5)
        self.jobs[j["id"]].update(status="error", error="Đã huỷ")
    monkeypatch.setattr(R.YtFetcher, "_run", long_run)
    y.tick()
    assert y.api_jobs == {"1": 1}
    db.x("UPDATE yt_requests SET status='rejected' WHERE id=1")
    youtube.export_queue()                              # web huỷ việc
    assert db.q1("SELECT status FROM jobs")["status"] == "cancelled"
    y.tick()                                            # heartbeat 409 -> dừng yt-dlp
    assert killed and not y.api_jobs
    assert "1" not in youtube._api_state()


def test_reapprove_makes_new_job(env, monkeypatch):
    y = env
    add_req(1, VID)
    youtube.export_queue()
    run_with(y, monkeypatch, lambda j: {"status": "error", "error": "x"})
    y.tick(); wait_threads(y); y.tick()
    db.x("UPDATE yt_requests SET status='approved', decided_at=200 WHERE id=1")   # duyệt lại = gen mới
    youtube.export_queue()
    assert db.q1("SELECT COUNT(*) n FROM jobs WHERE status='queued' AND dedupe_key='yt:1:200'")["n"] == 1
    assert youtube._api_state()["1"]["gen"] == 100      # việc gen mới chưa chạy -> vẫn thấy kết quả cũ (tick bỏ qua vì gen lệch)


def test_invalid_payload_failed_not_downloaded(env, monkeypatch):
    y = env
    wa.enqueue("yt.fetch", {"id": 9, "yt_id": "../../etc/x", "kind": "video", "gen": 1}, needs=["yt"])
    started = []
    monkeypatch.setattr(R.YtFetcher, "_run", lambda self, j, s: started.append(j))
    y.tick()
    assert not started and db.q1("SELECT status FROM jobs")["status"] == "failed"


def test_two_slots_claim_two_jobs(env, monkeypatch):
    y = env
    y.slots = [R.YtSlot(1, "192.168.88.221"), R.YtSlot(2, "192.168.88.222")]
    add_req(1, VID)
    add_req(2, VID2)
    youtube.export_queue()
    ev = threading.Event()

    def hold(self, j, slot):
        ev.wait(5)
        self.jobs[j["id"]].update(status="done", path="/p/" + j["id"])
    monkeypatch.setattr(R.YtFetcher, "_run", hold)
    y.tick()
    assert sorted(y.api_jobs) == ["1", "2"]
    assert {r["worker_id"] for r in db.q("SELECT * FROM jobs WHERE status='running'")} == {y.api.w["id"]}
    ev.set(); wait_threads(y); y.tick()
    assert db.q1("SELECT COUNT(*) n FROM jobs WHERE status='done'")["n"] == 2


def test_one_token_shared_caps(tmp_path):
    """Runner chạy cả --yt-api và --channels bằng MỘT token: hai client phải gửi CÙNG caps (hợp), không ghi đè lẫn nhau."""
    from hgvm_worker import WorkerClient
    a = types.SimpleNamespace(data=str(tmp_path / "rdata"), media_root=str(tmp_path), python=sys.executable,
                              ffprobe="ffprobe", min_free_gb=0, node="", yt_cookies="", yt_sources="",
                              yt_api="http://127.0.0.1:9", caps="nas_write,cloud_mounts")
    y = R.YtFetcher(None, a)
    ch = WorkerClient("http://127.0.0.1:9", caps=R.shared_worker_caps(a))
    assert y.api.caps is ch.caps                                   # cùng một dict -> hello nào cũng gửi đủ
    for k in ("yt", "nas_write", "cloud_mounts"):
        assert ch.caps[k] is True
    assert wa.caps_ok(["yt"], ch.caps) and wa.caps_ok(["cloud_mounts", "nas_write"], ch.caps)
    b = types.SimpleNamespace(caps="")                             # không --caps: vẫn có host, không lỗi
    assert set(R.shared_worker_caps(b)) == {"host"}
