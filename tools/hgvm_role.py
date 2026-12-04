#!/usr/bin/env python3
"""hgvm-role – quyết định máy nào là ĐẦU NÃO HGVM (GĐ A, docs/ha-plan.md trên .178).

Vai trò: brain (đầu não: web ghi được, Telegram, scheduler, NetBird…) | secondary (dự phòng, web HGVM_STANDBY)
         | fenced (vừa mất quyền: dừng ngay dịch vụ đầu não rồi về secondary).

Nhân chứng = file lease trên NAS (thư mục ghi được qua tài khoản hgvm-writer):
    <lease_dir>/lease.json  {"holder": "178"|"home", "epoch": N, "seq": M, "renewed_nas": giờ NAS lúc ghi, ...}
- Đầu não gia hạn mỗi RENEW_SEC (seq+1). Tuổi lease đo bằng GIỜ NAS đọc qua SMB2 (smb_time.py): giờ NAS bây giờ −
  renewed_nas; không dùng đồng hồ máy, không dùng mtime (máy ghi đặt mtime – thử lệch +300 s 04/12/2026). Mốc vượt giờ
  NAS > SKEW_TOL_SEC hoặc thiếu mốc = BẤT THƯỜNG: cảnh báo, không tin -> không nhận quyền. Thêm lớp thứ hai: lease chỉ coi là "chết" khi nội dung (seq) KHÔNG đổi
  trong STALE_SEC đo bằng đồng hồ đơn điệu (monotonic) của chính máy đang xem.
- Nhận quyền chỉ khi ĐỦ: lease của máy kia chết (cả 2 cách đo ≥ STALE_SEC) + máy kia không trả lời qua MỌI đường
  ≥ PEER_DOWN_SEC + đọc/ghi NAS được. Nhận = ghi holder=mình, epoch+1, rồi đọc lại đúng mới lên brain.
- Không đọc được NAS: không ai nhận quyền. Brain vẫn giữ vai nếu còn thấy gateway (NAS hỏng chứ không phải mình bị cô lập);
  mất cả NAS lẫn gateway ≥ ISOLATED_SEC -> tự fenced.
- Máy cũ sống lại, thấy holder=máy kia -> secondary. KHÔNG tự giành lại: trả quyền chỉ bằng `handback` (người dùng chạy).
- Chưa có lease.json: không ai tự lên brain (khởi tạo bằng `init --holder ...` do người dùng chạy).

Hành động: chạy hook <hooks_dir>/<vai trò> khi vai trò đổi; ghi <run_dir>/state.json và <run_dir>/prio
(keepalived track_file: brain +50, secondary 0, fenced -254 = FAULT).

Chạy:  hgvm_role.py --config /etc/hgvm-role.json run [--observe]     (observe: chỉ ghi nhật ký, không ghi lease/hook)
       hgvm_role.py --config ... status | init --holder home|178 | handback-lease --to 178 (dùng trong lệnh handback)
"""
import argparse
import json
import logging
import os
import socket
import subprocess
import sys
import time
import urllib.request
import ssl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smb_time import smb_server_time  # noqa: E402

RENEW_SEC = 30
STALE_SEC = 180        # lease chết khi không gia hạn ≥ 3 phút (giờ NAS + monotonic)
PEER_DOWN_SEC = 90     # máy kia im lặng qua mọi đường ≥ 90 s
ISOLATED_SEC = 120     # brain mất cả NAS lẫn gateway ≥ 2 phút -> tự fenced
PRIO = {"brain": 50, "secondary": 0, "fenced": -254}
SKEW_TOL_SEC = 5       # mốc lease vượt giờ NAS quá chừng này = bất thường (cảnh báo, không tin)
# GIỜ NAS: đọc qua SMB2 (smb_time.py, trường SystemTime) – KHÔNG dùng mtime: thử 04/12/2026 lệch +300 s cho thấy file mới /
# ghi đè lấy mtime theo MÁY GHI (chỉ đổi tên mới do NAS đặt). Lease mang renewed_nas = giờ NAS lúc ghi (do máy ghi đọc qua
# SMB), tuổi = giờ NAS bây giờ - renewed_nas -> không phụ thuộc đồng hồ máy nào.

