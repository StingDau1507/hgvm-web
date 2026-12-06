#!/usr/bin/env python3
"""Dịch vụ trên Ubuntu host: chạy auto_import.py khi trang Quản Trị yêu cầu.

Website (container) chỉ đọc NAS, nên không tự di chuyển phim. Nó ghi yêu cầu vào thư mục
<data>/import/, dịch vụ này (systemd, user thường) đọc yêu cầu và chạy lệnh CỐ ĐỊNH:
    python3 auto_import.py --auto-full
(giống cron 18:35: chuyển phim + chuẩn hoá tên/phụ đề/poster/info.json qua Scan Engine). Nội dung yêu cầu không bao giờ được ghép vào lệnh.

Giao tiếp qua file trong --data:
  request.json   website ghi {"id": "...", "by": "tên"}  -> chạy
  stop           website ghi -> gửi Ctrl+C (script dừng an toàn sau phim đang xử lý)
  status.json    dịch vụ ghi trạng thái
  run-<ts>.log   log từng lượt (giữ 15 lượt gần nhất)
  cron.log       đuôi log của lượt cron đang chạy (nếu có)

Tải phim được yêu cầu từ cloud (Fetcher): website ghi fetch/queue.json (nguồn, thư mục, danh sách file, thư mục chờ),
dịch vụ kiểm tra lại mọi trường theo danh sách cho phép của RIÊNG nó, chép bằng rclone vào
<download-root>/.hgvm-fetch/ (ẩn với script nhập phim), mỗi lượt tối đa 3 yêu cầu (phim bộ: 3 tập/lượt, rồi xếp
xuống cuối hàng), chuyển vào <download-root>/<Movies|TV Shows>/<thư mục chờ>/<Tên (Năm) {tmdb-ID}>/ rồi chạy
nhập phim như nút "Chạy nhập phim". Trạng thái ghi ở fetch/state.json. Không ghi đè file có sẵn.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import socket
import sys
import threading
import time

KEEP_LOGS = 15


def now():
    return int(time.time())


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


INSTALLED_SCRIPT = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "importer", "auto_import.py"))


def _parent_has(pid, needle):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            ppid = f.read().rsplit(b")", 1)[1].split()[1].decode()
        with open(f"/proc/{ppid}/cmdline", "rb") as f:
            return needle in f.read()
    except (OSError, IndexError):
        return False


def other_runs(own_pid, script=None):
    """PID các tiến trình khác đang chạy CÙNG file script (vd. cron lúc 18:35)."""
    want = os.path.realpath(script) if script else None
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == own_pid:
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if len(args) > 1 and os.path.basename(args[0]).startswith(b"python"):
            for a in args[1:3]:
                if not a.endswith(b"auto_import.py"):
                    continue
                if want is None:
                    out.append(int(pid)); break
                try:  # đường dẫn tương đối -> tính theo thư mục làm việc của tiến trình đó
                    path = os.path.realpath(os.path.join(os.readlink(f"/proc/{pid}/cwd"), a.decode("utf-8", "replace")))
                except OSError:
                    # tiến trình của root (cron 18:35) -> không đọc được thư mục làm việc. Nhận ra lượt cron qua tiến
                    # trình cha "flock … hgvm-auto-import.lock" (tools/import_cron.sh), chỉ khi runner theo dõi đúng
                    # script cài đặt (trước đây bỏ sót: trang Quản Trị ghi "Đang nghỉ" trong khi cron chạy hàng giờ)
                    if want == INSTALLED_SCRIPT and _parent_has(pid, b"hgvm-auto-import.lock"):
                        out.append(int(pid)); break
                    continue
                if path == want:
                    out.append(int(pid)); break
    return out


def tail(path, n=400):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            return b"\n".join(f.read().splitlines()[-n:]).decode("utf-8", "replace")
    except OSError:
        return ""


def nas_ok(roots):
    """Chốt chặn: NAS phải đọc được và không trống (Xpen hay lỗi sau khi tắt/bật)."""
    for r in roots:
        try:
            if not os.listdir(r):
                return f"Thư mục {r} trống – NAS có thể đang lỗi"
        except OSError as e:
            return f"Không đọc được {r}: {e}"
    return None


# ---------- tải phim từ cloud ----------
SOURCES = {  # tên nguồn (website gửi) -> remote rclone; chỉ những nguồn này được chép
    "TV1K": "gdrive_tv1k:", "TV1K1": "gdrive_tv1k1:", "LTTA_2024": "gdrive_ltta-2024:",
    "LTTA_Meback": "gdrive_ltta-meback:", "LTTA_New": "gdrive_ltta-new:",
}
CATEGORIES = {
    "movie": ("Movies", {"Hot", "Animation", "Main"}),
    "tv": ("TV Shows", {"US", "Asian [Korean]", "Asian [Chinese]", "Asian [TVB]", "Asian [Japanese]", "Asian [Thai]",
                        "Asian [Vietnamese]", "Asian [Khác]", "Animation", "Documentary", "Reality"}),
}
FILE_EXTS = (".mkv", ".mp4", ".ts", ".avi", ".m4v", ".mov", ".wmv", ".flv", ".m2ts",
             ".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".jpg", ".jpeg", ".png", ".json")
RE_DEST = re.compile(r"^[^/\\\x00-\x1f]{1,200} \{tmdb-\d+\}$")
PER_ROUND = 3      # số yêu cầu mỗi lượt trước khi chạy nhập phim
EPS_PER_TURN = 3   # phim bộ: số tập mỗi lượt
COPY_ATTEMPTS = 3
AUX_EXTS = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".jpg", ".jpeg", ".png", ".json")  # file phụ: thiếu vẫn nhập phim


RE_SE = re.compile(r"[Ss]\d{1,2}[ ._-]?[Ee]\d{1,4}")
RE_EP = re.compile(r"^S\d{2}E\d{2,4}$")


def staged_names(files):
    """Tên file khi gom về một thư mục: tập không ghi mùa trong tên ("Season 2/Tên - E01.mkv") -> "S02E01 - Tên - E01.mkv"
    để script nhập phim không nhầm mùa; trùng tên (poster.jpg ở mỗi mùa) -> thêm tên thư mục cha."""
    out, used = {}, set()
    for f in files:
        name = os.path.basename(f["rel"])
        if f.get("ep") and RE_EP.match(f["ep"]) and not RE_SE.search(name):
            name = f"{f['ep']} - {name}"
        if name in used:
            parent = os.path.basename(os.path.dirname(f["rel"])) or "x"
            name = f"{parent} - {name}"
        used.add(name)
        out[f["rel"]] = name
    return out


def has_video(d):
    try:
        return any(f.lower().endswith(FILE_EXTS[:9]) for _, _, fs in os.walk(d) for f in fs)
    except OSError:
        return False


def host_of(url):
    from urllib.parse import urlsplit
    return urlsplit(url or "").hostname or "?"


def aio_url_ok(url, allow_private=False):
    """URL nguồn AIOStreams: http(s), không user:pass, host công khai (không vào mạng nội bộ)."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    if not isinstance(url, str) or len(url) > 8000 or any(c in url for c in "\r\n\x00 "):
        return False
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        return False
    if allow_private:
        return True
    try:
        for info in socket.getaddrinfo(p.hostname, None):
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                return False
    except (OSError, ValueError):
        return False
    return True


def clean_headers(h):
    out = {}
    if isinstance(h, dict):
        for k, v in list(h.items())[:20]:
            k, v = str(k), str(v)
            if re.fullmatch(r"[A-Za-z0-9-]{1,64}", k) and k.lower() not in ("host", "content-length", "connection") \
                    and "\r" not in v and "\n" not in v and len(v) <= 2000:
                out[k] = v
    return out


AIO_MIN_DUR = 120  # mọi video AIOStreams ít nhất 2 phút (video giữ chỗ của addon thường 5–30 giây)


