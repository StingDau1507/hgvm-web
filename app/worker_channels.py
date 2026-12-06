"""Kênh file qua API (GĐ B): đưa các khối runner (Fetcher, Cleaner, YtTrash, YtMove, YtSeries, SubWriter, Runner) sang
máy khác mà KHÔNG đổi logic của chúng. Các khối vốn trao đổi với web bằng file trong <data>/import/<thư mục>/:
web ghi file YÊU CẦU (in), runner ghi file TRẠNG THÁI (out). Kênh = mang đúng các file đó qua API.

- Mỗi kênh là MỘT việc loại `channel:<tên>` trong hàng đợi: chỉ một worker giữ (lease + heartbeat như việc thường),
  hết lease -> worker khác đủ khả năng nhận. Không bao giờ "xong".
- File "lệnh một lần" (consume: request.json, stop – runner cũ đọc xong thì xoá): worker nhận rồi xác nhận (ack) ->
  đầu não xoá (chỉ khi nội dung chưa đổi), như runner cũ tự xoá. Worker chết giữa nhận và ack -> lệnh được gửi lại.
- Danh sách file CỐ ĐỊNH theo kênh (không nhận đường dẫn tuỳ ý), giới hạn kích thước. Chỉ worker đang giữ kênh mới kéo/đẩy.
- Bật bằng HGVM_WORKER_CHANNELS="fetch,yt-admin,subs,import" trên ĐẦU NÃO; mặc định rỗng = không tạo kênh, như cũ.
  Khi bật một kênh, runner kiểu cũ dùng chung thư mục data với web KHÔNG được chạy khối đó nữa (worker dùng thư mục riêng).
"""
import base64
import hashlib
import os
import re

from starlette.routing import Route

from . import config, db, worker_api
from .web import ApiError, ok

CHANNELS = {
    # tên: thư mục dưới <data>/import, file vào (web -> worker), mẫu file vào thêm, file ra (worker -> web), khả năng cần
    "fetch": {"dir": "fetch", "in": ["queue.json", "cleanup.json"], "out": ["state.json", "cleanup-state.json", "rclone.log"],
              "needs": ["cloud_mounts", "nas_write"]},
    "yt-admin": {"dir": "yt", "in": ["delete.json", "move.json", "series.json"],
                 "out": ["delete-state.json", "move-state.json", "series-state.json"], "needs": ["nas_write"]},
    "subs": {"dir": "subs", "in": ["ops.json"], "in_re": r"out/[A-Za-z0-9_-]{4,40}\.(comm|gen)\.srt",
             "out": ["state.json"], "needs": ["nas_write"]},
    "import": {"dir": "", "in": ["request.json", "stop"], "consume": ["request.json", "stop"],
               "out": ["status.json", "cron.log"], "out_re": r"run-[\d-]+\.log", "needs": ["cloud_mounts"]},
}
MAX_FILE = 8 * 1024 * 1024


def kind_of(name):
    return "channel:" + name


def enabled():
    names = [x.strip() for x in os.environ.get("HGVM_WORKER_CHANNELS", "").split(",") if x.strip()]
    return [n for n in names if n in CHANNELS]


def ensure_channels():
    """Đầu não: mỗi kênh bật có đúng một việc chờ/đang giữ."""
    if config.settings.standby:
        return
    for n in enabled():
        worker_api.enqueue(kind_of(n), {"name": n}, needs=CHANNELS[n]["needs"], priority=10,
                           dedupe_key=kind_of(n), max_attempts=10 ** 9)


def chan_dir(name):
    d = os.path.join(config.settings.data_dir, "import", CHANNELS[name]["dir"])
    os.makedirs(d, exist_ok=True)
    return d


def sha(b):
    return hashlib.sha256(b).hexdigest()


def in_files(name):
    """Các file vào hiện có trên đầu não (đường dẫn tương đối trong thư mục kênh)."""
    c, d = CHANNELS[name], chan_dir(name)
    out = [f for f in c["in"] if os.path.isfile(os.path.join(d, f))]
    if c.get("in_re"):
        rx = re.compile(c["in_re"])
        for root, _, files in os.walk(d):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), d).replace(os.sep, "/")
                if rx.fullmatch(rel):
                    out.append(rel)
    return out


