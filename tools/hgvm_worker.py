"""Thư viện worker HGVM: gọi API hàng đợi việc của đầu não (app/worker_api.py). Chỉ dùng thư viện chuẩn.

    w = WorkerClient("https://phim.hgvm.io.vn", token, caps={"yt": True, "wan_ips": [...]})
    w.hello(); job = w.claim(["yt.fetch"]); w.heartbeat(job["id"], {"pct": 40}) -> False nếu mất việc (bị huỷ/hết lease)
    w.complete(id, {"path": ...}) | w.fail(id, "lỗi", retry=False) | w.release(id, delay=1800)
Token đọc từ biến HGVM_WORKER_TOKEN (không ghi vào dòng lệnh / nhật ký).
HGVM_BRAIN_CONNECT=<IP>: nối TCP thẳng tới IP này (vd VIP 192.168.88.244) nhưng vẫn dùng tên trong URL cho SNI, Host và
kiểm chứng chỉ – như curl --resolve. Lý do (NX1, 05/12/2026): home phân giải tên qua 8.8.8.8 ra IP WAN, gọi vòng qua
router (hairpin) bị treo; không sửa /etc/hosts hay DNS của cả máy.
"""
import http.client
import socket
import base64
import json
import os
import ssl
import urllib.error
import urllib.request

VERSION = "1"


class WorkerError(RuntimeError):
    pass


class JobGone(WorkerError):
    """409/404 khi báo kết quả: đầu não đã chốt việc (đã nhận lần gửi trước mà ta không nhận được trả lời, hết lease, bị huỷ,
    hoặc việc không còn). Gửi lại vô ích -> người gọi bỏ việc khỏi danh sách đang giữ (5g, 06/12/2026: job 234 kẹt 2.076 lần)."""
    pass


class WorkerClient:
    def __init__(self, base, token=None, caps=None, timeout=20):
        self.base = base.rstrip("/")
        self.token = token or os.environ.get("HGVM_WORKER_TOKEN") or ""
        self.caps = caps or {}
        self.timeout = timeout
        self.ctx = ssl.create_default_context()
        self.connect_ip = os.environ.get("HGVM_BRAIN_CONNECT", "").strip()
        self._opener = None
        if self.connect_ip:
            ip, ctx, tmo = self.connect_ip, self.ctx, self.timeout

            class _Conn(http.client.HTTPSConnection):
                def connect(self):          # TCP tới ip, TLS với server_hostname = tên trong URL (kiểm chứng chỉ đầy đủ)
                    sock = socket.create_connection((ip, self.port), tmo)
                    self.sock = ctx.wrap_socket(sock, server_hostname=self.host)

            class _Handler(urllib.request.HTTPSHandler):
                def https_open(self, req):
                    return self.do_open(_Conn, req, context=ctx)

            self._opener = urllib.request.build_opener(_Handler())

    def _post(self, path, data=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(data or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.token})
        try:
            op = self._opener.open(req, timeout=self.timeout) if self._opener else \
                urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx)
            with op as r:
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

    def _final(self, path, data):
        """Báo kết quả cuối (complete/fail/release): 409/404 -> JobGone (đầu não đã chốt), khác 200 -> WorkerError."""
        st, b = self._post(path, data)
        if st in (404, 409):
            raise JobGone(f"{path}: HTTP {st} {b.get('error') or ''}".strip())
        if st != 200:
            raise WorkerError(f"{path}: HTTP {st} {b.get('error') or ''}".strip())
        return b

    def complete(self, job_id, result=None):
        return self._final(f"/api/worker/jobs/{job_id}/complete", {"result": result or {}})

    def fail(self, job_id, error, retry=True):
        return self._final(f"/api/worker/jobs/{job_id}/fail", {"error": str(error)[:2000], "retry": bool(retry)})

    def release(self, job_id, delay=0):
        return self._final(f"/api/worker/jobs/{job_id}/release", {"delay": int(delay)})