def probe_duration(ffprobe, path):
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
                             capture_output=True, text=True, timeout=120).stdout.strip()
        return float(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def safe_rel(rel):
    return bool(rel) and not rel.startswith("/") and "\x00" not in rel and ".." not in rel.split("/")


class Fetcher:
    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "fetch")
        os.makedirs(self.dir, exist_ok=True)
        self.staging = os.path.join(a.download_root, ".hgvm-fetch")
        self.ready = os.path.join(self.staging, "ready")  # vùng nhập riêng cho phim yêu cầu (script nhập chạy riêng ở đây)
        st = read_json(self.p("state.json")) or {}
        self.jobs = st.get("jobs") or {}          # id -> {status, done[], bytes_done, error, title}
        self.rotation = st.get("rotation") or []  # thứ tự lần lượt (id)
        self.round = st.get("round") or []        # [{id, files[]}] của lượt hiện tại
        self.phase = st.get("phase") or "idle"    # idle | copying | importing
        self.copy = None                          # (Popen, job id, file, đích tạm, lần thử)
        self.message = None
        if self.phase == "copying":               # khởi động lại giữa chừng: chép tiếp, file dở chép lại từ đầu
            self._clean_partials()

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        write_json(self.p("state.json"), {"heartbeat": now(), "phase": self.phase, "jobs": self.jobs,
                                          "rotation": self.rotation, "round": self.round, "message": self.message,
                                          "current": self.copy and {"id": self.copy[1], "file": self.copy[2]["rel"]}})

    # --- hàng đợi từ website (chỉ dữ liệu, kiểm tra lại toàn bộ) ---
    def load_queue(self):
        q = read_json(self.p("queue.json")) or {}
        out = {}
        for j in q.get("jobs") or []:
            try:
                jid, kind = str(int(j["id"])), j["kind"]
                top, cats = CATEGORIES[kind]
                aio = j["source"] == "AIO"
                assert (aio or j["source"] in SOURCES) and safe_rel(j["rel"]) and j["category"] in cats
                assert RE_DEST.match(j["dest_name"]) and not j["dest_name"].startswith(".")
                files = []
                for f in j["files"]:
                    rel = f["rel"]
                    assert safe_rel(rel) and rel.lower().endswith(FILE_EXTS)
                    x = {"rel": rel, "size": int(f.get("size") or 0), "ep": f.get("ep")}
                    if aio:  # một file phẳng (không thư mục con) + đúng một trong: URL http(s) / file phụ đề đã chuẩn bị
                        assert "/" not in rel and not rel.startswith(".")
                        if f.get("local"):
                            assert re.fullmatch(r"subs/\d+/[^/]+", f["local"]) and safe_rel(f["local"])
                            x["local"] = f["local"]
                        else:
                            assert aio_url_ok(f.get("url"), self.a.allow_private)
                            x.update(url=f["url"], hls=bool(f.get("hls")), headers=clean_headers(f.get("headers")),
                                     min_dur=max(AIO_MIN_DUR, int(f.get("min_dur") or 0)))
                    files.append(x)
                out[jid] = dict(kind=kind, top=top, source=j["source"], rel=j["rel"], category=j["category"], aio=aio,
                                dest_name=j["dest_name"], files=files, names=staged_names(files), backlog=bool(j.get("backlog")))
            except (KeyError, TypeError, ValueError, AssertionError):
                self.jobs.setdefault(str(j.get("id")), {}).update(status="error", error="Việc tải không hợp lệ (bị từ chối)")
        return out

    def remaining(self, jid, job):
        done = set(self.jobs.get(jid, {}).get("done") or [])
        return [f for f in job["files"] if f["rel"] not in done]

    def turn_files(self, job, rest):
        if job["kind"] == "movie":
            return rest
        eps = []
        for f in rest:  # file không rõ tập (poster, info.json…) đi cùng lượt; tập theo thứ tự
            if f["ep"] and f["ep"] not in eps:
                eps.append(f["ep"])
        take = set(eps[:EPS_PER_TURN])
        return [f for f in rest if not f["ep"] or f["ep"] in take]

    # --- vòng lặp ---
    def tick(self):
        queue = self.load_queue()
        for jid in list(self.jobs):  # việc bị huỷ trên website
            if jid not in queue and self.jobs[jid].get("status") in ("queued", "copying"):
                self.jobs[jid]["status"] = "cancelled"
        for jid in queue:
            st = self.jobs.setdefault(jid, {"status": "queued", "done": [], "bytes_done": 0})
            if st.get("status") in ("cancelled", None):
                st["status"] = "queued"
            if jid not in self.rotation and st.get("status") not in ("done", "error"):
                self.rotation.append(jid)
        self.rotation = [j for j in self.rotation if j in queue and self.jobs[j].get("status") not in ("done", "error")]
        if self.copy and self.copy[1] not in queue:  # huỷ giữa chừng
            self._kill_copy()
        self.round = [t for t in self.round if t["id"] in queue]

        if self.phase == "idle":
            if self.rotation and self.r.proc is None:
                self._plan_round(queue)
        if self.phase == "copying":
            self._step_copy(queue)
        if self.phase == "importing_wait" and self.r.proc is None and not self.other_import():
            self.r.start({"by": "tải từ cloud"}, trigger="cloud", env=self.import_env())
            if self.r.proc is not None:
                self.phase, self.message = "importing", None
        elif self.phase == "importing":
            self._step_import(queue)
        self.save()

    def _plan_round(self, queue):
        err = nas_ok(self.a.check)
        if err:
            self.message = err
            return
        need = 0
        self.round = []
        # yêu cầu của thành viên trước; việc tồn đọng chỉ chép khi không còn việc thành viên nào
        members = [j for j in self.rotation if not queue[j]["backlog"] and self.remaining(j, queue[j])]
        for jid in (members or list(self.rotation)):
            if len(self.round) >= PER_ROUND:
                break
            rest = self.remaining(jid, queue[jid])
            if not rest:
                continue
            files = self.turn_files(queue[jid], rest)
            self.round.append({"id": jid, "files": [f["rel"] for f in files]})
            need += sum(f["size"] for f in files)
        if not self.round:
            return
        free = shutil.disk_usage(self.a.download_root).free
        if free - need < self.a.min_free_gb * 1e9:
            self.message = f"Không đủ chỗ trống trên NAS (còn {free / 1e9:.0f} GB, cần {need / 1e9:.0f} GB + {self.a.min_free_gb} GB dự phòng)"
            self.round = []
            return
        self.message = None
        self.phase = "copying"
        for t in self.round:
            self.jobs[t["id"]]["status"] = "copying"

    def _next_file(self, queue):
        for t in self.round:
            done = set(self.jobs[t["id"]].get("done") or [])
            if self.jobs[t["id"]].get("status") == "error":
                continue
            for rel in t["files"]:
                if rel not in done:
                    f = next(x for x in queue[t["id"]]["files"] if x["rel"] == rel)
                    return t["id"], f
        return None, None

    def _blocked_reason(self):
        """Lần chép vừa rồi bị Google Drive từ chối (thử lại vô ích) -> tên lỗi."""
        try:
            with open(self.p("rclone.log"), "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 64 * 1024))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            return None
        tail = tail[tail.rfind("\n[") + 1:] if "\n[" in tail else tail  # chỉ phần của lần chép cuối
        for pat in ("cannotDownloadFile", "downloadQuotaExceeded"):
            if pat in tail:
                return pat
        return None

    def _job_staging(self, jid, job):
        return os.path.join(self.staging, jid, job["dest_name"])

    def _step_copy(self, queue):
        if self.copy:
            proc, jid, f, tmp, attempt = self.copy
            st = self.jobs[jid]
            if proc.poll() is None:
                st["bytes_partial"] = self._partial_size(tmp)
                return
            self.copy = None
            st.pop("bytes_partial", None)
            got = os.path.getsize(tmp) if os.path.isfile(tmp) else -1
            ok = proc.returncode == 0 and got >= 0 and (not f["size"] or got == f["size"]
                                                         or (queue[jid].get("aio") and abs(got - f["size"]) < f["size"] * 0.01))
            if ok and f.get("hls") and os.path.getsize(tmp) < 1_000_000:
                ok = False  # HLS hỏng/chỉ có playlist
            short = self._too_short(f, tmp) if ok else None
            if short:  # video giữ chỗ/file cụt: tải lại cũng vậy -> báo lỗi ngay, không nhập
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                if f.get("ep"):  # phim bộ: bỏ riêng tập này (coi như xong), các tập khác vẫn tải/nhập
                    st.setdefault("done", []).append(f["rel"])
                    st.setdefault("skipped", []).append(short)
                else:
                    st.update(status="error", error=short)
                    self._drop_job_files(jid, queue[jid])
                ok = None
            if ok is None:
                pass
            elif ok:
                st.setdefault("done", []).append(f["rel"])
                st["bytes_done"] = st.get("bytes_done", 0) + os.path.getsize(tmp)
            elif self._blocked_reason():
                st.update(status="error", error=f"Nguồn chặn tải ({self._blocked_reason()}): {f['rel']} (rclone mã {proc.returncode})")
            elif f["rel"].lower().endswith(AUX_EXTS) and (proc.returncode in (3, 4) or attempt + 1 >= COPY_ATTEMPTS):
                # phụ đề/ảnh/info.json bị xoá trên cloud (rclone mã 3/4 = không thấy) hoặc chép hỏng mãi: bỏ riêng file đó,
                # vẫn nhập video (30/11 #1863 Lizzie: thiếu 1 file .srt làm hỏng cả phim)
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                st.setdefault("done", []).append(f["rel"])
                st.setdefault("skipped", []).append(f"Bỏ file phụ không chép được: {f['rel']} (rclone mã {proc.returncode})")
            elif attempt + 1 < COPY_ATTEMPTS:
                if queue[jid].get("aio") and proc.returncode == 0 and os.path.exists(tmp):
                    # curl tải trọn mà sai dung lượng = nhận nhầm file khác (vd. video giữ chỗ khi debrid chưa sẵn): tải lại từ đầu,
                    # KHÔNG nối tiếp (-C -) lên file đó (27/11 #1146: 8 giây giữ chỗ + phần sau của phim = file 7,2 GB chỉ phát 8 giây)
                    os.remove(tmp)
                self._start_copy(jid, queue[jid], f, attempt + 1)
                return
            else:
                st.update(status="error", error=f"Chép lỗi {COPY_ATTEMPTS} lần: {f['rel']} (rclone mã {proc.returncode})")
        jid, f = self._next_file(queue)
        if jid:
            self._start_copy(jid, queue[jid], f, 0)
            return
        # chép xong lượt -> chuyển vào thư mục chờ rồi nhập phim
        if not any(self.jobs[t["id"]].get("status") != "error" and t["id"] in queue
                   and os.path.isdir(self._job_staging(t["id"], queue[t["id"]])) for t in self.round):
            # lượt không chép được gì (mọi việc lỗi quota/chặn): không có gì để nhập -> kết thúc ngay, không chờ
            # lượt nhập phim khác (24/11: cron --auto-full chạy hơn 2 giờ, 2 phim mới phải "Chờ lượt" suốt thời gian đó)
            self._finish_round(queue)
            return
        if self.other_import() or self.r.proc is not None:  # mọi lượt auto_import (kể cả cron bản cũ)
            self.message = "Đợi lượt nhập phim đang chạy xong"
            return
        moved = 0
        for t in self.round:
            st, job = self.jobs[t["id"]], queue[t["id"]]
            if st.get("status") == "error":
                continue
            moved += self._move_in(t["id"], job)
            st["status"] = "importing"
        if moved:
            self.phase = "importing"
            self.r.start({"by": "tải từ cloud"}, trigger="cloud", env=self.import_env())
            if self.r.proc is None:  # bị từ chối (NAS lỗi/cron) -> thử lại sau
                self.message = (self.r.status.get("last_refused") or {}).get("reason")
                self.phase = "importing_wait"
        else:
            self._finish_round(queue)

    def _too_short(self, f, tmp):
        """Video AIOStreams ngắn hơn mức tối thiểu (website tính theo thời lượng TMDB) -> lý do lỗi, không thì None."""
        need = f.get("min_dur")
        if not need:
            return None
        dur = probe_duration(self.a.ffprobe, tmp)
        if dur is None or dur >= need:
            return None
        return (f"File tải về chỉ dài {dur:.0f} giây (cần ≥ {need // 60} phút) – nguồn AIOStreams là video giữ chỗ/file cụt,"
                f" không nhập: {f['rel']}")

    def _drop_job_files(self, jid, job):
        """Việc bị loại: bỏ các file đã tải của việc ở vùng tạm (không nhập nửa vời)."""
        shutil.rmtree(os.path.join(self.staging, jid), ignore_errors=True)

    def _partial_size(self, tmp):
        d = os.path.dirname(tmp)
        try:
            return sum(e.stat().st_size for e in os.scandir(d) if e.name.startswith(os.path.basename(tmp)))
        except OSError:
            return 0

    def _start_copy(self, jid, job, f, attempt):
        dst_dir = self._job_staging(jid, job)
        os.makedirs(dst_dir, exist_ok=True)
        tmp = os.path.join(dst_dir, job["names"][f["rel"]])
        if job.get("aio"):
            return self._start_aio(jid, job, f, attempt, tmp)
        if attempt and os.path.exists(tmp):
            os.remove(tmp)  # lần trước chép hụt dung lượng
        src = SOURCES[job["source"]] if not self.a.source_root else os.path.join(self.a.source_root, job["source"]) + "/"
        cmd = [self.a.rclone, "copyto", src + job["rel"] + "/" + f["rel"], tmp,
               "--retries", "3", "--low-level-retries", "10", "--stats", "0", "--ignore-existing"]
        if self.a.bwlimit:
            cmd += ["--bwlimit", self.a.bwlimit]
        log = open(self.p("rclone.log"), "ab")
        log.write(f"\n[{time.strftime('%d/%m %H:%M:%S')}] #{jid} {job['source']}/{job['rel']}/{f['rel']} (lần {attempt + 1})\n".encode())
        log.flush()
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        log.close()
        self.copy = (proc, jid, f, tmp, attempt)

    def _start_aio(self, jid, job, f, attempt, tmp):
        """Nguồn AIOStreams: debrid HTTP -> curl (tải tiếp phần dở), HLS -> ffmpeg ghép MKV, phụ đề -> chép file cục bộ.
        Log chỉ ghi host – URL có thể chứa khoá debrid."""
        if f.get("local"):
            cmd = ["cp", "--", os.path.join(self.dir, f["local"]), tmp]
            what = "phụ đề Việt (AIOStreams)"
        elif f.get("hls"):
            if os.path.exists(tmp):
                os.remove(tmp)
            hdr = "".join(f"{k}: {v}\r\n" for k, v in f["headers"].items())
            cmd = [self.a.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-rw_timeout", "30000000",
                   "-protocol_whitelist", "http,https,tcp,tls,crypto"] + (["-headers", hdr] if hdr else []) + \
                  ["-i", f["url"], "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "matroska", tmp]
            what = "HLS " + host_of(f["url"])
        else:
            cmd = ["curl", "-sS", "-L", "--fail", "--max-redirs", "6", "--proto", "=http,https", "--proto-redir", "=http,https",
                   "--retry", "3", "--retry-delay", "10", "--connect-timeout", "30", "--speed-limit", "20000", "--speed-time", "180",
                   "-C", "-", "-o", tmp]
            for k, v in f["headers"].items():
                cmd += ["-H", f"{k}: {v}"]
            if self.a.bwlimit:
                cmd += ["--limit-rate", self.a.bwlimit]
            cmd.append(f["url"])
            what = "HTTP " + host_of(f["url"])
        log = open(self.p("rclone.log"), "ab")
        log.write(f"\n[{time.strftime('%d/%m %H:%M:%S')}] #{jid} AIOStreams {what} -> {job['names'][f['rel']]} (lần {attempt + 1})\n".encode())
        log.flush()
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        log.close()
        self.copy = (proc, jid, f, tmp, attempt)

    def _kill_copy(self):
        proc, jid, f, tmp, _ = self.copy
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.copy = None
        shutil.rmtree(os.path.join(self.staging, jid), ignore_errors=True)  # chỉ xoá vùng tạm của chính dịch vụ

    def _clean_partials(self):
        for jid, st in self.jobs.items():
            d = os.path.join(self.staging, jid)
            if not os.path.isdir(d):
                continue
            q = (read_json(self.p("queue.json")) or {}).get("jobs") or []
            job = next((j for j in q if str(j.get("id")) == jid), None)
            names = staged_names(job["files"]) if job else {}
            done = {names.get(r) for r in st.get("done") or []}
            for root, _, files in os.walk(d):
                for name in files:
                    if name not in done:
                        os.remove(os.path.join(root, name))

    def other_import(self):
        return False if self.a.ignore_other_runs else bool(other_runs(os.getpid()))

    def import_env(self):
        for top in ("Movies", "TV Shows"):
            os.makedirs(os.path.join(self.ready, top), exist_ok=True)
        return {"HGVM_IMPORT_MOVIES_ROOT": os.path.join(self.ready, "Movies"),
                "HGVM_IMPORT_TV_ROOT": os.path.join(self.ready, "TV Shows"), "HGVM_IMPORT_NO_CLOUD": "1"}

    def _move_in(self, jid, job):
        """Vùng tạm -> <download-root>/<Movies|TV Shows>/<thư mục chờ>/<tên>/ (cùng ổ: chỉ đổi tên). Không ghi đè."""
        src = self._job_staging(jid, job)
        if not os.path.isdir(src):
            return 0
        dst = os.path.join(self.ready, job["top"], job["category"], job["dest_name"])
        os.makedirs(dst, exist_ok=True)
        n = 0
        for name in os.listdir(src):
            target = os.path.join(dst, name)
            if os.path.exists(target):
                os.remove(os.path.join(src, name))  # đã có bản ở thư mục chờ -> giữ bản có sẵn
                continue
            os.rename(os.path.join(src, name), target)
            n += 1
        shutil.rmtree(os.path.join(self.staging, jid), ignore_errors=True)
        return n or int(bool(os.listdir(dst)))

    def _step_import(self, queue):
        if self.r.proc is not None:
            return
        self._finish_round(queue)

    def _finish_round(self, queue):
        last = self.r.status.get("last") or {}
        for t in self.round:
            jid = t["id"]
            st = self.jobs.get(jid)
            if not st or st.get("status") == "error" or jid not in queue:
                continue
            job = queue[jid]
            # thành công = thư mục của việc này đã được script chuyển đi (không còn video ở thư mục chờ hay LOCKED).
            # Không dựa vào mã thoát: script dừng mã 1 khi phim KHÁC trong Download-new lỗi quota cloud.
            base = os.path.join(self.ready, job["top"], job["category"])
            left = [d for d in (os.path.join(base, job["dest_name"]), os.path.join(base, "LOCKED", job["dest_name"]))
                    if has_video(d)]
            if left:
                st.update(status="error", error=f"Nhập phim chưa xử lý xong thư mục {job['category']}/{job['dest_name']}"
                                                f" (mã thoát {last.get('exit_code')}) – xem log nhập phim")
                continue
            if self.remaining(jid, job):
                st["status"] = "queued"  # phim bộ còn tập -> xuống cuối hàng, lượt sau tới yêu cầu khác
                if jid in self.rotation:
                    self.rotation.remove(jid)
                    self.rotation.append(jid)
            else:
                st.update(status="done", finished_at=now())
        # các yêu cầu đã làm trong lượt (phim lẻ xong / lỗi) rời hàng; phim bộ đã xuống cuối
        self.rotation = [j for j in self.rotation if self.jobs.get(j, {}).get("status") == "queued"]
        self.round = []
        self.phase = "idle"


# ---------- dọn phim đã xem (thùng rác) ----------
RE_TMDB_DIR = re.compile(r"\{tmdb-(\d+)\}$")
TRASH = ".hgvm-trash"


class Cleaner:
    """Chuyển thư mục phim website yêu cầu dọn vào <ổ>/.hgvm-trash (cùng ổ: chỉ đổi tên, tức thì), xoá hẳn sau
    trash_days ngày, khôi phục khi được yêu cầu. Website chỉ gửi dữ liệu (fetch/cleanup.json); mọi đường dẫn được kiểm tra
    lại theo luật riêng ở đây: chỉ thư mục <Movies|TV_Shows>/…/<Tên {tmdb-ID}> đúng mã, chỉ xoá hẳn trong .hgvm-trash
    và chỉ những gì chính dịch vụ đã chuyển vào (ghi trong fetch/cleanup-state.json)."""

    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "fetch")
        os.makedirs(self.dir, exist_ok=True)
        st = read_json(self.p("cleanup-state.json")) or {}
        self.items = st.get("items") or {}
        self.message = None
        self.last = 0
        self.mover = None  # (id, Popen rsync) – chỉ chuyển một phim một lúc

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        write_json(self.p("cleanup-state.json"), {"heartbeat": now(), "items": self.items, "message": self.message})

    def _busy(self):
        return self.r.proc is not None or self.r.fetcher.phase in ("importing", "importing_wait") or bool(other_runs(os.getpid()))

    def _validate(self, op):
        root = self.a.roots.get(op.get("root_key"))
        rel = op.get("rel_dir") or ""
        parts = rel.split("/")
        m = RE_TMDB_DIR.search(parts[-1])
        if not root or not safe_rel(rel) or len(parts) < 3 or parts[0] not in ("Movies", "TV_Shows") \
                or any(x.startswith(".") or not x for x in parts) or not m or int(m.group(1)) != int(op.get("tmdb_id") or -1):
            raise ValueError(f"Đường dẫn không được phép: {op.get('root_key')}/{rel}")
        return root, rel, parts

    def tick(self):
        if time.time() - self.last < 20:
            return
        self.last = time.time()
        q = read_json(self.p("cleanup.json")) or {}
        trash_days = max(1, min(60, int(q.get("trash_days") or 7)))
        self.message = None
        for op in q.get("ops") or []:
            try:
                sid = str(int(op["id"]))
            except (KeyError, TypeError, ValueError):
                continue
            st = self.items.get(sid) or {}
            try:
                if op.get("op") == "trash" and st.get("status") in (None, "restored"):
                    self._trash(sid, op)
                elif op.get("op") == "restore" and st.get("status") == "trashed":
                    self._restore(sid, st)
                elif op.get("op") == "move" and st.get("status") in (None, "moving", "error"):
                    self._move(sid, op, st)
                elif op.get("op") == "delete_src" and st.get("status") == "copied":
                    self._delete_src(sid, op, st)
                elif op.get("op") == "purge" and st.get("status") in (None, "src_deleted", "error") and st.get("op") != "purge_done":
                    self._purge_lib(sid, op)
            except ValueError as e:
                self.items[sid] = dict(st, status="error", error=str(e), at=now())
            except OSError as e:
                self.items[sid] = dict(st, status="error", error=f"Lỗi NAS: {e}", at=now())
        for sid, st in list(self.items.items()):
            if st.get("status") == "trashed" and now() - (st.get("at") or now()) > trash_days * 86400:
                try:
                    self._purge(sid, st)
                except OSError as e:
                    self.message = f"Xoá hẳn #{sid} lỗi: {e}"
        self.save()

    def _trash(self, sid, op):
        root, rel, parts = self._validate(op)
        if self._busy():
            self.message = "Đợi lượt nhập phim xong mới dọn"
            return
        err = nas_ok([os.path.join(root, parts[0])])
        if err:
            self.message = err
            return
        src = os.path.join(root, rel)
        if not os.path.isdir(src) or not os.path.realpath(src).startswith(os.path.realpath(root) + "/"):
            raise ValueError(f"Không thấy thư mục phim: {rel}")
        tdir = os.path.join(root, TRASH)
        os.makedirs(tdir, exist_ok=True)
        dst = os.path.join(tdir, f"{sid}-{parts[-1]}")
        if os.path.exists(dst):
            raise ValueError("Thùng rác đã có thư mục cùng tên")
        os.rename(src, dst)
        self.items[sid] = {"status": "trashed", "at": now(), "root_key": op["root_key"], "src": rel,
                           "trash": f"{TRASH}/{sid}-{parts[-1]}", "title": str(op.get("title") or "")[:200]}
        print(f"dọn phim: {rel} -> {TRASH}/", file=sys.stderr, flush=True)

    # --- chuyển phim sang ổ khác (thư viện theo dung lượng ổ) ---
    def _validate2(self, op, k_src, k_dst):
        a, rel, parts = self._validate({**op, "root_key": op.get(k_src)})
        b, _, _ = self._validate({**op, "root_key": op.get(k_dst)})
        if op.get(k_src) == op.get(k_dst):
            raise ValueError("Ổ nguồn và ổ đích trùng nhau")
        return a, b, rel, parts

    @staticmethod
    def _listing(d):
        out = {}
        for root, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if not x.startswith(".hgvm")]
            for f in files:
                p = os.path.join(root, f)
                out[os.path.relpath(p, d)] = os.path.getsize(p)
        return out

    def _move(self, sid, op, st):
        """rsync <ổ nguồn>/<rel> -> <ổ đích>/.hgvm-moving/<id>, so khớp từng file, rồi đổi tên vào đúng <rel> trên ổ đích.
        Bản cũ CHƯA bị xoá (website đổi đường dẫn trong DB xong mới gửi delete_src)."""
        src_root, dst_root, rel, parts = self._validate2(op, "src_root", "dst_root")
        if self.mover:
            if self.mover[0] != sid:
                return
            proc = self.mover[1]
            if proc.poll() is None:
                self.message = f"Đang chuyển {rel} sang {op['dst_root']}"
                return
            self.mover = None
            tmp = os.path.join(dst_root, ".hgvm-moving", sid)
            if proc.returncode != 0:
                raise ValueError(f"rsync lỗi (mã {proc.returncode}) – xem fetch/rclone.log")
            a, b = self._listing(os.path.join(src_root, rel)), self._listing(tmp)
            if not a or a != b:
                raise ValueError(f"Bản chép không khớp ({len(b)}/{len(a)} file)")
            dst = os.path.join(dst_root, rel)
            if os.path.exists(dst):
                raise ValueError("Ổ đích đã có thư mục này")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(tmp, dst)
            self.items[sid] = {"status": "copied", "at": now(), "op": "move", "src_root": op["src_root"], "dst_root": op["dst_root"],
                               "src": rel, "files": len(a), "bytes": sum(a.values()), "title": str(op.get("title") or "")[:200]}
            print(f"đã chép {rel}: {op['src_root']} -> {op['dst_root']} ({len(a)} file)", file=sys.stderr, flush=True)
            return
        err = nas_ok([os.path.join(src_root, parts[0]), os.path.join(dst_root, parts[0])])
        if err:
            self.message = err
            return
        src = os.path.join(src_root, rel)
        if not os.path.isdir(src):
            raise ValueError(f"Không thấy thư mục phim: {rel}")
        if os.path.exists(os.path.join(dst_root, rel)):
            raise ValueError("Ổ đích đã có thư mục này")
        need = int(op.get("size") or 0) + self.a.min_free_gb * 10**9
        if shutil.disk_usage(dst_root).free < need:
            raise ValueError("Ổ đích không đủ chỗ trống")
        tmp = os.path.join(dst_root, ".hgvm-moving", sid)
        os.makedirs(tmp, exist_ok=True)
        log = open(os.path.join(self.dir, "rclone.log"), "ab")
        log.write(f"\n[{time.strftime('%d/%m %H:%M:%S')}] chuyển #{sid} {op['src_root']}:{rel} -> {op['dst_root']}\n".encode())
        log.flush()
        cmd = ["rsync", "-rt", "--partial", "--whole-file", src + "/", tmp + "/"]
        if self.a.bwlimit:
            cmd.insert(1, f"--bwlimit={self.a.bwlimit}")
        self.mover = (sid, subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
        log.close()
        self.items[sid] = {"status": "moving", "at": now(), "op": "move", "src": rel, "title": str(op.get("title") or "")[:200]}

    def _delete_src(self, sid, op, st):
        """Bản ở ổ đích còn nguyên, khớp từng file -> xoá bản ở ổ nguồn."""
        src_root, dst_root, rel, parts = self._validate2(op, "src_root", "dst_root")
        if st.get("src") != rel or st.get("src_root") != op["src_root"] or st.get("dst_root") != op["dst_root"]:
            raise ValueError("Việc xoá bản cũ không khớp việc chuyển đã làm")
        err = nas_ok([os.path.join(src_root, parts[0]), os.path.join(dst_root, parts[0])])
        if err:
            self.message = err
            return
        src, dst = os.path.join(src_root, rel), os.path.join(dst_root, rel)
        b = self._listing(dst)
        if os.path.isdir(src):
            a = self._listing(src)
            if not b or any(b.get(k) != v for k, v in a.items()):
                raise ValueError("Bản ở ổ đích không còn đủ – không xoá bản cũ")
            shutil.rmtree(src)
        self.items[sid] = dict(st, status="src_deleted", at=now())
        print(f"đã xoá bản cũ {op['src_root']}:{rel}", file=sys.stderr, flush=True)

    def _purge_lib(self, sid, op):
        """Giữ chờ hết hạn, không ai xem, website đã kiểm tra lại TV1K -> xoá hẳn thư mục phim."""
        root, rel, parts = self._validate(op)
        if self._busy():
            self.message = "Đợi lượt nhập phim xong mới xoá"
            return
        err = nas_ok([os.path.join(root, parts[0])])
        if err:
            self.message = err
            return
        path = os.path.join(root, rel)
        if os.path.isdir(path):
            if not os.path.realpath(path).startswith(os.path.realpath(root) + "/"):
                raise ValueError("Đường dẫn không được phép")
            shutil.rmtree(path)
        self.items[sid] = {"status": "purged", "op": "purge_done", "at": now(), "root_key": op["root_key"], "src": rel,
                           "title": str(op.get("title") or "")[:200]}
        print(f"xoá hẳn (giữ chờ hết hạn): {op['root_key']}:{rel}", file=sys.stderr, flush=True)

    def _trash_path(self, st):
        root = self.a.roots.get(st.get("root_key"))
        t = st.get("trash") or ""
        if not root or not t.startswith(TRASH + "/") or not safe_rel(t) or t.count("/") != 1:
            raise ValueError("Bản ghi thùng rác không hợp lệ")
        return root, os.path.join(root, t)

    def _restore(self, sid, st):
        root, path = self._trash_path(st)
        dst = os.path.join(root, st["src"])
        if os.path.exists(dst):
            raise ValueError("Thư viện đã có lại thư mục này")
        if not os.path.isdir(path):
            raise ValueError("Không còn trong thùng rác")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(path, dst)
        self.items[sid] = dict(st, status="restored", at=now())

    def _purge(self, sid, st):
        root, path = self._trash_path(st)
        if nas_ok([root]):
            return  # NAS lỗi/trống -> để lần sau (không được coi là đã xoá)
        if os.path.isdir(path):
            shutil.rmtree(path)
        self.items[sid] = dict(st, status="purged", at=now())
        print(f"xoá hẳn khỏi thùng rác: {st.get('trash')}", file=sys.stderr, flush=True)


# ---------- phần YouTube (Video + Âm nhạc) ----------
RE_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
RE_FB_ID = re.compile(r"^[0-9]{12,25}$")        # video Facebook (01/12/2026): mã số dài; mã YouTube luôn đúng 11 ký tự
RE_SERIES_DIR = re.compile(r"^Media/Phim-Bo/([^/]+\{tmdb-ser-[a-z0-9]{6,16}\})$")   # phim bộ gom từ video YouTube/Facebook


def vid_ok(v):
    return isinstance(v, str) and bool(RE_YT_ID.match(v) or RE_FB_ID.match(v))


def vid_site(v):
    return "fb" if RE_FB_ID.match(v or "") else "yt"


def vid_url(v):
    return f"https://www.facebook.com/watch/?v={v}" if vid_site(v) == "fb" else "https://www.youtube.com/watch?v=" + v


def series_ok(sr):
    """Đích phim bộ trong việc tải: {dir: Media/Phim-Bo/<… {tmdb-ser-…}>, season, episode, name, title, year}."""
    if not isinstance(sr, dict) or not RE_SERIES_DIR.match(str(sr.get("dir") or "")) or str(sr["dir"]).split("/")[2].startswith("."):
        return None
    try:
        se, ep = int(sr.get("season")), int(sr.get("episode"))
    except (TypeError, ValueError):
        return None
    if not (0 <= se <= 99 and 1 <= ep <= 9999):
        return None
    return {"dir": sr["dir"], "season": se, "episode": ep, "name": str(sr.get("name") or "")[:200],
            "title": str(sr.get("title") or "")[:200], "year": int(sr["year"]) if str(sr.get("year") or "").isdigit() else None}


def ep_tag(se, ep):
    return f"S{se:02d}E{ep:02d}"
YT_KINDS = {"video": "Video", "music": "Am-Nhac", "karaoke": "Karaoke"}      # loại -> thư mục trong <media-root>
YT_MAX_DURATION = 4 * 3600
YT_MAX_DURATION_VIDEO = 24 * 3600   # mục Video nhận phim tổng hợp dài (khớp app/youtube.py)
YT_TIMEOUT = 3 * 3600
YT_TRIES = 2
# H.264 + AAC (phát không cần chuyển mã), tối đa 1080p; bỏ định dạng 18 (mp4 gộp sẵn) – YouTube trả 403 khi tải
_YTC = None


def _ytcookies():
    """app/ytcookies.py (chỉ thư viện chuẩn) – dùng chung với web; nạp theo đường dẫn, không cần gói app."""
    global _YTC
    if _YTC is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "hgvm_ytcookies", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "ytcookies.py"))
        _YTC = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_YTC)
    return _YTC