log = logging.getLogger("hgvm-role")


# ---------------------------------------------------------------- quyết định (thuần, test được)
def decide(me, role, lease, lease_age_nas, lease_unchanged_mono, peer_down_for, nas_ok, gw_down_for, nas_down_for):
    """Trả (vai_trò_mới, hành_động). hành_động: none | renew | takeover | resume.
    lease: dict hoặc None (chưa có file); nas_ok=False: không đọc được NAS (lease vô nghĩa)."""
    if not nas_ok:
        if role == "brain":
            if gw_down_for >= ISOLATED_SEC and nas_down_for >= ISOLATED_SEC:
                return "fenced", "none"          # mình bị cô lập: thôi làm đầu não
            return "brain", "none"               # NAS hỏng: không ai giành được, giữ phục vụ
        return ("secondary" if role == "fenced" else role or "secondary"), "none"
    if lease is None:
        return ("fenced" if role == "brain" else "secondary"), "none"   # chưa khởi tạo: không ai là brain
    holder = lease.get("holder")
    if holder == me:
        if role == "brain":
            return "brain", "renew"
        return "brain", "resume"                 # khởi động lại mà quyền vẫn của mình
    # quyền đang thuộc máy kia
    if role == "brain":
        return "fenced", "none"                  # đã bị nhận quyền (epoch lớn hơn)
    stale = lease_age_nas is not None and lease_age_nas >= STALE_SEC and lease_unchanged_mono >= STALE_SEC
    if stale and peer_down_for >= PEER_DOWN_SEC:
        return "brain", "takeover"
    return "secondary", "none"


# ---------------------------------------------------------------- lease trên NAS
class Lease:
    def __init__(self, d):
        self.d = d
        self.path = os.path.join(d, "lease.json")

    def read(self):
        """lease | None (chưa có file). OSError khi không đọc được NAS."""
        os.listdir(self.d)                       # chạm thư mục: lỗi nếu NAS mất
        if not os.path.exists(self.path):
            return None
        with open(self.path) as f:
            return json.load(f)

    def write(self, data):
        tmp = self.path + ".tmp-%s" % socket.gethostname()
        with open(tmp, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)


def make_nas_clock(cfg):
    """Hàm trả giờ NAS (giây epoch) qua SMB2; lỗi -> OSError/ValueError (coi như không đọc được NAS)."""
    ip = cfg.get("nas_ip", "192.168.88.240")
    return lambda: smb_server_time(ip)


def lease_age(lease, nas_now):
    """(tuổi theo giờ NAS | None, bất_thường | None). None = KHÔNG tin mốc -> không bao giờ coi là lease chết."""
    rn = lease.get("renewed_nas") if isinstance(lease, dict) else None
    if not isinstance(rn, (int, float)) or isinstance(rn, bool):
        return None, "lease không có mốc giờ NAS (renewed_nas) – không tin tuổi lease"
    age = nas_now - rn
    if age < -SKEW_TOL_SEC:
        return None, "mốc lease vượt giờ NAS %.0f s (> %d s) – không tin tuổi lease" % (-age, SKEW_TOL_SEC)
    return max(age, 0.0), None


# ---------------------------------------------------------------- kiểm tra máy kia
def http_ok(url, host_header=None, timeout=4):
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers={"Host": host_header} if host_header else {})
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return r.status == 200
    except Exception:  # noqa
        return False


