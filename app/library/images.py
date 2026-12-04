"""Cache ảnh: chuyển poster/backdrop/logo/ảnh tập sang WebP nhiều cỡ, phục vụ bằng mã mờ."""
import io
import os
import re

from PIL import Image

from .. import config

SIZES = {"poster": (185, 342, 780), "backdrop": (780, 1280, 1920), "logo": (300, 600), "still": (300, 780), "season": (185, 342)}
SAFE = re.compile(r"^[A-Za-z0-9_-]+$")


def _dir(title_id):
    d = os.path.join(config.settings.cache_dir, "images", title_id)
    os.makedirs(d, exist_ok=True)
    return d


def store(title_id, kind, data_or_path, name=None):
    """Lưu ảnh; name dùng cho still/season (vd. mã tập). Trả về True nếu thành công."""
    name = name or kind
    try:
        if isinstance(data_or_path, (bytes, bytearray)):
            im = Image.open(io.BytesIO(data_or_path))
        else:
            im = Image.open(data_or_path)
        im.load()
    except Exception:
        return False
    keep_alpha = kind == "logo"
    im = im.convert("RGBA" if keep_alpha else "RGB")
    d = _dir(title_id)
    for w in SIZES[kind]:
        if im.width > w:
            h = round(im.height * w / im.width)
            out = im.resize((w, h), Image.LANCZOS)
        else:
            out = im
        out.save(os.path.join(d, f"{name}_{w}.webp"), "WEBP", quality=82 if kind != "logo" else 90, method=4)
    return True


def path_for(title_id, kind, w, name=None):
    name = name or kind
    if not (SAFE.match(title_id) and SAFE.match(name)) or kind not in SIZES:
        return None
    sizes = SIZES[kind]
    try:
        w = int(w)
    except ValueError:
        w = sizes[-1]
    choice = next((s for s in sizes if s >= w), sizes[-1])
    p = os.path.join(config.settings.cache_dir, "images", title_id, f"{name}_{choice}.webp")
    return p if os.path.exists(p) else None


def has(title_id, kind, name=None):
    return path_for(title_id, kind, SIZES[kind][0], name) is not None


def remove_title(title_id):
    import shutil
    if SAFE.match(title_id):
        shutil.rmtree(os.path.join(config.settings.cache_dir, "images", title_id), ignore_errors=True)
