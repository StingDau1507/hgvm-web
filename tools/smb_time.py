"""Đọc GIỜ CỦA MÁY CHỦ SMB (NAS) từ gói SMB2 NEGOTIATE (trường SystemTime) – không cần đăng nhập, không ghi gì.
Dùng để xác minh mtime trên NAS do NAS đặt (thử lệch giờ) và làm nguồn giờ NAS độc lập cho hgvm-role."""
import socket
import struct
import sys
import time

EPOCH_DIFF = 11644473600  # giây từ 1601-01-01 tới 1970-01-01


def smb_server_time(ip, port=445, timeout=5):
    dialects = [0x0202, 0x0210, 0x0300, 0x0302]
    hdr = b"\xfeSMB" + struct.pack("<HHIHHIIQIIQ16s", 64, 0, 0, 0, 1, 0, 0, 0, 0xFEFF, 0, 0, b"\0" * 16)
    body = struct.pack("<HHHHI16sIHH", 36, len(dialects), 1, 0, 0, b"hgvm-time-probe!", 0, 0, 0)
    body += b"".join(struct.pack("<H", d) for d in dialects)
    pkt = hdr + body
    with socket.create_connection((ip, port), timeout=timeout) as s:
        s.sendall(struct.pack(">I", len(pkt)) + pkt)
        n = struct.unpack(">I", s.recv(4))[0] & 0xFFFFFF
        data = b""
        while len(data) < n:
            chunk = s.recv(n - len(data))
            if not chunk:
                break
            data += chunk
    if data[:4] != b"\xfeSMB":
        raise ValueError("không phải SMB2")
    ft = struct.unpack("<Q", data[64 + 40:64 + 48])[0]
    return ft / 1e7 - EPOCH_DIFF


if __name__ == "__main__":
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.88.240"
    t0 = time.time()
    st = smb_server_time(ip)
    print(f"NAS {ip}: {st:.3f}  máy này: {t0:.3f}  lệch: {st - t0:+.3f}s")