class ChannelSync:
    """Giữ các kênh file (app/worker_channels.py) và đồng bộ thư mục làm việc của runner với đầu não.

    sync_in(): nhận kênh còn thiếu, heartbeat (30 s), kéo file vào (ghi nguyên tử), xác nhận lệnh một lần.
    sync_out(): đẩy file trạng thái đã đổi. held: tên kênh đang giữ -> runner chỉ chạy khối của kênh đó.
    """
    HB_SEC = 30
    LOG_PUSH_SEC = 10   # nhật ký (.log) đổi liên tục khi đang chạy -> đẩy tối đa 10 s/lần

    def __init__(self, client, base, names, clock=None):
        import hashlib
        import time
        self._sha = lambda b: hashlib.sha256(b).hexdigest()
        self.clock = clock or time.time
        self.c, self.base, self.names = client, base, list(names)
        self.held = {}      # tên -> id việc
        self.spec = {}      # tên -> {dir, out, consume}
        self.have = {}      # tên -> {rel: sha} file vào đang có
        self.pushed = {}    # tên -> {rel: sha} file ra đã đẩy
        self.hb_at = {}
        self.log_at = {}
        self.error = None

    def _dir(self, name):
        d = os.path.join(self.base, self.spec[name]["dir"])
        os.makedirs(d, exist_ok=True)
        return d

    def _drop(self, name):
        for m in (self.held, self.have, self.pushed, self.hb_at):
            m.pop(name, None)

    def sync_in(self):
        self.error = None
        try:
            for n in self.names:
                if n in self.held:
                    continue
                job = self.c.claim(["channel:" + n])
                if job:
                    self.held[n] = job["id"]
                    self.hb_at[n] = self.clock()
            for n, jid in list(self.held.items()):
                if self.clock() - self.hb_at.get(n, 0) >= self.HB_SEC:
                    if not self.c.heartbeat(jid):
                        self._drop(n)
                        continue
                    self.hb_at[n] = self.clock()
                st, b = self.c._post(f"/api/worker/channel/{n}/pull", {"have": self.have.get(n, {})})
                if st == 409:
                    self._drop(n)
                    continue
                if st != 200:
                    raise WorkerError(f"pull {n}: HTTP {st}")
                self.spec[n] = b["spec"]
                d, have = self._dir(n), self.have.setdefault(n, {})
                acks = {}
                for rel, b64 in (b.get("files") or {}).items():
                    data = base64.b64decode(b64)
                    p = os.path.join(d, rel)
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    tmp = os.path.join(os.path.dirname(p), "." + os.path.basename(p) + ".tmp")
                    with open(tmp, "wb") as f:
                        f.write(data)
                    os.replace(tmp, p)
                    if rel in self.spec[n]["consume"]:
                        acks[rel] = self._sha(data)      # lệnh một lần: không nhớ vào have (runner sẽ xoá)
                    else:
                        have[rel] = self._sha(data)
                for rel in b.get("delete") or []:
                    try:
                        os.remove(os.path.join(d, rel))
                    except OSError:
                        pass
                    have.pop(rel, None)
                if acks:
                    self.c._ok(f"/api/worker/channel/{n}/ack", {"acks": acks})
        except (WorkerError, OSError, ValueError) as e:
            self.error = f"kênh: {str(e)[:200]}"
        return set(self.held)

    def sync_out(self):
        for n in list(self.held):
            if n not in self.spec:
                continue
            import re
            d, pushed, files = self._dir(n), self.pushed.setdefault(n, {}), {}
            names = list(self.spec[n]["out"])
            if self.spec[n].get("out_re"):
                rx = re.compile(self.spec[n]["out_re"])
                names += sorted(f for f in os.listdir(d) if rx.fullmatch(f))
            log_due = self.clock() - self.log_at.get(n, 0) >= self.LOG_PUSH_SEC
            for rel in names:
                if rel.endswith(".log") and not log_due:
                    continue
                try:
                    data = open(os.path.join(d, rel), "rb").read()
                except OSError:
                    continue
                h = self._sha(data)
                if pushed.get(rel) != h:
                    files[rel] = (base64.b64encode(data).decode(), h)
            if not files:
                continue
            try:
                st, _ = self.c._post(f"/api/worker/channel/{n}/push", {"files": {k: v[0] for k, v in files.items()}})
                if st == 409:
                    self._drop(n)
                elif st == 200:
                    pushed.update({k: v[1] for k, v in files.items()})
                    if any(k.endswith(".log") for k in files):
                        self.log_at[n] = self.clock()
            except OSError as e:
                self.error = f"kênh: {str(e)[:200]}"