def pull(name, have):
    """have: {đường dẫn: sha} worker đang có -> trả file đổi/mới (base64) + danh sách cần xoá."""
    d = chan_dir(name)
    files, cur = {}, set()
    for rel in in_files(name):
        p = os.path.join(d, rel)
        if os.path.getsize(p) > MAX_FILE:
            continue
        b = open(p, "rb").read()
        cur.add(rel)
        if have.get(rel) != sha(b):
            files[rel] = base64.b64encode(b).decode()
    c = CHANNELS[name]
    allowed = set(c["in"]) - set(c.get("consume") or [])   # lệnh một lần: runner tự xoá, đầu não không ra lệnh xoá
    rx = re.compile(c["in_re"]) if c.get("in_re") else None
    delete = [rel for rel in have if rel not in cur and (rel in allowed or (rx and rx.fullmatch(rel)))]
    return files, delete


def ack(name, acks):
    """Worker đã nhận lệnh một lần {đường dẫn: sha} -> xoá trên đầu não nếu nội dung vẫn đúng bản đó."""
    d, n = chan_dir(name), 0
    for rel, h in (acks or {}).items():
        if rel not in (CHANNELS[name].get("consume") or []):
            continue
        p = os.path.join(d, rel)
        try:
            if sha(open(p, "rb").read()) == h:
                os.remove(p)
                n += 1
        except OSError:
            pass
    return n


def spec(name):
    c = CHANNELS[name]
    return {"dir": c["dir"], "out": c["out"], "out_re": c.get("out_re") or "", "consume": c.get("consume") or []}


def push(name, files):
    """Ghi file ra (trạng thái) từ worker vào thư mục kênh – chỉ tên trong danh sách, ghi nguyên tử."""
    d = chan_dir(name)
    allowed = set(CHANNELS[name]["out"])
    rx = re.compile(CHANNELS[name]["out_re"]) if CHANNELS[name].get("out_re") else None
    n = 0
    for rel, b64 in (files or {}).items():
        if rel not in allowed and not (rx and isinstance(rel, str) and rx.fullmatch(rel)):
            raise ApiError(400, f"File không thuộc kênh {name}: {rel}")
        b = base64.b64decode(b64)
        if len(b) > MAX_FILE:
            b = b[-MAX_FILE:]          # nhật ký dài: giữ phần cuối
        tmp = os.path.join(d, "." + rel + ".tmp")
        with open(tmp, "wb") as f:
            f.write(b)
        os.replace(tmp, os.path.join(d, rel))
        n += 1
    return n


def _holder(request, name):
    w = worker_api._worker(request)
    if name not in CHANNELS:
        raise ApiError(404, "Không có kênh này")
    r = db.q1("SELECT id FROM jobs WHERE kind=? AND status='running' AND worker_id=?", (kind_of(name), w["id"]))
    if not r:
        raise ApiError(409, "Worker không giữ kênh này", "lease_lost")
    return w


# Gói ổn định 3 (06/12/2026): kiểm worker/kênh + đọc/ghi tệp chạy trên LUỒNG PHỤ (trước đây pull đọc tệp ngay trên
# vòng sự kiện -> web đứng 1,0–1,9 s khi luồng quét giữ CPU). Body vẫn đọc trên vòng sự kiện.
def _pull(request, b):
    name = request.path_params["name"]
    _holder(request, name)
    files, delete = pull(name, b.get("have") or {})
    return ok({"files": files, "delete": delete, "spec": spec(name)})


def _ack(request, b):
    name = request.path_params["name"]
    _holder(request, name)
    return ok({"removed": ack(name, b.get("acks") or {})})


def _push(request, b):
    name = request.path_params["name"]
    _holder(request, name)
    return ok({"written": push(name, b.get("files") or {})})


api_pull = worker_api.offload(_pull)
api_ack = worker_api.offload(_ack)
api_push = worker_api.offload(_push)


routes = [
    Route("/api/worker/channel/{name}/pull", api_pull, methods=["POST"]),
    Route("/api/worker/channel/{name}/push", api_push, methods=["POST"]),
    Route("/api/worker/channel/{name}/ack", api_ack, methods=["POST"]),
]