def tcp_ok(ip, port, timeout=3):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def ping_ok(ip):
    return subprocess.run(["ping", "-c1", "-W2", ip], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def peer_alive(cfg):
    """Máy kia còn sống nếu BẤT KỲ đường nào trả lời: ping, SSH 22, HTTPS 443 (Caddy) trên các IP của nó."""
    for ip in cfg["peer_ips"]:
        if ping_ok(ip) or tcp_ok(ip, 22) or tcp_ok(ip, 443):
            return True
    return False


# ---------------------------------------------------------------- vòng chạy
class Daemon:
    def __init__(self, cfg, observe=False, clock=time.monotonic, nas_clock=None):
        self.cfg, self.observe, self.clock = cfg, observe, clock
        self.nas_clock = nas_clock or make_nas_clock(cfg)
        self.anomaly = None
        self.skew_warned = None
        self.me = cfg["me"]
        self.lease = Lease(cfg["lease_dir"])
        self.role = None
        self.last_seen_peer = clock()
        self.last_gw = clock()
        self.last_nas = clock()
        self.last_lease_key = None
        self.lease_changed_at = clock()

    def _set_role(self, new):
        if new == self.role:
            return
        log.warning("VAI TRÒ %s -> %s%s", self.role, new, " (observe: không chạy hook)" if self.observe else "")
        old, self.role = self.role, new
        self._write_state()
        if not self.observe:
            hook = os.path.join(self.cfg.get("hooks_dir", "/etc/hgvm-role/hooks"), new)
            if os.access(hook, os.X_OK):
                r = subprocess.run([hook, old or "", new], timeout=300)
                log.warning("hook %s -> %s", hook, r.returncode)
            if new == "fenced":                  # fenced chỉ là bước dừng dịch vụ, sau đó về secondary
                self.role = "secondary"
                self._write_state()

    def _write_state(self, extra=None):
        d = self.cfg.get("run_dir")
        if not d or self.observe:
            return
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "prio.tmp"), "w") as f:
            f.write("%d\n" % PRIO.get(self.role, 0))
        os.replace(os.path.join(d, "prio.tmp"), os.path.join(d, "prio"))
        with open(os.path.join(d, "state.json.tmp"), "w") as f:
            json.dump(dict(role=self.role, me=self.me, at=time.time(), lease_anomaly=self.anomaly, **(extra or {})), f)
        os.replace(os.path.join(d, "state.json.tmp"), os.path.join(d, "state.json"))

    def step(self):
        now = self.clock()
        if peer_alive(self.cfg):
            self.last_seen_peer = now
        if ping_ok(self.cfg.get("gateway", "192.168.88.1")):
            self.last_gw = now
        nas_ok, lease, age, nas_now, anomaly = True, None, None, None, None
        try:
            lease = self.lease.read()
            nas_now = self.nas_clock()
            if lease is not None:
                age, anomaly = lease_age(lease, nas_now)
            self.last_nas = now
        except (OSError, ValueError) as e:
            nas_ok = False
            log.error("không đọc được lease/giờ NAS: %s", e)
        if anomaly != self.anomaly:
            if anomaly:
                log.warning("LEASE BẤT THƯỜNG: %s (lease=%s)", anomaly, lease)
            else:
                log.warning("lease hết bất thường")
            self.anomaly = anomaly
            if self.role:
                self._write_state()
        if nas_now is not None:
            skew = time.time() - nas_now
            bad = abs(skew) > SKEW_TOL_SEC
            if bad != bool(self.skew_warned):
                log.warning("giờ máy này lệch NAS %+.1f s%s", skew, "" if bad else " – đã ổn")
                self.skew_warned = bad
        key = json.dumps(lease, sort_keys=True) if lease else None
        if key != self.last_lease_key:
            self.last_lease_key, self.lease_changed_at = key, now
        new, action = decide(self.me, self.role or "secondary", lease, age, now - self.lease_changed_at,
                             now - self.last_seen_peer, nas_ok, now - self.last_gw, now - self.last_nas)
        log.info("me=%s role=%s lease=%s age_nas=%s unchanged=%.0fs peer_down=%.0fs nas=%s -> %s/%s",
                 self.me, self.role, lease, None if age is None else round(age), now - self.lease_changed_at,
                 now - self.last_seen_peer, nas_ok, new, action)
        if action == "takeover" and not self.cfg.get("auto_takeover", True):
            # chưa bật tự nhận quyền (vd .178 trước GĐ C: chưa có đồng bộ DB ngược) -> chỉ báo, vẫn là dự phòng
            log.warning("ĐỦ ĐIỀU KIỆN NHẬN QUYỀN nhưng auto_takeover=false – giữ secondary (nhận tay: init/handback)")
            new, action = "secondary", "none"
        if action in ("takeover", "renew", "resume") and not self.observe:
            if action == "takeover":
                data = {"holder": self.me, "epoch": int(lease.get("epoch", 0)) + 1, "seq": 0}
            else:
                data = dict(lease, seq=int(lease.get("seq", 0)) + 1)
            data.update(host=socket.gethostname(), renewed_at=time.time(), renewed_nas=nas_now)
            self.lease.write(data)
            back = self.lease.read()
            if not back or back.get("holder") != self.me or back.get("epoch") != data["epoch"]:
                log.error("ghi lease xong đọc lại không khớp (%s) – KHÔNG lên brain", back)
                new = "fenced" if self.role == "brain" else "secondary"
        self._set_role(new)

    def run(self):
        while True:
            try:
                self.step()
            except Exception:  # noqa
                log.exception("step")
            time.sleep(RENEW_SEC if self.role == "brain" else 10)


