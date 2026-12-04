"""Thư viện worker HGVM: gọi API hàng đợi việc của đầu não (app/worker_api.py). Chỉ dùng thư viện chuẩn.

    w = WorkerClient("https://phim.hgvm.io.vn", token, caps={"yt": True, "wan_ips": [...]})
    w.hello(); job = w.claim(["yt.fetch"]); w.heartbeat(job["id"], {"pct": 40}) -> False nếu mất việc (bị huỷ/hết lease)
    w.complete(id, {"path": ...}) | w.fail(id, "lỗi", retry=False) | w.release(id, delay=1800)
Token đọc từ biến HGVM_WORKER_TOKEN (không ghi vào dòng lệnh / nhật ký).
"""
import json
import os
import ssl
import urllib.error
import urllib.request

VERSION = "1"


class WorkerError(RuntimeError):
    pass


class WorkerClient:
    def __init__(self, base, token=None, caps=None, timeout=20):
        self.base = base.rstrip("/")
        self.token = token or os.environ.get("HGVM_WORKER_TOKEN") or ""
        self.caps = caps or {}
        self.timeout = timeout
        self.ctx = ssl.create_default_context()

    def _post(self, path, data=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(data or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.token})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read() or b"{}")
            except ValueError:
                body = {}
            return e.code, body

    def _ok(self, path, data=None):
        st, b = self._post(path, data)
        if st != 200:
            raise WorkerError(f"{path}: HTTP {st} {b.get('error') or ''}".strip())
        return b

    def hello(self):
        return self._ok("/api/worker/hello", {"caps": self.caps, "version": VERSION})

    def claim(self, kinds=None):
        st, b = self._post("/api/worker/claim", {"kinds": kinds or []})
        if st == 503:          # máy đang dự phòng (không phải đầu não) -> không có việc
            return None
        if st != 200:
            raise WorkerError(f"claim: HTTP {st} {b.get('error') or ''}")
        return b.get("job")

    def heartbeat(self, job_id, progress=None):
        """True = còn giữ việc; False = mất việc (409: bị huỷ/hết lease/đã xong) -> phải dừng."""
        st, b = self._post(f"/api/worker/jobs/{job_id}/heartbeat", {"progress": progress})
        if st == 409:
            return False
        if st != 200:
            raise WorkerError(f"heartbeat: HTTP {st}")
        return True

    def complete(self, job_id, result=None):
        return self._ok(f"/api/worker/jobs/{job_id}/complete", {"result": result or {}})

    def fail(self, job_id, error, retry=True):
        return self._ok(f"/api/worker/jobs/{job_id}/fail", {"error": str(error)[:2000], "retry": bool(retry)})

    def release(self, job_id, delay=0):
        return self._ok(f"/api/worker/jobs/{job_id}/release", {"delay": int(delay)})