YT_FORMAT = ("bv[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv[height<=1080][vcodec^=avc1]+ba/"
             "bv[height<=1080]+ba/b[height<=1080][format_id!=18]/b[format_id!=18]")
FB_FORMAT = ("bv*[height<=1080][vcodec^=avc1]+ba/bv*[height<=1080]+ba/b[height<=1080]/hd/sd/b")
RE_PCT = re.compile(rb"\[download\]\s+([\d.]+)%")
# YouTube bắt "xác nhận không phải bot" ở một đường Internet (02/12/2026: đường FPT bị chặn ~1,5 giờ làm hỏng 1.285 việc)
RE_YT_BOT = re.compile(r"not a bot|cookies-from-browser or --cookies for the authentication|Sign in to confirm|"
                       # 04/12/2026: đường bị gỡ khỏi máy (IP .214 mất) -> lỗi tức thì, luồng đó làm hỏng 2.868 việc: coi như đường hỏng
                       r"Cannot assign requested address|Errno 99|Network is unreachable|No route to host", re.I)
YT_BOT_PAUSE = 1800   # đường bị chặn bot nghỉ 30 phút


def src_ok(ip):
    """Địa chỉ nguồn có gắn trên máy này không (bind thử)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as so:
            so.bind((ip, 0))
        return True
    except OSError:
        return False


class YtBotWall(RuntimeError):
    """Mọi đường đang bị YouTube chặn bot -> trả việc về hàng đợi (không tính là lỗi)."""


def series_info(d, title, year):
    """info.json của thư mục phim bộ (chỉ tạo khi chưa có – không ghi đè bản quản trị sửa)."""
    p = os.path.join(d, "info.json")
    if not os.path.exists(p):
        name = re.sub(r"\s*\{tmdb-[^}]*\}\s*$", "", title or "").strip()
        name = re.sub(r"\s*\((19|20)\d{2}\)\s*$", "", name).strip() or "Phim bộ"
        write_json(p, {"title_vi": name, "title_en": name, "year": year, "genres": ["Phim bộ"], "media_type": "tv",
                       "source": "online"})

RE_FB_STAT = re.compile(r"^[\d.,]+\s*[KMB]?\s*(views|reactions|comments|shares|plays|lượt xem|lượt thích|cảm xúc|bình luận|lượt chia sẻ)\b", re.I)
RE_FB_PART = re.compile(r"^(mùa|phần|season|tập|tap|ep|part)\s*\d", re.I)


def fb_title(title, desc="", uploader=""):
    """Tiêu đề video Facebook gọn: bỏ "1.2M views · 7.6K reactions |", tên trang, hashtag;
    "Mùa 1 - Mùa 3 | Tên" -> "Tên (Mùa 1-3)". Facebook ghép cả mô tả vào tiêu đề nên ưu tiên dòng đầu mô tả."""
    first = (desc or "").strip().split("\n")[0].strip()
    t = (title or "").strip()
    base = first if first and first.lower() not in ("", "facebook") else t.split("\n")[0]
    segs = [s.strip() for s in re.split(r"\s+\|\s+", base)]
    segs = [s for s in segs if s and not RE_FB_STAT.match(re.sub(r"^.*?·\s*", "", s) if "·" in s else s)
            and not RE_FB_STAT.match(s) and s != (uploader or "").strip()]
    segs = [re.sub(r"^(\s*[\[(【]\s*(\d{1,2}\s*\+|full|hd|4k|vietsub|thuyết minh|review)\s*[\])】])+\s*", "", s, flags=re.I) or s
            for s in segs]   # bỏ nhãn đầu "[16+]", "[FULL]"… để nhận "Mùa 7 - Mùa 9"
    parts = [s for s in segs if RE_FB_PART.match(s) and len(s) <= 40]
    main = [s for s in segs if s not in parts]
    name = max(main, key=len) if main else (parts.pop(0) if parts else "")
    name = re.sub(r"(^|\s)#\S+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" -–|·")
    for p in parts:
        p = re.sub(r"(mùa|phần|season|tập|tap|ep|part)\s*(\d+)\s*[-–]\s*(?:\1\s*)?(\d+)", r"\1 \2-\3", p, flags=re.I)
        name += f" ({p})"
    if not name or name.lower().startswith(("video by", "reel by", "facebook")):
        name = name if name and not name.lower().startswith(("video by", "reel by")) else (uploader and f"Video của {uploader}") or "Video Facebook"
    return name[:200]


def yt_clean(t, n=100):
    """Tên an toàn cho thư mục/file (không ký tự cấm, không ngoặc làm rối bộ đọc tên)."""
    t = re.sub(r'[\x00-\x1f/\\:*?"<>|{}\[\]()]', " ", t or "")
    t = re.sub(r"\s+", " ", t).strip(" .-_")
    return t[:n].rstrip(" .-_") or "YouTube"


class YtSlot:
    """Một luồng tải: số thứ tự, địa chỉ nguồn (đường Internet), việc đang làm."""

    def __init__(self, n, src):
        self.n, self.src = n, src           # src None = để hệ điều hành chọn (chế độ cũ, 1 luồng)
        self.thread = None
        self.cur = None                     # (id việc, Popen | None)
        self.pause_until = 0                # YouTube chặn bot ở đường này -> tạm không nhận việc

    def busy(self):
        return bool(self.thread and self.thread.is_alive())


def shared_worker_caps(a, extra=None):
    """Một runner = một token = MỘT worker trên đầu não; mỗi client (YouTube, kênh) gửi hello kèm caps và đầu não GHI ĐÈ
    bằng bản đến sau -> mọi client phải dùng CHUNG một dict caps (hợp của tất cả), không thì nửa số việc không khớp needs
    (lỗi phát hiện 05/12/2026 trước C-5: yt.fetch cần "yt", kênh cần "nas_write"/"cloud_mounts")."""
    caps = getattr(a, "_worker_caps", None)
    if caps is None:
        caps = {k: True for k in (getattr(a, "caps", "") or "").split(",") if k}
        caps["host"] = socket.gethostname()
        a._worker_caps = caps
    caps.update(extra or {})
    return caps


class YtFetcher:
    """Tải video YouTube đã được duyệt (website ghi yt/queue.json).
    --yt-sources rỗng: 1 luồng như cũ. Có danh sách địa chỉ nguồn: mỗi địa chỉ một luồng (yt-dlp --source-address),
    luồng nào rảnh thì lấy video kế tiếp trong hàng chung (đường nhanh gánh nhiều hơn); một luồng lỗi không dừng luồng khác.
    Chỉ dùng MÃ VIDEO (kiểm tra 11 ký tự) + loại từ website; tên/mô tả lấy lại từ YouTube.
    Ghi vào <media-root>/.hgvm-yt/<id>/ rồi chuyển vào <media-root>/<Video|Am-Nhac|Karaoke>/<Tên (Năm) {tmdb-yt-ID}>/."""

    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "yt")
        os.makedirs(self.dir, exist_ok=True)
        st = read_json(self.p("state.json")) or {}
        self.jobs = st.get("jobs") or {}     # id -> {gen, status, progress, error, path, tries, slot, src}
        self.message = None
        self.stop = False
        self.lock = threading.RLock()        # jobs dùng chung giữa các luồng
        srcs = [s.strip() for s in (getattr(a, "yt_sources", "") or "").split(",") if s.strip()]
        bad = [x for x in srcs if not src_ok(x)]
        if bad and len(bad) < len(srcs):   # địa chỉ nguồn không có trên máy (đã gỡ) -> bỏ luồng đó, ghi lại
            print("yt: bỏ đường không có trên máy:", ", ".join(bad), file=sys.stderr, flush=True)
            srcs = [x for x in srcs if x not in bad]
        self.multi = bool(srcs)
        self.slots = [YtSlot(i + 1, s) for i, s in enumerate(srcs)] or [YtSlot(1, None)]
        for js in self.jobs.values():        # khởi động lại giữa chừng -> tải lại (phần dở được --continue tải tiếp)
            if js.get("status") == "downloading":
                js["status"] = "queued"
        # GĐ B: --yt-api URL (+ HGVM_WORKER_TOKEN) -> nhận việc qua API đầu não thay vì queue.json
        self.api, self.api_jobs = None, {}   # api_jobs: id yêu cầu -> id việc trên đầu não
        if getattr(a, "yt_api", ""):
            from hgvm_worker import WorkerClient
            caps = shared_worker_caps(a, {"yt": True, "wan_ips": [s.src for s in self.slots if s.src]})
            self.api = WorkerClient(a.yt_api, caps=caps)

    # tương thích chỗ cũ (Runner tắt dịch vụ, website đọc "current")
    @property
    def cur(self):
        return next((s.cur for s in self.slots if s.cur), None)

    def p(self, name):
        return os.path.join(self.dir, name)

    def _set(self, js, **kw):
        with self.lock:
            js.update(kw)

    def save(self):
        with self.lock:
            jobs = json.loads(json.dumps(self.jobs))
            workers = [{"n": s.n, "src": s.src, "id": s.cur and s.cur[0]} for s in self.slots]
        cur = next((w["id"] for w in workers if w["id"]), None)
        write_json(self.p("state.json"), {"heartbeat": now(), "jobs": jobs, "message": self.message,
                                          "current": cur, "workers": workers})

    def wlog(self, slot, msg):
        """Nhật ký riêng từng luồng: yt/worker-<n>.log."""
        try:
            with open(self.p(f"worker-{slot.n}.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [luồng {slot.n} {slot.src or 'mặc định'}] {msg}\n")
        except OSError:
            pass

    @staticmethod
    def parse_job(j):
        """Kiểm tra một việc từ website (queue.json hoặc API): chỉ mã video hợp lệ + loại cho phép. Sai -> None."""
        try:
            jid, vid, kind = str(int(j["id"])), j["yt_id"], j["kind"]
            assert vid_ok(vid) and kind in YT_KINDS
            alt = j.get("alt")
            alt = alt if vid_ok(alt) and alt != vid else None
            sr = series_ok(j["series"]) if j.get("series") else None
            assert sr or not j.get("series")
            return {"id": jid, "yt_id": vid, "kind": kind, "gen": int(j.get("gen") or 0), "alt": alt, "series": sr}
        except (KeyError, TypeError, ValueError, AssertionError):
            return None

    def load_queue(self):
        out = []
        for j in (read_json(self.p("queue.json")) or {}).get("jobs") or []:
            pj = self.parse_job(j)
            if pj:
                out.append(pj)
        return out

    def tick(self):
        if self.api:
            return self.tick_api()
        if not self.a.media_root:
            return
        queue = self.load_queue()
        want = {j["id"] for j in queue}
        with self.lock:
            active = {s.cur[0] for s in self.slots if s.cur and s.busy()}
            for jid in list(self.jobs):      # việc đã xong / bị huỷ trên website -> quên dần
                if jid in active:
                    continue
                if jid not in want and self.jobs[jid].get("status") in ("done", "error", "queued"):
                    if now() - (self.jobs[jid].get("at") or 0) > 7 * 86400 or self.jobs[jid].get("status") == "queued":
                        self.jobs.pop(jid, None)
        for s in self.slots:
            if s.cur and s.cur[0] not in want and s.cur[1]:   # quản trị từ chối giữa chừng -> dừng tải
                try:
                    s.cur[1].terminate()
                except OSError:
                    pass
            if not s.busy():
                s.thread, s.cur = None, None
        free = [s for s in self.slots if not s.busy() and time.time() >= s.pause_until]
        if free:
            active = {s.cur[0] for s in self.slots if s.cur}
            todo = []
            for j in queue:
                js = self.jobs.get(j["id"])
                if j["id"] in active or (js and js.get("gen") == j["gen"] and js.get("status") in ("done", "error")):
                    continue
                todo.append(j)
            if todo:
                err = nas_ok([os.path.dirname(os.path.normpath(self.a.media_root))])
                if not err and shutil.disk_usage(os.path.dirname(os.path.normpath(self.a.media_root))).free < self.a.min_free_gb * 1024 ** 3:
                    err = f"Ổ còn dưới {self.a.min_free_gb} GB trống – tạm dừng tải YouTube"
                self.message = err
                if not err:
                    for s, j in zip(free, todo):
                        with self.lock:
                            self.jobs[j["id"]] = {"gen": j["gen"], "status": "downloading", "progress": 0, "tries": 0,
                                                  "at": now(), "yt_id": j["yt_id"], "slot": s.n, "src": s.src}
                        s.cur = (j["id"], None)
                        s.thread = threading.Thread(target=self._run, args=(j, s), daemon=True, name=f"yt{s.n}")
                        s.thread.start()
        self.save()

    def _can_download(self):
        """Như nhánh file: NAS đọc được + ổ còn đủ chỗ. Trả thông báo lỗi hoặc None."""
        root = os.path.dirname(os.path.normpath(self.a.media_root))
        err = nas_ok([root])
        if not err and shutil.disk_usage(root).free < self.a.min_free_gb * 1024 ** 3:
            err = f"Ổ còn dưới {self.a.min_free_gb} GB trống – tạm dừng tải YouTube"
        return err

    def tick_api(self):
        """Nhận việc qua API đầu não (GĐ B). Phần tải (_run) giữ nguyên; chỉ đổi đường nhận việc/báo kết quả:
        đang tải -> heartbeat (409 = bị huỷ/mất việc -> dừng yt-dlp); xong -> complete(path); lỗi -> fail;
        bị chặn bot (trả về hàng đợi) -> release (không tính lần thử, chờ hết giờ nghỉ)."""
        from hgvm_worker import JobGone, WorkerError
        if not self.a.media_root:
            return
        c = self.api
        try:
            if not getattr(self, "_hello", False):
                c.hello()
                self._hello = True
            for jid, api_id in list(self.api_jobs.items()):
                js = self.jobs.get(jid) or {}
                slot = next((s for s in self.slots if s.cur and s.cur[0] == jid), None)
                if (slot and slot.busy()) or js.get("status") == "downloading":
                    if not c.heartbeat(api_id, {"pct": js.get("progress")}):
                        if slot and slot.cur and slot.cur[1]:
                            try:
                                slot.cur[1].terminate()
                            except OSError:
                                pass
                        self.api_jobs.pop(jid, None)
                    continue
                st = js.get("status")
                try:
                    if st == "done":
                        c.complete(api_id, {"path": js.get("path")})
                    elif st == "error":
                        c.fail(api_id, js.get("error") or "Lỗi tải", retry=False)
                    elif st == "queued":   # chặn bot: nghỉ tới khi luồng sớm nhất hết nghỉ
                        c.release(api_id, delay=max(0, min(s.pause_until for s in self.slots) - time.time()))
                except JobGone as e:   # 5g: đầu não đã chốt việc (vd đã nhận lần gửi trước bị timeout) -> bỏ, không gửi lại mãi
                    print(f"[yt] việc {api_id}: đầu não đã chốt ({str(e)[:120]}) -> bỏ khỏi danh sách", file=sys.stderr, flush=True)
                except WorkerError as e:   # lỗi HTTP khác của riêng việc này: giữ lại thử vòng sau, KHÔNG chặn các việc khác
                    print(f"[yt] việc {api_id}: báo kết quả lỗi ({str(e)[:120]}) -> thử lại vòng sau", file=sys.stderr, flush=True)
                    continue
                self.api_jobs.pop(jid, None)
                self.jobs.pop(jid, None)
            for s in self.slots:
                if not s.busy():
                    s.thread, s.cur = None, None
            free = [s for s in self.slots if not s.busy() and time.time() >= s.pause_until]
            if free:
                self.message = self._can_download()
                if not self.message:
                    for s in free:
                        job = c.claim(["yt.fetch"])
                        if not job:
                            break
                        j = self.parse_job(job.get("payload") or {})
                        if not j:
                            try:
                                c.fail(job["id"], "dữ liệu việc không hợp lệ", retry=False)
                            except JobGone:
                                pass
                            continue
                        self.api_jobs[j["id"]] = job["id"]
                        with self.lock:
                            self.jobs[j["id"]] = {"gen": j["gen"], "status": "downloading", "progress": 0, "tries": 0,
                                                  "at": now(), "yt_id": j["yt_id"], "slot": s.n, "src": s.src}
                        s.cur = (j["id"], None)
                        s.thread = threading.Thread(target=self._run, args=(j, s), daemon=True, name=f"yt{s.n}")
                        s.thread.start()
        except (WorkerError, OSError) as e:   # đầu não không trả lời: giữ việc đang tải, thử lại vòng sau
            self.message = f"Không liên lạc được đầu não: {str(e)[:200]}"
        self.save()

    def stop_all(self):
        for s in self.slots:
            if s.cur and s.cur[1]:
                try:
                    s.cur[1].terminate()
                except OSError:
                    pass

    # --- luồng tải ---
    def _ytdlp(self, slot, args, log=None, timeout=YT_TIMEOUT, src=None):
        cmd = [self.a.python, "-m", "yt_dlp", "--no-playlist", "--no-progress" if log is None else "--newline",
               "--socket-timeout", "30", "--retries", "10" if self.multi else "5", "--fragment-retries", "10"]
        src = src or slot.src
        if src:
            cmd += ["--source-address", src]
        if self.a.node and os.path.exists(self.a.node):
            cmd += ["--js-runtimes", "node:" + self.a.node]
        # yt-dlp ghi cookie mới vào bản sao (mỗi luồng một bản) -> chạy xong ghi lại file chính (YouTube xoay vòng cookie)
        used = self.p(f"cookies-{slot.n}.txt" if self.multi else "cookies.txt")
        gen = _ytcookies().checkout(self.a.yt_cookies, used) if self.a.yt_cookies else None
        if gen is not None:
            cmd += ["--cookies", used]
        cmd += args
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if log is None else log,
                                stderr=subprocess.PIPE if log is None else subprocess.STDOUT, start_new_session=True)
        slot.cur = (slot.cur[0], proc)
        try:
            out, errb = proc.communicate(timeout=timeout) if log is None else (None, None)
            if log is not None:
                proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError("Tải quá lâu – đã dừng")
        finally:
            if gen is not None:
                try:
                    yc = _ytcookies()
                    yc.merge_back(self.a.yt_cookies, used, gen)
                    text = (errb or b"").decode(errors="replace")
                    if log is not None:
                        try:
                            with open(log.name, "rb") as f:
                                f.seek(max(0, os.path.getsize(log.name) - 20000))
                                text = f.read().decode(errors="replace")
                        except (OSError, AttributeError):
                            text = ""
                    yc.report_run(self.a.yt_cookies, gen, text, proc.returncode == 0, "runner")
                except Exception as e:  # noqa – cookie không được làm hỏng việc tải
                    print("yt cookie:", e, flush=True)
                finally:
                    try:
                        os.remove(used)
                    except OSError:
                        pass
        return proc.returncode, out, errb

    def _bot(self, src):
        """Đường src bị YouTube chặn bot -> các luồng dùng đường này nghỉ YT_BOT_PAUSE giây."""
        for s in self.slots:
            if s.src == src and time.time() >= s.pause_until:
                s.pause_until = time.time() + YT_BOT_PAUSE
                self.wlog(s, f"Đường {src or 'mặc định'} bị YouTube chặn bot hoặc không dùng được – tạm nghỉ {YT_BOT_PAUSE // 60} phút")

    def _archive_forget(self, vid):
        """Video có trong --download-archive nhưng không có file (bị xoá rồi yêu cầu lại) -> bỏ khỏi archive để tải lại."""
        p = self.p("archive.txt")
        with self.lock:
            try:
                with open(p, encoding="utf-8") as f:
                    lines = f.readlines()
                with open(p, "w", encoding="utf-8") as f:
                    f.writelines(x for x in lines if x.strip() not in (f"youtube {vid}", f"facebook {vid}"))
            except OSError:
                pass

    def _run(self, j, slot):
        js = self.jobs[j["id"]]
        staging = os.path.join(self.a.media_root, ".hgvm-yt", j["id"])
        t0 = time.time()
        self.wlog(slot, f"bắt đầu #{j['id']} {j['yt_id']} ({j['kind']})" + (f" · nguồn thay thế {j['alt']}" if j.get("alt") else ""))
        ok = False
        try:
            errs = []
            for vid in [j["yt_id"]] + ([j["alt"]] if j.get("alt") else []):   # nguồn chính lỗi (bị xoá/chặn) -> thử nguồn kia
                try:
                    self._fetch(j, slot, js, vid, staging)
                    ok = True
                    break
                except RuntimeError as e:
                    if str(e) == "Đã huỷ" or isinstance(e, YtBotWall):
                        raise
                    errs.append((("Facebook" if vid_site(vid) == "fb" else "YouTube") + ": " if j.get("alt") else "") + str(e))
                    if vid == j["yt_id"] and j.get("alt"):
                        self.wlog(slot, f"#{j['id']} nguồn {vid} lỗi – thử nguồn thay thế {j['alt']}")
                        shutil.rmtree(staging, ignore_errors=True)
            if not ok:
                raise RuntimeError(" | ".join(errs)[:500])
        except YtBotWall as e:   # mọi đường bị chặn bot: trả việc về hàng đợi, đường nào hết nghỉ sẽ tải lại
            self._set(js, status="queued", error=None, at=now())
            self.message = "YouTube đang yêu cầu xác nhận không phải bot – tạm nghỉ, tự tải lại sau"
            self.wlog(slot, f"#{j['id']} trả về hàng đợi: {str(e)[:200]}")
        except Exception as e:  # noqa – mọi lỗi -> báo website, không làm chết runner/luồng khác
            self._set(js, status="error", error=str(e)[:500], at=now())
            self.wlog(slot, f"#{j['id']} LỖI: {str(e)[:300]}")
        finally:
            if ok:
                self.wlog(slot, f"xong #{j['id']} sau {time.time() - t0:.0f}s")
            shutil.rmtree(staging, ignore_errors=True)
            if not self.multi:   # nhiều luồng: KHÔNG xoá thư mục chung – luồng khác có thể đang tạo thư mục tạm trong đó (lỗi Errno 2 #4279)
                try:
                    os.rmdir(os.path.dirname(staging))
                except OSError:
                    pass

    def _dest(self, j, vid, title, year):
        """Thư mục đích + việc đã có sẵn chưa. Phim bộ: tập nằm trong thư mục bộ (Media/Phim-Bo/…)."""
        sr = j.get("series")
        if sr:
            d = os.path.join(os.path.dirname(os.path.normpath(self.a.media_root)), sr["dir"])
            tag = ep_tag(sr["season"], sr["episode"])
            have = os.path.isdir(d) and any(f" - {tag} - " in f and f.lower().endswith((".mp4", ".mkv", ".webm")) for f in os.listdir(d))
            return d, have
        d = os.path.join(self.a.media_root, YT_KINDS[j["kind"]], f"{yt_clean(title)} ({year}) {{tmdb-{vid_site(vid)}-{vid}}}")
        return d, os.path.isdir(d) and any(f.lower().endswith((".mp4", ".mkv", ".webm")) for f in os.listdir(d))

    def _fetch(self, j, slot, js, vid, staging):
        url = vid_url(vid)
        fb = vid_site(vid) == "fb"
        code, out, errb = self._ytdlp(slot, ["-J", url], timeout=180)
        if code != 0 and not fb and RE_YT_BOT.search((errb or b"").decode(errors="replace")):
            self._bot(slot.src)   # đường này bị chặn bot -> thử các đường khác chưa bị chặn
            for o in self.slots:
                if o.src == slot.src or time.time() < o.pause_until:
                    continue
                code, out, errb = self._ytdlp(slot, ["-J", url], timeout=180, src=o.src)
                if code == 0 or not RE_YT_BOT.search((errb or b"").decode(errors="replace")):
                    break
                self._bot(o.src)
        if code != 0:
            e = (errb or b"").decode(errors="replace").strip()[-300:]
            if not fb and RE_YT_BOT.search(e):
                raise YtBotWall("YouTube yêu cầu xác nhận không phải bot ở mọi đường")
            raise RuntimeError("Không lấy được thông tin video: " + e)
        info = json.loads(out)
        if str(info.get("id")) != vid:
            raise RuntimeError("Mã video không khớp")
        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
            raise RuntimeError("Video đang phát trực tiếp – thử lại khi kết thúc")
        dur = info.get("duration") or 0
        if dur > (YT_MAX_DURATION_VIDEO if j["kind"] == "video" else YT_MAX_DURATION):
            raise RuntimeError("Video dài quá 24 giờ" if j["kind"] == "video" else "Video dài quá 4 giờ")
        if fb:
            title = fb_title(info.get("title"), info.get("description"), info.get("uploader") or info.get("channel"))
        else:
            title = (info.get("title") or info.get("description") or vid).strip().split("\n")[0][:200] or vid
        up = info.get("upload_date") or ""
        year = int(up[:4]) if up[:4].isdigit() else time.localtime().tm_year
        dest_dir, have = self._dest(j, vid, title, year)
        if have:
            self._set(js, status="done", path=dest_dir, progress=100, at=now())
            self.wlog(slot, f"#{j['id']} đã có sẵn – bỏ qua")
            return
        if not self.multi:
            shutil.rmtree(staging, ignore_errors=True)
        vids, code, forgot = [], 1, 0
        for attempt in range(1, YT_TRIES + 2):
            if attempt > YT_TRIES + forgot:
                break
            self._set(js, tries=attempt - forgot)
            # lần thử lại dùng đường kế tiếp (nếu một đường trục trặc)
            src = self.slots[(slot.n - 1 + attempt - 1) % len(self.slots)].src if self.multi else None
            if not self.multi:
                shutil.rmtree(staging, ignore_errors=True)
            for _ in range(5):   # luồng khác có thể vừa dọn thư mục chung .hgvm-yt (bản cũ) -> tạo lại
                try:
                    os.makedirs(staging, exist_ok=True)
                    break
                except FileNotFoundError:
                    time.sleep(0.5)
            else:
                os.makedirs(staging, exist_ok=True)
            logp = self.p(f"{j['id']}.log")
            done = threading.Event()
            extra = []
            if self.multi:   # tải mảnh song song, tải tiếp phần dở, không ghi đè, không tải lại video đã có
                extra = ["-N", "4", "--continue", "--no-overwrites", "--download-archive", self.p("archive.txt")]
            with open(logp, "ab" if self.multi else "wb") as log:
                log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} luồng {slot.n} nguồn {src or 'mặc định'} lần {attempt} {url}\n".encode())
                log.flush()
                threading.Thread(target=self._progress, args=(logp, js, done), daemon=True).start()
                try:
                    code, _, _ = self._ytdlp(slot, ["-f", FB_FORMAT if fb else YT_FORMAT, "--merge-output-format", "mp4", "--write-thumbnail",
                                                    "--convert-thumbnails", "jpg", "--write-subs", "--sub-langs", "vi,vi-.*",
                                                    "--convert-subs", "vtt", *extra,
                                                    "-o", os.path.join(staging, "video.%(ext)s"), url], log=log, src=src,
                                                   timeout=max(YT_TIMEOUT, int(dur)))   # video 13 giờ cần lâu hơn 3 giờ
                finally:
                    done.set()
            vids = [f for f in os.listdir(staging) if f.startswith("video.") and f.lower().endswith((".mp4", ".mkv", ".webm"))]
            if code == 0 and vids:
                break
            if code == 0 and not vids and self.multi and "already been recorded in the archive" in tail(logp, 30):
                self._archive_forget(vid)
                self.wlog(slot, f"#{j['id']} có trong archive nhưng không có file – tải lại")
                forgot = 1   # lần này không tính là lỗi
                continue
            self.wlog(slot, f"#{j['id']} lần {attempt} lỗi (mã {code}): {tail(logp, 2).strip()[-200:]}")
            if j["id"] not in {x["id"] for x in self.load_queue()}:
                raise RuntimeError("Đã huỷ")
        if not (code == 0 and vids):
            if not fb and RE_YT_BOT.search(tail(logp, 6)):
                self._bot(slot.src)
                raise YtBotWall("YouTube yêu cầu xác nhận không phải bot khi tải")
            raise RuntimeError("yt-dlp lỗi: " + tail(logp, 6).strip()[-300:])
        if j.get("series"):
            self._place_episode(staging, vids[0], dest_dir, info, j, vid, title, year)
        else:
            self._place(staging, vids[0], dest_dir, info, j, title, year, vid)
        self._set(js, status="done", path=dest_dir, progress=100, error=None, at=now())

    def _res(self, path):
        h = 0
        try:
            h = int(subprocess.run([self.a.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height",
                                    "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60).stdout.strip() or 0)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return "2160p" if h >= 1600 else "1080p" if h >= 1000 else "720p" if h >= 700 else "480p" if h >= 440 else "360p"

    def _place_episode(self, staging, vid_file, dest_dir, info, j, vid, title, year):
        """Tập phim bộ: ghi thẳng vào thư mục bộ, tên '[Tên tập] - S01E05 - {1080p} {WEB-DL}.mp4' (không ghi đè)."""
        sr = j["series"]
        base = f"[{yt_clean(sr['name'] or title, 80)}] - {ep_tag(sr['season'], sr['episode'])} - {{{self._res(os.path.join(staging, vid_file))}}} {{WEB-DL}}"
        os.makedirs(dest_dir, exist_ok=True)
        series_info(dest_dir, sr.get("title") or os.path.basename(dest_dir), sr.get("year") or year)
        for f in os.listdir(staging):
            src = os.path.join(staging, f)
            if f == vid_file:
                continue
            if f.endswith(".vtt") and not os.path.exists(os.path.join(dest_dir, base + ".vtt")):
                shutil.move(src, os.path.join(dest_dir, base + ".vtt"))
            elif f.lower().endswith(".jpg"):
                for name in ("poster.jpg", "backdrop.jpg"):
                    if not os.path.exists(os.path.join(dest_dir, name)):
                        shutil.copy2(src, os.path.join(dest_dir, name))
        dst = os.path.join(dest_dir, base + os.path.splitext(vid_file)[1].lower())
        if os.path.exists(dst):
            raise RuntimeError("Tập này đã có file cùng tên")
        shutil.move(os.path.join(staging, vid_file), dst)

    def _progress(self, logp, js, done):
        while not done.wait(3):
            try:
                with open(logp, "rb") as f:
                    f.seek(max(0, os.path.getsize(logp) - 4000))
                    m = RE_PCT.findall(f.read())
                if m:
                    js["progress"] = float(m[-1])
            except (OSError, ValueError):
                pass

    def _place(self, staging, vid, dest_dir, info, j, title, year, src_id=None):
        src_id = src_id or j["yt_id"]
        fb = vid_site(src_id) == "fb"
        res = self._res(os.path.join(staging, vid))
        base = f"[{yt_clean(title, 80)}] {{{res}}} {{WEB-DL}}"
        os.makedirs(dest_dir, exist_ok=True)
        ext = os.path.splitext(vid)[1].lower()
        for f in os.listdir(staging):
            src = os.path.join(staging, f)
            if f == vid:
                continue
            if f.endswith(".vtt") and not os.path.exists(os.path.join(dest_dir, base + ".vtt")):
                shutil.move(src, os.path.join(dest_dir, base + ".vtt"))
            elif f.lower().endswith(".jpg"):
                for name in ("poster.jpg", "backdrop.jpg"):
                    if not os.path.exists(os.path.join(dest_dir, name)):
                        shutil.copy2(src, os.path.join(dest_dir, name))
        chapters = [{"start_time": int(c.get("start_time") or 0), "title": (c.get("title") or "").strip()[:200]}
                    for c in (info.get("chapters") or [])][:300]
        meta = {"tmdb_id": f"{vid_site(src_id)}-{src_id}", "title_vi": title[:300], "title_en": title[:300], "year": year,
                "overview": (info.get("description") or "").strip()[:4000],
                "genres": ["Âm Nhạc"] if j["kind"] in ("music", "karaoke") else ["Facebook" if fb else "YouTube"],
                "runtime": round((info.get("duration") or 0) / 60) or None,
                "channel": info.get("channel") or info.get("uploader"), "source": "facebook" if fb else "youtube",
                "source_url": vid_url(src_id), "chapters": chapters, "media_type": "movie"}
        write_json(os.path.join(dest_dir, "info.json"), meta)
        shutil.move(os.path.join(staging, vid), os.path.join(dest_dir, base + ext))  # video cuối cùng: bộ quét chỉ thấy khi đủ


class YtTrash:
    """Xoá video YouTube tải nhầm (website ghi yt/delete.json): CHUYỂN thư mục <ổ>/Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt-ID}>
    vào <ổ>/.hgvm-trash/yt-<id>-<tên> (cùng ổ, chỉ đổi tên), khôi phục khi được yêu cầu, xoá hẳn sau trash_days ngày.
    Chỉ xoá hẳn những gì chính dịch vụ đã chuyển vào (ghi trong yt/delete-state.json)."""
    RE_DIR = re.compile(r"^Media/(Video|Am-Nhac|Karaoke)/([^/]+\{tmdb-(?:yt|fb)-([A-Za-z0-9_-]{11}|[0-9]{12,25})\})$")

    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "yt")
        os.makedirs(self.dir, exist_ok=True)
        self.items = (read_json(self.p("delete-state.json")) or {}).get("items") or {}
        self.message = None
        self.last = 0

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        write_json(self.p("delete-state.json"), {"heartbeat": now(), "items": self.items, "message": self.message})

    def _validate(self, op):
        root = self.a.roots.get(op.get("root_key"))
        m = self.RE_DIR.match(op.get("rel_dir") or "")
        if not root or not self.a.media_root or not m or m.group(3) != op.get("yt_id") or m.group(2).startswith(".") \
                or os.path.realpath(os.path.join(root, "Media")) != os.path.realpath(self.a.media_root):
            raise ValueError(f"Đường dẫn không được phép: {op.get('root_key')}/{op.get('rel_dir')}")
        return root, op["rel_dir"], m.group(2)

    def tick(self):
        if time.time() - self.last < 10:
            return
        self.last = time.time()
        q = read_json(self.p("delete.json")) or {}
        trash_days = max(1, min(60, int(q.get("trash_days") or 7)))
        self.message = None
        for op in q.get("ops") or []:
            try:
                sid = str(int(op["id"]))
            except (KeyError, TypeError, ValueError):
                continue
            st = self.items.get(sid) or {}
            try:
                if op.get("op") == "trash" and st.get("status") in (None, "restored", "error") and not st.get("trash"):
                    self._trash(sid, op)
                elif op.get("op") == "restore" and st.get("status") in ("trashed", "error") and st.get("trash"):
                    self._restore(sid, st)
            except ValueError as e:
                self.items[sid] = dict(st, status="error", error=str(e), at=now())
            except OSError as e:
                self.items[sid] = dict(st, status="error", error=f"Lỗi NAS: {e}", at=now())
        for sid, st in list(self.items.items()):
            if st.get("status") == "trashed" and now() - (st.get("at") or now()) > trash_days * 86400:
                try:
                    self._purge(sid, st)
                except (OSError, ValueError) as e:
                    self.message = f"Xoá hẳn #{sid} lỗi: {e}"
        self.save()

    def _trash(self, sid, op):
        root, rel, name = self._validate(op)
        busy = {s.cur[0] for s in self.r.yt.slots if s.busy() and s.cur}
        if busy and op["yt_id"] in {j["yt_id"] for j in self.r.yt.load_queue() if j["id"] in busy}:
            self.message = "Video đang được tải – đợi tải xong mới xoá"
            return
        err = nas_ok([self.a.media_root])
        if err:
            self.message = err
            return
        src = os.path.join(root, rel)
        if not os.path.isdir(src) or os.path.islink(src):
            raise ValueError(f"Không thấy thư mục video: {rel}")
        tdir = os.path.join(root, TRASH)
        os.makedirs(tdir, exist_ok=True)
        dst = os.path.join(tdir, f"yt-{sid}-{name}")
        if os.path.exists(dst):
            raise ValueError("Thùng rác đã có thư mục cùng tên")
        os.rename(src, dst)
        self.items[sid] = {"status": "trashed", "at": now(), "root_key": op["root_key"], "src": rel,
                           "trash": f"{TRASH}/yt-{sid}-{name}", "title": str(op.get("title") or "")[:200]}
        print(f"xoá video YouTube: {rel} -> {TRASH}/", file=sys.stderr, flush=True)

    def _trash_path(self, st):
        root = self.a.roots.get(st.get("root_key"))
        t = st.get("trash") or ""
        if not root or not t.startswith(TRASH + "/yt-") or not safe_rel(t) or t.count("/") != 1:
            raise ValueError("Bản ghi thùng rác không hợp lệ")
        return root, os.path.join(root, t)

    def _restore(self, sid, st):
        root, path = self._trash_path(st)
        if not self.RE_DIR.match(st.get("src") or ""):
            raise ValueError("Bản ghi thùng rác không hợp lệ")
        dst = os.path.join(root, st["src"])
        if os.path.exists(dst):
            raise ValueError("Thư viện đã có lại thư mục này")
        if not os.path.isdir(path):
            raise ValueError("Không còn trong thùng rác")
        os.rename(path, dst)
        self.items[sid] = dict(st, status="restored", trash=None, error=None, at=now())
        print(f"khôi phục video YouTube: {st['src']}", file=sys.stderr, flush=True)

    def _purge(self, sid, st):
        root, path = self._trash_path(st)
        if nas_ok([root]):
            return  # NAS lỗi/trống -> để lần sau
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        self.items[sid] = dict(st, status="purged", at=now())
        print(f"xoá hẳn khỏi thùng rác: {st.get('trash')}", file=sys.stderr, flush=True)


class YtSeries:
    """Gom video YouTube/Facebook đã tải thành phim bộ (website ghi yt/series.json, người dùng yêu cầu 01/12/2026).
    Mỗi việc: thư mục <ổ>/Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt|fb-ID}> -> tập S..E.. trong <ổ>/Media/Phim-Bo/<… {tmdb-ser-…}>/:
    ĐỔI TÊN file video (+ phụ đề cùng tên) vào thư mục bộ, phần còn lại (info.json, ảnh) chuyển vào <bộ>/.goc/<tên cũ>/ (ẩn).
    Cùng ổ, không chép, không xoá, không ghi đè (tập đã có file -> báo lỗi)."""

    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "yt")
        os.makedirs(self.dir, exist_ok=True)
        self.items = (read_json(self.p("series-state.json")) or {}).get("items") or {}
        self.message = None
        self.last = 0

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        write_json(self.p("series-state.json"), {"heartbeat": now(), "items": self.items, "message": self.message})

    def tick(self):
        if time.time() - self.last < 10:
            return
        self.last = time.time()
        q = read_json(self.p("series.json")) or {}
        self.message = None
        for op in q.get("ops") or []:
            try:
                sid = str(int(op["id"]))
            except (KeyError, TypeError, ValueError):
                continue
            it = self.items.get(sid) or {}
            if it.get("status") in ("moved", "error") and (it.get("at") or 0) >= (op.get("created") or 0):
                continue   # đã làm (mã việc dùng lại sau khi xoá bộ -> "created" mới hơn -> làm lại)
            try:
                self._merge(sid, op)
            except ValueError as e:
                self.items[sid] = {"status": "error", "error": str(e), "at": now()}
            except OSError as e:
                self.items[sid] = {"status": "error", "error": f"Lỗi NAS: {e}", "at": now()}
        for op in q.get("renum") or []:   # sắp lại thứ tự tập / đổi tên bộ
            rid = str(op.get("id") or "")
            it = self.items.get(rid) or {}
            if not re.match(r"^r\d+$", rid) or (it.get("status") in ("done", "error") and (it.get("at") or 0) >= (op.get("created") or 0)):
                continue
            try:
                self._renum(rid, op)
            except ValueError as e:
                self.items[rid] = {"status": "error", "error": str(e), "at": now()}
            except OSError as e:
                self.items[rid] = {"status": "error", "error": f"Lỗi NAS: {e}", "at": now()}
        cutoff = now() - 30 * 86400
        self.items = {k: v for k, v in self.items.items() if (v.get("at") or 0) > cutoff}
        self.save()

    def _renum(self, rid, op):
        """Đổi số tập trong CÙNG thư mục bộ: "[x] - S01E02 - …" -> "[x] - S01E01 - …" (video + phụ đề).
        Hai bước qua tên tạm ẩn (.renum-<id>-…) để đổi chéo được; không ghi đè file nào; ngắt giữa chừng thì lần sau làm tiếp.
        Kèm title: sửa tên hiển thị trong info.json của bộ (file runner tự tạo)."""
        root = self.a.roots.get(op.get("root_key"))
        if not root or not self.a.media_root or not RE_SERIES_DIR.match(op.get("dir") or "") \
                or os.path.realpath(os.path.join(root, "Media")) != os.path.realpath(self.a.media_root):
            raise ValueError(f"Đường dẫn không được phép: {op.get('dir')}")
        err = nas_ok([self.a.media_root])
        if err:
            self.message = err
            return
        d = os.path.join(root, op["dir"])
        if not os.path.isdir(d) or os.path.islink(d):
            raise ValueError(f"Không thấy thư mục bộ: {op['dir']}")
        mp = {}
        for a, b in op.get("map") or []:
            mp[ep_tag(int(a[0]), int(a[1]))] = ep_tag(int(b[0]), int(b[1]))
        pre = f".renum-{rid}-"
        plan = {}   # tên hiện tại trên đĩa -> tên cuối
        for f in sorted(os.listdir(d)):
            orig = f[len(pre):] if f.startswith(pre) else f
            if orig.startswith(".") or not os.path.isfile(os.path.join(d, f)):
                continue
            m = re.search(r" - (S\d{2}E\d{2,4}) - ", orig)
            if m and m.group(1) in mp:
                plan[f] = orig[:m.start(1)] + mp[m.group(1)] + orig[m.end(1):]
        finals = set(plan.values())
        leaving = {f for f in plan if not f.startswith(pre)}
        for t in finals:
            if os.path.exists(os.path.join(d, t)) and t not in leaving:
                raise ValueError(f"Bộ đã có file cùng tên: {t}")
        if len(finals) != len(plan):
            raise ValueError("Trùng tên sau khi sắp lại")
        files = {}
        tmp = {}
        for f, t in plan.items():
            if not f.startswith(pre):
                os.rename(os.path.join(d, f), os.path.join(d, pre + f))
                tmp[pre + f] = t
                files[f"{op['dir']}/{f}"] = f"{op['dir']}/{t}"
            else:
                tmp[f] = t
                files[f"{op['dir']}/{f[len(pre):]}"] = f"{op['dir']}/{t}"
        for f, t in sorted(tmp.items(), key=lambda x: not x[1].lower().endswith((".vtt", ".srt", ".ass"))):   # phụ đề trước, video sau
            if os.path.exists(os.path.join(d, t)):
                raise ValueError(f"Bộ đã có file cùng tên: {t}")
            os.rename(os.path.join(d, f), os.path.join(d, t))
        title = op.get("title")
        if isinstance(title, str) and title.strip():
            p = os.path.join(d, "info.json")
            info = read_json(p) or {}
            if info and info.get("source") == "online":   # chỉ info.json runner tạo cho bộ
                info["title_vi"] = info["title_en"] = title.strip()[:200]
                write_json(p, info)
        self.items[rid] = {"status": "done", "at": now(), "files": files}
        print(f"sắp lại tập: {op['dir']} {mp} {title or ''}", file=sys.stderr, flush=True)

    def _merge(self, sid, op):
        root = self.a.roots.get(op.get("root_key"))
        m = YtTrash.RE_DIR.match(op.get("from") or "")
        sr = series_ok(op.get("series"))
        if not root or not self.a.media_root or not m or not sr or m.group(3) != op.get("vid") or m.group(2).startswith(".") \
                or os.path.realpath(os.path.join(root, "Media")) != os.path.realpath(self.a.media_root):
            raise ValueError(f"Đường dẫn không được phép: {op.get('from')} -> {(op.get('series') or {}).get('dir')}")
        busy = {s.cur[0] for s in self.r.yt.slots if s.busy() and s.cur}
        if busy and op["vid"] in {j["yt_id"] for j in self.r.yt.load_queue() if j["id"] in busy}:
            self.message = "Video đang được tải – đợi tải xong mới gom"
            return
        err = nas_ok([self.a.media_root])
        if err:
            self.message = err
            return
        src, dst = os.path.join(root, op["from"]), os.path.join(root, sr["dir"])
        if not os.path.isdir(src) or os.path.islink(src):
            raise ValueError(f"Không thấy thư mục video: {op['from']}")
        vids = sorted((f for f in os.listdir(src) if f.lower().endswith((".mp4", ".mkv", ".webm")) and not f.startswith(".")),
                      key=lambda f: -os.path.getsize(os.path.join(src, f)))
        if not vids:
            raise ValueError("Thư mục không có video")
        tag = ep_tag(sr["season"], sr["episode"])
        if os.path.isdir(dst) and any(f" - {tag} - " in f for f in os.listdir(dst)):
            raise ValueError(f"Bộ đã có tập {tag}")
        keep = os.path.join(dst, ".goc", m.group(2))
        if os.path.exists(keep):
            raise ValueError("Thư mục .goc đã có bản cùng tên")
        old_stem = os.path.splitext(vids[0])[0]
        tokens = " ".join(re.findall(r"\{[^}]*\}", old_stem)) or "{WEB-DL}"
        new_stem = f"[{yt_clean(sr['name'] or old_stem.strip('[] '), 80)}] - {tag} - {tokens}"
        os.makedirs(dst, exist_ok=True)
        series_info(dst, sr.get("title") or os.path.basename(dst), sr.get("year"))
        for name in ("poster.jpg", "backdrop.jpg"):   # ảnh bộ: lấy của tập đầu tiên được gom (CHÉP, bản gốc giữ trong .goc)
            if os.path.exists(os.path.join(src, name)) and not os.path.exists(os.path.join(dst, name)):
                shutil.copy2(os.path.join(src, name), os.path.join(dst, name))
        moved = {}
        for f in sorted(os.listdir(src)):
            if f.startswith(".") or not f.startswith(old_stem) or not os.path.isfile(os.path.join(src, f)):
                continue
            nf = new_stem + f[len(old_stem):]
            if os.path.exists(os.path.join(dst, nf)):
                raise ValueError(f"Bộ đã có file cùng tên: {nf}")
            moved[f] = nf
        for f in [x for x in moved if x != vids[0]] + [vids[0]]:   # video sau cùng: bộ quét chỉ thấy khi đủ phụ đề
            os.rename(os.path.join(src, f), os.path.join(dst, moved[f]))
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        os.rename(src, keep)   # phần còn lại (info.json, ảnh…) giữ nguyên, ẩn khỏi bộ quét
        self.items[sid] = {"status": "moved", "at": now(), "from": op["from"], "to": sr["dir"],
                           "files": {f"{op['from']}/{k}": f"{sr['dir']}/{v}" for k, v in moved.items()}}
        print(f"gom vào phim bộ: {op['from']} -> {sr['dir']} {tag}", file=sys.stderr, flush=True)


class YtMove:
    """Chuyển video YouTube sang mục khác (website ghi yt/move.json, người dùng yêu cầu 01/12/2026): ĐỔI TÊN thư mục
    <ổ>/Media/<Video|Am-Nhac|Karaoke>/<… {tmdb-yt-ID}> -> <ổ>/Media/<mục khác>/<cùng tên> (cùng ổ: không chép, không xoá).
    Đích đã có -> báo lỗi, không ghi đè. Video đang tải -> đợi."""
    RE_DIR = YtTrash.RE_DIR

    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "yt")
        os.makedirs(self.dir, exist_ok=True)
        self.items = (read_json(self.p("move-state.json")) or {}).get("items") or {}
        self.message = None
        self.last = 0

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        write_json(self.p("move-state.json"), {"heartbeat": now(), "items": self.items, "message": self.message})

    def _validate(self, op):
        root = self.a.roots.get(op.get("root_key"))
        m1, m2 = self.RE_DIR.match(op.get("from") or ""), self.RE_DIR.match(op.get("to") or "")
        if not root or not self.a.media_root or not m1 or not m2 or m1.group(2) != m2.group(2) or m1.group(1) == m2.group(1) \
                or m1.group(3) != op.get("yt_id") or m1.group(2).startswith(".") \
                or os.path.realpath(os.path.join(root, "Media")) != os.path.realpath(self.a.media_root):
            raise ValueError(f"Đường dẫn không được phép: {op.get('from')} -> {op.get('to')}")
        return os.path.join(root, op["from"]), os.path.join(root, op["to"])

    def tick(self):
        if time.time() - self.last < 10:
            return
        self.last = time.time()
        q = read_json(self.p("move.json")) or {}
        self.message = None
        for op in q.get("ops") or []:
            try:
                sid = str(int(op["id"]))
            except (KeyError, TypeError, ValueError):
                continue
            if (self.items.get(sid) or {}).get("status") in ("moved", "error"):
                continue
            try:
                self._move(sid, op)
            except ValueError as e:
                self.items[sid] = {"status": "error", "error": str(e), "at": now()}
            except OSError as e:
                self.items[sid] = {"status": "error", "error": f"Lỗi NAS: {e}", "at": now()}
        cutoff = now() - 30 * 86400
        self.items = {k: v for k, v in self.items.items() if (v.get("at") or 0) > cutoff}
        self.save()

    def _move(self, sid, op):
        src, dst = self._validate(op)
        busy = {s.cur[0] for s in self.r.yt.slots if s.busy() and s.cur}
        if busy and op["yt_id"] in {j["yt_id"] for j in self.r.yt.load_queue() if j["id"] in busy}:
            self.message = "Video đang được tải – đợi tải xong mới chuyển"
            return
        err = nas_ok([self.a.media_root])
        if err:
            self.message = err
            return
        if not os.path.isdir(src) or os.path.islink(src):
            raise ValueError(f"Không thấy thư mục video: {op['from']}")
        if os.path.exists(dst):
            raise ValueError(f"Mục đích đã có thư mục cùng tên: {op['to']}")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
        self.items[sid] = {"status": "moved", "at": now(), "from": op["from"], "to": op["to"]}
        print(f"chuyển mục video YouTube: {op['from']} -> {op['to']}", file=sys.stderr, flush=True)


class SubWriter:
    """Phụ đề Việt đã xử lý xong (website ghi subs/ops.json + subs/out/<file>.<loại>.srt) -> chép ra NAS cạnh video
    (người dùng yêu cầu 30/11/2026). CHỈ ghi file mới "<tên video>.vi.srt" / "<tên video>.vi.mt.srt" đúng thư mục video
    trong Movies/ hoặc TV_Shows/; KHÔNG ghi đè file có sẵn. Bỏ bản cũ: chuyển ĐÚNG file dịch vụ đã ghi (subs/state.json)
    vào <ổ>/.hgvm-trash/subs/, xoá hẳn sau trash_days ngày."""
    SUFFIX = {"comm": ".vi.srt", "gen": ".vi.mt.srt"}
    TOPS = ("Movies", "TV_Shows")
    VIDEO_EXT = (".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".webm", ".wmv", ".m2ts")

    def __init__(self, runner, a):
        self.r, self.a = runner, a
        self.dir = os.path.join(a.data, "subs")
        os.makedirs(self.dir, exist_ok=True)
        self.items = (read_json(self.p("state.json")) or {}).get("items") or {}
        self.last = 0

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        write_json(self.p("state.json"), {"heartbeat": now(), "items": self.items})

    def _validate(self, op):
        root = self.a.roots.get(op.get("root_key"))
        video, target, oid = op.get("video") or "", op.get("target") or "", str(op.get("id") or "")
        m = re.fullmatch(r"([A-Za-z0-9_-]{4,40})\.(comm|gen)", oid)
        if not root or not m or not safe_rel(video) or not safe_rel(target):
            raise ValueError("Việc không hợp lệ")
        parts = video.split("/")
        if parts[0] not in self.TOPS or any(x.startswith(".") for x in parts) or not video.lower().endswith(self.VIDEO_EXT):
            raise ValueError(f"Đường dẫn không được phép: {video}")
        if target != os.path.splitext(video)[0] + self.SUFFIX[m.group(2)]:
            raise ValueError("Tên phụ đề không khớp tên video")
        return root, video, target

    def tick(self):
        if time.time() - self.last < 15:
            return
        self.last = time.time()
        q = read_json(self.p("ops.json")) or {}
        trash_days = max(1, min(60, int(q.get("trash_days") or 7)))
        changed = False
        for op in q.get("ops") or []:
            oid = str(op.get("id") or "")
            st = self.items.get(oid) or {}
            try:
                if op.get("op") == "write" and not (st.get("status") in ("written", "skipped") and st.get("target") == op.get("target")):
                    self._write(oid, op)
                    changed = True
                elif op.get("op") == "trash" and st.get("status") == "written":
                    self._trash(oid, st)
                    changed = True
            except ValueError as e:
                self.items[oid] = {"status": "error", "error": str(e)[:200], "target": op.get("target"), "at": now()}
                changed = True
            except OSError as e:
                self.items[oid] = {"status": "error", "error": f"Lỗi NAS: {e}"[:200], "target": op.get("target"), "at": now()}
                changed = True
        for oid, st in list(self.items.items()):
            if st.get("status") == "trashed" and now() - (st.get("at") or now()) > trash_days * 86400:
                root = self.a.roots.get(st.get("root_key"))
                t = st.get("trash") or ""
                if root and t.startswith(TRASH + "/subs/") and safe_rel(t) and t.count("/") == 2 and not nas_ok([root]):
                    path = os.path.join(root, t)
                    if os.path.isfile(path) and not os.path.islink(path):
                        os.remove(path)
                    self.items[oid] = dict(st, status="purged", at=now())
                    changed = True
        if changed or not os.path.exists(self.p("state.json")):
            self.save()

    def _write(self, oid, op):
        root, video, target = self._validate(op)
        err = nas_ok([root])
        if err:
            return   # NAS lỗi/trống -> để lần sau
        src = os.path.realpath(os.path.join(self.a.data, op.get("src") or ""))
        if not src.startswith(os.path.realpath(os.path.join(self.dir, "out")) + os.sep) or not os.path.isfile(src):
            raise ValueError("Không thấy file phụ đề nguồn")
        if os.path.getsize(src) > 5 * 1024 * 1024:
            raise ValueError("File phụ đề quá lớn")
        vpath = os.path.join(root, video)
        if not os.path.isfile(vpath) or os.path.islink(vpath):
            raise ValueError("Không thấy file video")
        dst = os.path.join(root, target)
        if os.path.lexists(dst):
            self.items[oid] = {"status": "skipped", "error": "Đã có file phụ đề cùng tên – không ghi đè", "target": target, "at": now()}
            return
        data = open(src, "rb").read()
        tmp = os.path.join(os.path.dirname(dst), f".hgvm-{oid}.part")
        with open(tmp, "wb") as fo:
            fo.write(data)
            fo.flush()
            os.fsync(fo.fileno())
        if os.path.lexists(dst):
            os.remove(tmp)
            self.items[oid] = {"status": "skipped", "error": "Đã có file phụ đề cùng tên – không ghi đè", "target": target, "at": now()}
            return
        os.rename(tmp, dst)
        self.items[oid] = {"status": "written", "root_key": op["root_key"], "target": target, "size": len(data), "at": now()}
        print(f"phụ đề -> NAS: {target}", file=sys.stderr, flush=True)

    def _trash(self, oid, st):
        root = self.a.roots.get(st.get("root_key"))
        target = st.get("target") or ""
        if not root or not safe_rel(target) or not target.endswith(tuple(self.SUFFIX.values())):
            raise ValueError("Bản ghi không hợp lệ")
        if nas_ok([root]):
            return
        src = os.path.join(root, target)
        tdir = os.path.join(root, TRASH, "subs")
        os.makedirs(tdir, exist_ok=True)
        name = f"{oid}-{os.path.basename(target)}"[:240]
        if os.path.isfile(src) and not os.path.islink(src):
            if os.path.getsize(src) != st.get("size"):
                raise ValueError("File phụ đề trên NAS đã bị sửa – không đụng tới")
            os.rename(src, os.path.join(tdir, name))
        # bản ghi thùng rác tách riêng (để xoá hẳn đúng hạn kể cả khi cùng việc được ghi lại bản mới)
        self.items[f"{oid}~{now()}"] = dict(st, status="trashed", trash=f"{TRASH}/subs/{name}", at=now())
        self.items[oid] = {"status": "trashed", "target": target, "at": now()}
        print(f"phụ đề -> thùng rác: {target}", file=sys.stderr, flush=True)


class Runner:
    def __init__(self, a):
        self.a = a
        self.dir = a.data
        os.makedirs(self.dir, exist_ok=True)
        self.proc = None
        self.logf = None
        old = read_json(self.p("status.json")) or {}
        self.status = {"state": "idle", "runner": True, "last": old.get("last"), "runs": old.get("runs", 0)}
        self.ext_seen = False
        self.fetcher = Fetcher(self, a)
        self.cleaner = Cleaner(self, a)
        self.yt = YtFetcher(self, a)
        self.subs = SubWriter(self, a)
        self.yt_trash = YtTrash(self, a)
        self.yt_move = YtMove(self, a)
        self.yt_series = YtSeries(self, a)
        # GĐ B: --channels (+ --brain-url, HGVM_WORKER_TOKEN) -> chạy trên máy worker, nhận việc/gửi trạng thái qua kênh
        # file của đầu não; chỉ chạy khối thuộc kênh đang giữ. Không có --channels: chạy mọi khối như cũ.
        self.chsync = None
        names = [x.strip() for x in (getattr(a, "channels", "") or "").split(",") if x.strip()]
        if names:
            from hgvm_worker import ChannelSync, WorkerClient
            self.chsync = ChannelSync(WorkerClient(a.brain_url, caps=shared_worker_caps(a)), a.data, names)

    LABELS = {"tick": "", "fetcher": "tải cloud", "cleaner": "dọn phim", "yt": "tải YouTube", "yt_trash": "xoá video YouTube",
              "yt_move": "chuyển mục video YouTube", "yt_series": "gom phim bộ", "subs": "chép phụ đề ra NAS"}
    BLOCKS = {"import": ["tick"], "fetch": ["fetcher", "cleaner"], "yt-admin": ["yt_trash", "yt_move", "yt_series"],
              "subs": ["subs"]}

    def runs(self, block):
        """Khối có được chạy vòng này không (chế độ kênh: chỉ khối thuộc kênh đang giữ; YouTube tải đi riêng --yt-api)."""
        if not self.chsync:
            return True
        if block == "yt":
            return bool(getattr(self.a, "yt_api", ""))
        return any(block in self.BLOCKS.get(n, []) for n in self.chsync.held)

    def p(self, name):
        return os.path.join(self.dir, name)

    def save(self):
        self.status["heartbeat"] = now()
        write_json(self.p("status.json"), self.status)

    def start(self, req, trigger="admin", env=None):
        err = nas_ok(self.a.check)
        ext = other_runs(os.getpid(), self.a.script)
        if err or ext:
            self.status["last_refused"] = {"at": now(), "by": req.get("by"),
                                           "reason": err or "auto_import.py đang chạy (cron) – đợi lượt đó xong"}
            return
        ts = time.strftime("%Y%m%d-%H%M%S")
        log = f"run-{ts}.log"
        self.logf = open(self.p(log), "wb")
        self.logf.write(f"=== Bắt đầu {time.strftime('%d/%m/%Y %H:%M:%S')} – yêu cầu bởi {req.get('by') or '?'} ===\n".encode())
        self.logf.flush()
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", **(env or {}))
        self.proc = subprocess.Popen([self.a.python, "-u", os.path.basename(self.a.script), "--auto-full"],
                                     cwd=os.path.dirname(self.a.script), stdin=subprocess.DEVNULL,
                                     stdout=self.logf, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        self.status.update(state="running", trigger=trigger, by=req.get("by"), pid=self.proc.pid,
                           started_at=now(), log=log, stop_requested=False)
        self.status.pop("last_refused", None)
        self.prune()

    def prune(self):
        logs = sorted(f for f in os.listdir(self.dir) if f.startswith("run-") and f.endswith(".log"))
        for f in logs[:-KEEP_LOGS]:
            try:
                os.remove(self.p(f))
            except OSError:
                pass

    def finish(self, code):
        self.logf.write(f"\n=== Kết thúc {time.strftime('%d/%m/%Y %H:%M:%S')} – mã thoát {code} ===\n".encode())
        self.logf.close()
        self.logf = None
        self.status["last"] = {"trigger": self.status.get("trigger") or "admin", "by": self.status.get("by"), "started_at": self.status.get("started_at"),
                               "finished_at": now(), "exit_code": code, "log": self.status.get("log"),
                               "stopped": bool(self.status.get("stop_requested"))}
        self.status["runs"] = self.status.get("runs", 0) + 1
        self.status.update(state="idle", pid=None)
        self.proc = None

    def tick(self):
        req_path, stop_path = self.p("request.json"), self.p("stop")
        if os.path.exists(stop_path):
            os.remove(stop_path)
            if self.proc and self.proc.poll() is None and not self.status.get("stop_requested"):
                self.proc.send_signal(signal.SIGINT)  # script tự dừng an toàn sau phim hiện tại
                self.status.update(stop_requested=True, state="stopping")
        if os.path.exists(req_path):
            req = read_json(req_path) or {}
            os.remove(req_path)
            if self.proc is None:
                self.start(req if isinstance(req, dict) else {})
        if self.proc is not None and self.proc.poll() is not None:
            self.finish(self.proc.returncode)
        # lượt chạy bởi cron: hiện đuôi log để trang Quản Trị theo dõi, báo xong để website quét ngay
        ext = other_runs(os.getpid(), self.a.script) if self.proc is None else []
        if ext:
            self.status.update(external=True, external_pid=ext[0])
            with open(self.p("cron.log.tmp"), "w", encoding="utf-8") as f:
                f.write(tail(self.a.cron_log))
            os.replace(self.p("cron.log.tmp"), self.p("cron.log"))
            self.ext_seen = True
        elif self.ext_seen:
            self.ext_seen = False
            self.status.update(external=False, external_pid=None)
            self.status["last"] = {"trigger": "cron", "finished_at": now(), "log": "cron.log"}
            self.status["runs"] = self.status.get("runs", 0) + 1
        self.save()

    def loop(self):
        stop = []
        signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
        hello = False
        while not stop:
            if self.chsync:
                if not hello:
                    try:
                        self.chsync.c.hello()
                        hello = True
                    except Exception as e:  # noqa
                        print("kênh: chưa chào được đầu não:", repr(e), file=sys.stderr, flush=True)
                self.chsync.sync_in()
                if self.chsync.error:
                    print(self.chsync.error, file=sys.stderr, flush=True)
            for name, fn in (("tick", self.tick), ("fetcher", self.fetcher.tick), ("cleaner", self.cleaner.tick),
                             ("yt", self.yt.tick), ("yt_trash", self.yt_trash.tick), ("yt_move", self.yt_move.tick),
                             ("yt_series", self.yt_series.tick), ("subs", self.subs.tick)):
                if not self.runs(name):
                    continue
                try:
                    fn()
                except Exception as e:  # noqa – dịch vụ không được chết vì một lỗi lẻ
                    print(f"lỗi {self.LABELS[name]}:", repr(e), file=sys.stderr, flush=True)
            if self.chsync:
                self.chsync.sync_out()
            time.sleep(2)
        if self.runs("yt"):
            self.yt.stop_all()  # tắt dịch vụ -> dừng yt-dlp, lần sau tải tiếp
        if self.fetcher.copy:  # tắt dịch vụ -> dừng rclone, file dở sẽ chép lại
            proc = self.fetcher.copy[0]
            proc.terminate()
            proc.wait()
            self.fetcher.save()
        if self.proc and self.proc.poll() is None:  # tắt dịch vụ -> để script dừng an toàn
            self.proc.send_signal(signal.SIGINT)
            self.proc.wait()
            self.finish(self.proc.returncode)
        self.status["state"] = "offline"
        self.save()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/opt/docker-stack/HGVM/Movie/data/import")
    ap.add_argument("--script", default="/opt/docker-stack/HGVM/Movie/tools/importer/auto_import.py")
    ap.add_argument("--python", default="/usr/bin/python3")
    ap.add_argument("--cron-log", default="/opt/docker-stack/HGVM/Movie/data/import/auto_import_cron.log")
    ap.add_argument("--check", action="append", default=None, help="thư mục NAS phải không trống trước khi chạy")
    ap.add_argument("--download-root", default="/mnt/xpen240/Download-new", help="thư mục chờ của script nhập phim")
    ap.add_argument("--rclone", default="/usr/bin/rclone")
    ap.add_argument("--bwlimit", default="", help="giới hạn tốc độ tải cloud, vd. 40M")
    ap.add_argument("--min-free-gb", type=int, default=200)
    ap.add_argument("--ignore-other-runs", action="store_true", help="(thử nghiệm) không chờ các lượt auto_import khác")
    ap.add_argument("--ffmpeg", default="/usr/bin/ffmpeg")
    ap.add_argument("--ffprobe", default="/usr/bin/ffprobe")
    ap.add_argument("--allow-private", action="store_true", help="(thử nghiệm) cho phép URL nguồn AIOStreams trong mạng nội bộ")
    ap.add_argument("--roots", default="xpen240=/mnt/xpen240,xpen250=/mnt/xpen250", help="ổ thư viện được phép dọn phim (khoá=đường dẫn)")
    ap.add_argument("--source-root", default="", help="(thử nghiệm) chép từ thư mục cục bộ <gốc>/<nguồn> thay vì remote rclone")
    ap.add_argument("--media-root", default="/mnt/xpen240/Media", help="thư mục phần YouTube (Video, Am-Nhac, Karaoke); để trống để tắt")
    ap.add_argument("--node", default=os.path.expanduser("~/.nvm/versions/node/v22.22.1/bin/node"), help="JS runtime cho yt-dlp")
    # 02/12/2026: bỏ VNPT (.212) – web phát tạm YouTube đi ra cùng IP VNPT (đường mặc định), runner tải nhiều làm YouTube chặn bot
    # luôn cả phần phát trên app. Giữ VNPT riêng cho phát tạm.
    # 02/12/2026 chiều: Viettel/VNPT bị chặn bot nhiều giờ -> thêm đường VPN Mỹ (.214) làm luồng tải (không dùng cho phát tạm)
    ap.add_argument("--yt-sources", default=os.environ.get("HGVM_YT_SOURCES", "192.168.88.211,192.168.88.213"),
                    help="địa chỉ nguồn cho yt-dlp, mỗi địa chỉ một luồng tải song song (vd. 192.168.88.211,192.168.88.212,192.168.88.213); rỗng = 1 luồng như cũ")
    ap.add_argument("--yt-api", default=os.environ.get("HGVM_YT_API", ""),
                    help="GĐ B: URL đầu não (vd https://phim.hgvm.io.vn) – nhận việc YouTube qua API (token: HGVM_WORKER_TOKEN); trống = queue.json như cũ")
    ap.add_argument("--brain-url", default=os.environ.get("HGVM_BRAIN_URL", ""), help="GĐ B: URL đầu não cho --channels")
    ap.add_argument("--channels", default=os.environ.get("HGVM_RUNNER_CHANNELS", ""),
                    help="GĐ B: kênh nhận qua API (fetch,yt-admin,subs,import); trống = chạy mọi khối, đọc file như cũ")
    ap.add_argument("--caps", default=os.environ.get("HGVM_WORKER_CAPS", ""), help="khả năng worker, vd nas_write,cloud_mounts")
    ap.add_argument("--yt-cookies", default=os.environ.get("HGVM_YT_COOKIES", "none"), help="cookie YouTube: none (mặc định, tải không cookie) / rỗng = <data>/../yt-cookies.txt do quản trị tải lên / đường dẫn khác")
    a = ap.parse_args()
    # "none" = tải không cookie (29/11/2026 người dùng chọn chạy không cookie Premium; muốn dùng lại: --yt-cookies "" hoặc đường dẫn)
    a.yt_cookies = "" if a.yt_cookies == "none" else (a.yt_cookies or os.path.join(os.path.dirname(os.path.normpath(a.data)), "yt-cookies.txt"))
    a.check = a.check or ["/mnt/xpen240/Movies", "/mnt/xpen240/Download-new"]
    a.roots = dict(x.split("=", 1) for x in a.roots.split(",") if "=" in x)
    Runner(a).loop()


if __name__ == "__main__":
    main()