def parse_duration(txt):
    n, unit = int(txt[:-1]), txt[-1]
    sec = n * {"s": 1, "m": 60, "h": 3600}[unit]
    if not 0 < sec <= 7200:
        raise ValueError("bảo trì tối đa 2h")
    return sec


def maint(run_dir, action, duration="15m", now=None):
    """Bảo trì: ghi thời điểm hết hạn vào <run_dir>/maintenance (hgvm-web-check.sh đọc). Tự hết hạn, không quên tắt được."""
    now = now or time.time()
    p = os.path.join(run_dir, "maintenance")
    if action == "on":
        os.makedirs(run_dir, exist_ok=True)
        until = int(now + parse_duration(duration))
        with open(p, "w") as f:
            f.write("%d\n" % until)
        return "bảo trì BẬT tới %s" % time.strftime("%H:%M:%S", time.localtime(until))
    if action == "off":
        if os.path.exists(p):
            os.remove(p)
        return "bảo trì TẮT"
    try:
        until = int(open(p).read().strip())
        return ("bảo trì còn %d s" % (until - now)) if until > now else "bảo trì đã hết hạn"
    except (OSError, ValueError):
        return "không bảo trì"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default="/etc/hgvm-role.json")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--observe", action="store_true")
    sub.add_parser("status")
    i = sub.add_parser("init")
    i.add_argument("--holder", required=True, choices=["home", "178"])
    h = sub.add_parser("handback-lease")
    h.add_argument("--to", required=True, choices=["home", "178"])
    m = sub.add_parser("maint", help="chế độ bảo trì: kiểm tra web báo khoẻ để VIP không nhảy khi khởi động lại có kế hoạch")
    m.add_argument("action", choices=["on", "off", "status"])
    m.add_argument("duration", nargs="?", default="15m", help="vd 10m, 1h (tối đa 2h)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(a.config) as f:
        cfg = json.load(f)
    lease = Lease(cfg["lease_dir"])
    if a.cmd == "maint":
        print(maint(cfg.get("run_dir", "/run/hgvm-role"), a.action, a.duration))
        return
    if a.cmd == "run":
        Daemon(cfg, observe=a.observe).run()
    elif a.cmd == "status":
        data, nas_now = lease.read(), make_nas_clock(cfg)()
        age, anomaly = lease_age(data, nas_now) if data else (None, None)
        print(json.dumps({"lease": data, "age_nas": None if age is None else round(age, 1), "anomaly": anomaly,
                          "may_lech_nas": round(time.time() - nas_now, 1)}, ensure_ascii=False))
    elif a.cmd == "init":
        data = lease.read()
        if data:
            sys.exit("lease đã có: %s – không khởi tạo đè" % data)
        lease.write({"holder": a.holder, "epoch": 1, "seq": 0, "host": socket.gethostname(), "note": "init",
                     "renewed_at": time.time(), "renewed_nas": make_nas_clock(cfg)()})
        print("đã tạo lease holder=%s epoch=1" % a.holder)
    elif a.cmd == "handback-lease":
        data = lease.read()
        if not data:
            sys.exit("chưa có lease")
        lease.write({"holder": a.to, "epoch": int(data["epoch"]) + 1, "seq": 0, "host": socket.gethostname(),
                     "note": "handback", "renewed_at": time.time(), "renewed_nas": make_nas_clock(cfg)()})
        print("lease -> %s epoch=%d" % (a.to, int(data["epoch"]) + 1))


if __name__ == "__main__":
    main()
