"""Canh vòng sự kiện (gói ổn định 05/12/2026) – thay cho py-spy khi chẩn đoán web đứng.

Web chạy MỘT tiến trình uvicorn: mã đồng bộ chạy trên vòng sự kiện (vd. lệnh ghi SQLite chờ khoá tới busy_timeout 30 s)
làm MỌI request đứng, kể cả /healthz -> keepalived chk_web lỗi -> VIP chuyển máy.
Luồng canh: mỗi CHECK giây gửi một "nhịp" vào vòng (call_soon_threadsafe). Nhịp trễ hơn STALL giây -> ghi log WARNING kèm
ngăn xếp của LUỒNG VÒNG SỰ KIỆN đúng lúc đó (cho biết đang chặn ở hàm nào); khi vòng chạy lại -> ghi thời gian đứng.
Không đụng DB, không mạng. lag_ms() cho /healthz (mạng nhà). HGVM_LOOPWATCH=0 để tắt.
"""
import logging
import os
import sys
import threading
import time
import traceback

log = logging.getLogger("hgvm.loopwatch")

CHECK = float(os.environ.get("HGVM_LOOPWATCH_CHECK", "0.5"))
STALL = float(os.environ.get("HGVM_LOOPWATCH_STALL", "1.0"))
STACK_EVERY = 10.0      # tối đa 1 lần in ngăn xếp / 10 s (đứng dài thì in lại để thấy có đổi chỗ không)

_state = {"lag": 0.0, "max": 0.0, "stalls": 0, "thread": None}


def lag_ms():
    """Độ trễ nhịp gần nhất + lớn nhất từ lúc chạy (ms) và số lần đứng ≥ STALL."""
    return {"lag_ms": int(_state["lag"] * 1000), "max_lag_ms": int(_state["max"] * 1000), "stalls": _state["stalls"]}


def _stack(tid):
    f = sys._current_frames().get(tid)
    if f is None:
        return "(không lấy được ngăn xếp)"
    lines = traceback.format_stack(f)[-14:]
    return "".join(lines).rstrip()


def _run(loop, loop_tid, stop):
    while not stop.is_set():
        done = threading.Event()
        sent = time.monotonic()
        try:
            loop.call_soon_threadsafe(done.set)
        except RuntimeError:   # vòng đã đóng
            return
        stalled, last_stack = False, 0.0
        while not done.wait(0.1):
            if stop.is_set():
                return
            waited = time.monotonic() - sent
            if waited >= STALL and time.monotonic() - last_stack >= STACK_EVERY:
                if not stalled:
                    _state["stalls"] += 1
                stalled, last_stack = True, time.monotonic()
                log.warning("vòng sự kiện đứng %.1f s – đang chạy:\n%s", waited, _stack(loop_tid))
        lag = time.monotonic() - sent
        _state["lag"] = lag
        _state["max"] = max(_state["max"], lag)
        if stalled:
            log.warning("vòng sự kiện chạy lại sau %.1f s", lag)
        stop.wait(CHECK)


def start(loop):
    """Gọi TỪ vòng sự kiện (lifespan) – lấy luôn mã luồng của vòng. Trả Event để dừng."""
    stop = threading.Event()
    if os.environ.get("HGVM_LOOPWATCH", "1") == "0" or _state["thread"]:
        return stop
    th = threading.Thread(target=_run, args=(loop, threading.get_ident(), stop), daemon=True, name="loopwatch")
    _state["thread"] = th
    th.start()
    return stop
