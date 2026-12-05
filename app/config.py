"""Cấu hình đọc từ biến môi trường (.env được docker compose nạp)."""
import ipaddress
import os
import secrets


def _env(name, default=None):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _list(name, default=""):
    return [x.strip() for x in (_env(name, default) or "").split(",") if x.strip()]


def _pairs(name, default=""):
    """'xpen240=/media/xpen240,xpen250=/media/xpen250' -> {'xpen240': '/media/xpen240', ...}"""
    out = {}
    for item in _list(name, default):
        k, _, v = item.partition("=")
        out[k.strip()] = v.strip()
    return out


class Settings:
    def __init__(self):
        self.data_dir = _env("HGVM_DATA_DIR", "/data")
        # Chế độ dự phòng (máy .178 khi vuminh-home là máy chính): DB là bản sao đồng bộ định kỳ, tắt tác vụ nền,
        # Telegram, quản trị/đăng ký/duyệt tải. Không bật -> hành vi y như cũ.
        self.standby = _env("HGVM_STANDBY", "0") == "1"
        self.cache_dir = _env("HGVM_CACHE_DIR", os.path.join(self.data_dir, "cache"))
        # thư mục phim tải về chờ auto_import.py chuyển vào thư viện (chỉ để hiển thị; mặc định <xpen240>/Download-new)
        self.download_dir = _env("HGVM_DOWNLOAD_DIR", "")
        # Gốc thư viện: khoá -> đường dẫn trong container
        self.roots = _pairs("HGVM_ROOTS", "xpen240=/media/xpen240,xpen250=/media/xpen250")
        # Đường dẫn tương ứng trên máy host (để webhook gửi đường dẫn /mnt/... vẫn hiểu)
        self.host_roots = _pairs("HGVM_HOST_ROOTS", "xpen240=/mnt/xpen240,xpen250=/mnt/xpen250")
        # Thư mục phim lẻ / phim bộ bên trong mỗi gốc
        self.movie_dirs = _list("HGVM_MOVIE_DIRS", "xpen240:Movies,xpen240:Media")  # Media = phần YouTube
        self.tv_dirs = _list("HGVM_TV_DIRS", "xpen240:TV_Shows,xpen250:TV_Shows,xpen240:Media")  # Media/Phim-Bo = phim bộ YouTube/Facebook
        self.secret_key = _env("HGVM_SECRET_KEY") or self._persisted_secret()
        self.tmdb_api_key = _env("TMDB_API_KEY")
        self.tmdb_token = _env("TMDB_TOKEN")
        self.tmdb_language = _env("TMDB_LANGUAGE", "vi-VN")
        # AIOStreams: URL cài đặt …/manifest.json (bí mật – có thể đặt ở đây thay vì nhập trong trang Quản trị)
        self.aio_manifest = _env("HGVM_AIO_MANIFEST", "")
        self.aio_timeout = float(_env("HGVM_AIO_TIMEOUT", "20"))
        self.hwaccel = _env("HGVM_HWACCEL", "auto")  # auto | nvenc | vaapi | qsv | none
        self.vaapi_device = _env("HGVM_VAAPI_DEVICE", "/dev/dri/renderD128")
        self.lan_nets = [ipaddress.ip_network(n, strict=False) for n in _list(
            "HGVM_LAN_CIDRS", "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16")]
        self.admin_nets = [ipaddress.ip_network(n, strict=False) for n in _list(
            "HGVM_ADMIN_CIDRS", "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10")]
        # proxy tin cậy (được đọc X-Forwarded-For): dải IP, hoặc TÊN container (vd "caddy") – tên được phân giải
        # định kỳ, nên chỉ đúng container đó được tin, không phải cả mạng docker
        _tp = _list("HGVM_TRUSTED_PROXIES", "127.0.0.0/8,::1/128,172.16.0.0/12,10.0.0.0/8,192.168.0.0/16")
        self.trusted_proxy_hosts = [n for n in _tp if not any(ch.isdigit() for ch in n.split("/")[0][:1]) and ":" not in n]
        self.trusted_proxies = [ipaddress.ip_network(n, strict=False) for n in _tp if n not in self.trusted_proxy_hosts]
        self.cookie_secure = _env("HGVM_COOKIE_SECURE", "1") == "1"
        self.session_days = int(_env("HGVM_SESSION_DAYS", "30"))
        self.seg_token_ttl = int(_env("HGVM_SEG_TOKEN_TTL", "300"))
        self.max_ahead_seconds = int(_env("HGVM_MAX_AHEAD", "150"))
        self.remote_max_bitrate = int(_env("HGVM_REMOTE_MAX_KBPS", "8000"))
        # 05/12/2026: trần thiết bị thấp hơn gốc (tiết kiệm 4G) mà gốc ≤1080p và ≤ ngưỡng này -> phát gốc. 0 = tắt
        self.saver_remux_kbps = int(_env("HGVM_SAVER_REMUX_KBPS", "3000"))
        self.max_transcodes = int(_env("HGVM_MAX_TRANSCODES", "6"))
        self.scan_interval_min = int(_env("HGVM_SCAN_INTERVAL_MIN", "30"))
        self.full_scan_hour = int(_env("HGVM_FULL_SCAN_HOUR", "3"))
        # Nhãn trên poster: "Mới ra mắt" (phim lẻ, theo ngày phát hành TMDB), "Tập mới" (phim bộ, tập lên sóng gần đây),
        # "Mới thêm" (file mới chép lên NAS)
        self.badge_release_days = int(_env("HGVM_BADGE_RELEASE_DAYS", "60"))
        # Gốc mount các nguồn cloud (rclone, chỉ đọc): /cloud/{TV1K,TV1K1,LTTA_2024,LTTA_Meback,LTTA_New}
        self.cloud_root = _env("HGVM_CLOUD_ROOT", "/cloud")
        # Tự tải phim được yêu cầu khi nguồn cloud khớp chính xác (0 = luôn chờ quản trị chọn)
        self.cloud_auto = _env("HGVM_CLOUD_AUTO", "1") == "1"
        # Yêu cầu tồn đọng: chỉ tải khi không còn việc của thành viên; tối đa N việc cùng lúc và X GB/24 giờ
        self.backlog_active = int(_env("HGVM_BACKLOG_ACTIVE", "1"))
        self.backlog_gb_day = int(_env("HGVM_BACKLOG_GB_DAY", "300"))
        self.badge_air_days = int(_env("HGVM_BADGE_AIR_DAYS", "7"))
        self.badge_added_days = int(_env("HGVM_BADGE_ADDED_DAYS", "7"))
        self.webhook_secret = _env("HGVM_WEBHOOK_SECRET")
        self.telegram_token = _env("TELEGRAM_BOT_TOKEN")
        self.telegram_chat = _env("TELEGRAM_CHAT_ID")
        self.site_name = _env("HGVM_SITE_NAME", "HGVM")
        self.web_dir = _env("HGVM_WEB_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "web", "dist"))
        self.ffmpeg = _env("HGVM_FFMPEG", "ffmpeg")
        self.ffprobe = _env("HGVM_FFPROBE", "ffprobe")
        self.missing_grace_days = int(_env("HGVM_MISSING_GRACE_DAYS", "7"))
        # Dịch tóm tắt không phải tiếng Việt bằng Ollama nội bộ. Để trống URL = tắt.
        self.translate_url = (_env("HGVM_TRANSLATE_URL") or "").rstrip("/")
        self.translate_model = _env("HGVM_TRANSLATE_MODEL", "gemma4:e4b")

    def _persisted_secret(self):
        os.makedirs(self.data_dir, exist_ok=True)
        p = os.path.join(self.data_dir, "secret.key")
        if os.path.exists(p):
            with open(p) as f:
                return f.read().strip()
        s = secrets.token_hex(32)
        with open(p, "w") as f:
            f.write(s)
        os.chmod(p, 0o600)
        return s

    def library_dirs(self, kind):
        """[(root_key, abs_path_of_root, subdir)] cho 'movie' hoặc 'tv'."""
        out = []
        for item in (self.movie_dirs if kind == "movie" else self.tv_dirs):
            key, _, sub = item.partition(":")
            if key in self.roots:
                out.append((key, self.roots[key], sub))
        return out


settings = Settings()


def reload():
    global settings
    settings = Settings()
    return settings
