import os
import shutil
import socket
import subprocess
import sys
import time

import pytest
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEDIA = os.environ.get("HGVM_TEST_MEDIA", "/tmp/hgvm-media")
DATA = "/tmp/hgvm-test-data"
DOWNLOADS = "/tmp/hgvm-test-downloads"
os.environ["HGVM_DATA_DIR"] = DATA  # test import app trực tiếp (security.totp_at)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


FAKE_TITLES = {"Our Planet": "tên phim: hành tinh của chúng ta", "Hunter x Hunter": "Hunter X Hunter: Thợ Săn"}
FAKE_VI = "Trụ sở tâm trí của cô bé Riley bất ngờ bị phá dỡ để nhường chỗ cho những Cảm Xúc hoàn toàn mới!"


def fake_ollama():
    """Ollama giả: lần đầu (temperature thấp) trả lời lẫn chữ Hán để kiểm tra bước loại bỏ + thử lại."""
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            d = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "Hãy cho biết tên tiếng Việt" in d["prompt"]:
                out = FAKE_TITLES.get(d["prompt"].split("Tên tiếng Anh: ")[1].splitlines()[0], "Some Title In English")
            else:
                out = "Riley 的大脑总部突然被拆除" if d["options"]["temperature"] < 0.3 else FAKE_VI
            b = _json.dumps({"response": out}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture(scope="session")
def server():
    if not os.path.isdir(os.path.join(MEDIA, "xpen240")):
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_test_library.py"), MEDIA], check=True)
    shutil.rmtree(DATA, ignore_errors=True)
    shutil.rmtree(os.path.join(MEDIA, "xpen240", "Media"), ignore_errors=True)  # phần YouTube do test_youtube tạo
    port = free_port()
    env = dict(os.environ, HGVM_DATA_DIR=DATA, HGVM_DOWNLOAD_DIR=DOWNLOADS, HGVM_ROOTS=f"xpen240={MEDIA}/xpen240,xpen250={MEDIA}/xpen250",
               HGVM_SCHEDULER="0", HGVM_SUBTR="0", HGVM_GEMINI_URL="http://127.0.0.1:9", HGVM_SUBFIND="0", HGVM_SUBDL_URL="http://127.0.0.1:9/", HGVM_SUBDL_DL="http://127.0.0.1:9", HGVM_OS_URL="http://127.0.0.1:9/", HGVM_COOKIE_SECURE="0", HGVM_HWACCEL=os.environ.get("HGVM_TEST_HWACCEL", "none"), HGVM_MAX_AHEAD="40",
               HGVM_WEBHOOK_SECRET="hook-secret-test", HGVM_AIO_TIMEOUT="3", HGVM_TRANSLATE_URL=fake_ollama(), PYTHONUNBUFFERED="1")
    log = open("/tmp/hgvm-test-server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if requests.get(base + "/healthz", timeout=1).ok:
                break
        except requests.RequestException:
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError(open("/tmp/hgvm-test-server.log").read())
    yield base
    proc.terminate()
    proc.wait(10)


class Client:
    def __init__(self, base):
        self.base = base
        self.s = requests.Session()

    def get(self, path, **kw):
        return self.s.get(self.base + path, timeout=60, **kw)

    def post(self, path, json=None, **kw):
        h = kw.pop("headers", {})
        h.setdefault("X-HGVM", "1")
        return self.s.post(self.base + path, json=json or {}, headers=h, timeout=90, **kw)

    def patch(self, path, json=None):
        return self.s.patch(self.base + path, json=json or {}, headers={"X-HGVM": "1"}, timeout=30)

    def delete(self, path):
        return self.s.delete(self.base + path, headers={"X-HGVM": "1"}, timeout=30)


@pytest.fixture(scope="session")
def admin(server):
    c = Client(server)
    r = c.post("/api/auth/setup", {"username": "vuminh", "password": "matkhau-rat-manh", "display_name": "Minh"})
    assert r.status_code == 200, r.text
    r = c.post("/api/admin/scan", {"mode": "full"})
    assert r.status_code == 200, r.text
    for _ in range(300):
        st = c.get("/api/admin/scan").json()["scan"]
        if not st.get("running"):
            break
        time.sleep(0.2)
    for _ in range(100):  # worker dịch (tên/tóm tắt) chạy ngay sau lượt quét
        tr = c.get("/api/admin/overview").json()["translate"]
        if tr.get("last_run") and not tr.get("running"):
            break
        time.sleep(0.1)
    return c
