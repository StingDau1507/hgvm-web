"""5g (06/12/2026) – runner kẹt vì 409 khi báo kết quả.

05/12 19:32: runner gửi complete cho job 234, đầu não NHẬN và ghi done nhưng câu trả lời không về kịp (read timed out) ->
runner gửi lại -> 409 "không còn thuộc worker này" -> hgvm_worker coi là lỗi, tick_api thoát cả lượt mà không bỏ việc ->
gửi lại mãi (2.076 lần), KHÔNG nhận việc mới cho tới khi khởi động lại runner.
Test dùng WorkerClient THẬT (HTTP) với máy chủ giả trên 127.0.0.1.
"""
import json
import os
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import hgvm_worker as W  # noqa: E402
import import_runner as R  # noqa: E402


class Brain:
    """Đầu não giả: complete lần đầu ghi nhận rồi trả lời CHẬM (khách timeout); các lần sau 409 như worker_api._own."""

    def __init__(self, slow_first=1.0, final_status=None):
        self.calls, self.done = [], set()
        self.slow_first, self.final_status = slow_first, final_status or {}
        brain = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                p = self.path
                brain.calls.append(p)
                code, body = 200, {}
                if p.endswith("/claim"):
                    body = {"job": None}
                elif "/jobs/" in p:
                    jid = int(p.split("/")[4])
                    action = p.rsplit("/", 1)[1]
                    if action in brain.final_status.get(jid, {}):
                        code = brain.final_status[jid][action]
                    elif jid in brain.done:
                        code, body = 409, {"error": "Việc không còn thuộc worker này (mất lease hoặc đã xong)"}
                    else:
                        brain.done.add(jid)
                        if action == "complete" and brain.slow_first:
                            time.sleep(brain.slow_first)          # đã ghi done, trả lời trễ -> khách timeout
                data = json.dumps(body).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def count(self, suffix):
        return sum(1 for c in self.calls if c.endswith(suffix))


@pytest.fixture
def runner(tmp_path):
    media = tmp_path / "Media"
    media.mkdir()
    a = types.SimpleNamespace(data=str(tmp_path / "rdata"), media_root=str(media), python=sys.executable,
                              ffprobe="ffprobe", min_free_gb=0, node="", yt_cookies="", yt_sources="", yt_api="")
    y = R.YtFetcher(None, a)
    y._can_download = lambda: ""            # không phụ thuộc ổ đĩa/yt-dlp của máy test
    return y


def _finished(y, jid, api_id, status="done", **kw):
    y.api_jobs[jid] = api_id
    y.jobs[jid] = {"gen": 1, "status": status, "path": f"/m/Video/x{jid}", **kw}


def test_complete_timeout_then_409_does_not_block_runner(runner):
    brain = Brain(slow_first=1.0)
    y = runner
    y.api = W.WorkerClient(brain.url, token="t", timeout=0.3)
    _finished(y, "1", 234)
    y.tick_api()                                  # complete: đầu não ghi done, khách timeout -> giữ việc, thử lại vòng sau
    assert "1" in y.api_jobs
    claims0 = brain.count("/claim")
    for _ in range(3):
        y.tick_api()                              # gửi lại -> 409 -> PHẢI bỏ việc và đi tiếp tới nhận việc mới
    assert "1" not in y.api_jobs and "1" not in y.jobs
    assert brain.count("/jobs/234/complete") == 2, brain.calls     # không gửi lại mãi
    assert brain.count("/claim") > claims0                         # lượt không bị chặn: vẫn đi nhận việc


@pytest.mark.parametrize("status,action", [("error", "fail"), ("queued", "release")])
def test_fail_and_release_409_dropped(runner, status, action):
    brain = Brain(slow_first=0)
    brain.done.add(300)                           # việc đã bị đầu não chốt (hết lease/huỷ)
    y = runner
    y.api = W.WorkerClient(brain.url, token="t", timeout=2)
    _finished(y, "5", 300, status=status, error="x")
    y.tick_api()
    assert "5" not in y.api_jobs
    assert brain.count(f"/jobs/300/{action}") == 1


def test_one_bad_job_does_not_block_others(runner):
    """Việc A gặp lỗi HTTP 500 khi báo xong: giữ A để thử lại, NHƯNG việc B cùng lượt vẫn được báo và nhận việc mới vẫn chạy."""
    brain = Brain(slow_first=0, final_status={401: {"complete": 500}})
    y = runner
    y.api = W.WorkerClient(brain.url, token="t", timeout=2)
    _finished(y, "A", 401)
    _finished(y, "B", 402)
    y.tick_api()
    assert "A" in y.api_jobs and "B" not in y.api_jobs
    assert brain.count("/jobs/402/complete") == 1 and brain.count("/claim") >= 1


def test_client_job_gone_is_worker_error():
    """JobGone là WorkerError -> mọi chỗ cũ bắt WorkerError vẫn chạy như trước."""
    assert issubclass(W.JobGone, W.WorkerError)
    brain = Brain(slow_first=0)
    brain.done.add(9)
    c = W.WorkerClient(brain.url, token="t", timeout=2)
    with pytest.raises(W.JobGone):
        c.complete(9, {})
    assert c.heartbeat(9) is False               # heartbeat 409 vẫn trả False như cũ
