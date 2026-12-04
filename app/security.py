"""Mật khẩu (scrypt), token ký HMAC, mã ngẫu nhiên, nhận diện IP/LAN, TOTP."""
import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import struct
import time
import unicodedata

from . import config

ALPHABET = "23456789abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ"


def rand_id(prefix, n=10):
    return prefix + "_" + "".join(secrets.choice(ALPHABET) for _ in range(n))


# ---------- mật khẩu ----------
def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              dklen=len(base64.b64decode(dk)))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:
        return False


# ---------- token ký ----------
def _key(purpose: str) -> bytes:
    return hmac.new(config.settings.secret_key.encode(), purpose.encode(), hashlib.sha256).digest()


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def b64u_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(purpose: str, payload: str, ttl: int) -> str:
    exp = int(time.time()) + ttl
    msg = f"{payload}.{exp}"
    sig = hmac.new(_key(purpose), msg.encode(), hashlib.sha256).digest()[:18]
    return f"{exp}.{b64u(sig)}"


def verify(purpose: str, payload: str, token: str) -> bool:
    try:
        exp_s, sig = token.split(".", 1)
        exp = int(exp_s)
        if exp < time.time():
            return False
        good = hmac.new(_key(purpose), f"{payload}.{exp}".encode(), hashlib.sha256).digest()[:18]
        return hmac.compare_digest(b64u(good), sig)
    except Exception:
        return False


def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


# ---------- IP ----------
def _in(ip, nets):
    try:
        a = ipaddress.ip_address(ip)
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return any(a in n for n in nets)
    except ValueError:
        return False


_proxy_cache = {"at": 0.0, "nets": []}


def trusted_nets():
    """Dải proxy tin cậy + IP hiện tại của các container proxy khai báo theo tên (phân giải lại mỗi 60 giây)."""
    hosts = config.settings.trusted_proxy_hosts
    if not hosts:
        return config.settings.trusted_proxies
    now = time.time()
    if now - _proxy_cache["at"] > 60:
        nets = []
        for h in hosts:
            try:
                for info in socket.getaddrinfo(h, None):
                    nets.append(ipaddress.ip_network(info[4][0]))
            except OSError:
                pass
        _proxy_cache.update(at=now, nets=nets)
    return config.settings.trusted_proxies + _proxy_cache["nets"]


def client_ip(scope_client_host: str, headers) -> str:
    """IP thật: chỉ tin X-Forwarded-For khi request đến từ proxy tin cậy (Caddy)."""
    ip = scope_client_host or "0.0.0.0"
    trusted = trusted_nets()
    if _in(ip, trusted):
        xff = headers.get("x-forwarded-for")
        if xff:
            # lấy IP ngoài cùng bên phải không phải proxy tin cậy
            for cand in reversed([h.strip() for h in xff.split(",") if h.strip()]):
                if not _in(cand, trusted):
                    return cand
            return xff.split(",")[0].strip()
        xr = headers.get("x-real-ip")
        if xr:
            return xr.strip()
    return ip


def is_lan(ip: str) -> bool:
    return _in(ip, config.settings.lan_nets)


def is_admin_net(ip: str) -> bool:
    return _in(ip, config.settings.admin_nets)


def same_net24(a: str, b: str) -> bool:
    try:
        x, y = ipaddress.ip_address(a), ipaddress.ip_address(b)
        if x.version != y.version:
            return False
        if x.version == 4:
            return ipaddress.ip_network(f"{a}/24", strict=False) == ipaddress.ip_network(f"{b}/24", strict=False)
        return ipaddress.ip_network(f"{a}/56", strict=False) == ipaddress.ip_network(f"{b}/56", strict=False)
    except ValueError:
        return False


# ---------- TOTP (RFC 6238) ----------
def totp_new_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode().rstrip("=")


def totp_at(secret: str, t: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", t // 30), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def totp_verify(secret: str, code: str) -> bool:
    code = (code or "").strip().replace(" ", "")
    now = int(time.time())
    return any(hmac.compare_digest(totp_at(secret, now + d * 30), code) for d in (-1, 0, 1))


# ---------- chuẩn hoá tiếng Việt cho tìm kiếm ----------
def fold(s: str) -> str:
    if not s:
        return ""
    s = s.replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.lower()
