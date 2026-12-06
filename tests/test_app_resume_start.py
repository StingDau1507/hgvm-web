"""Sửa A (05/12/2026): app ĐT + TV phát "xem tiếp" đúng đoạn máy chủ đã cắt.

Lỗi cũ: màn hình Đang xem/Chi tiết truyền vị trí lúc NẠP màn hình (cũ) vào trình phát, còn /tv/play không gửi `start`
nên máy chủ cắt từ vị trí MỚI NHẤT trong DB -> app xin đoạn khác -> ffmpeg chạy lại (+2,8–3 s; 4/6 lượt đo 18:42–18:47).
Không có công cụ Kotlin trên .178: kiểm mã nguồn (chặn quay lại lỗi cũ) + kiểm phía máy chủ vẫn nhận `start`."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
APPS = {"phone": ROOT / "android-phone/app/src/main/java/vn/hgvm/phone",
        "tv": ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"}


def _src(app, name):
    return (APPS[app] / name).read_text(encoding="utf-8")


def test_player_sends_start_in_play_body():
    for app in APPS:
        s = _src(app, "PlayerActivity.kt")
        i = s.index('val body = JSONObject().put("title_id", titleId)')
        j = s.index('App.api.post("/tv/play", body)', i)
        assert 'start?.let { body.put("start", it) }' in s[i:j], app
        # app dùng đúng giá trị đã gửi (hoặc vị trí xem tiếp máy chủ trả về khi không gửi)
        assert 'setup(s, start ?: s.optDouble("resume", 0.0))' in s[j:j + 200], app


def test_screen_positive_position_becomes_latest_resume():
    for app in APPS:
        s = _src(app, "MainActivity.kt")
        m = re.search(r'fun play\(titleId: String, episodeId: String\?, start: Double\?, label: String\) \{(.*?)\n    \}', s, re.S)
        assert m, app
        body = m.group(1)
        assert 'start?.takeIf { it <= 0.0 } ?: -1.0' in body, app       # >0 (có thể cũ) -> -1 = vị trí mới nhất
        assert 'start ?: -1.0' not in body.replace('start?.takeIf { it <= 0.0 } ?: -1.0', ''), app


def _kotlin_start_extra(start):
    """Mô phỏng đúng biểu thức Kotlin trong MainActivity.play()."""
    return start if (start is not None and start <= 0.0) else -1.0


def _player_open_start(extra):
    """PlayerActivity: getDoubleExtra("start", -1.0) -> open(ep, if (start >= 0) start else null)."""
    return extra if extra >= 0 else None


def test_semantics():
    assert _player_open_start(_kotlin_start_extra(None)) is None          # thẻ YouTube / không vị trí
    assert _player_open_start(_kotlin_start_extra(0.0)) == 0.0            # "Xem từ đầu": gửi start=0 tường minh
    assert _player_open_start(_kotlin_start_extra(12355.9)) is None       # "Xem tiếp": máy chủ dùng vị trí MỚI NHẤT


def test_server_accepts_start():
    s = (ROOT / "tvsvc/server.py").read_text(encoding="utf-8")
    assert 'st = d.get("start") if isinstance(d.get("start"), (int, float)) and d.get("start") >= 0 else resume' in s
    assert "s.start_k = s.seg_at(st)" in s


def test_version_bumped():
    ph = (ROOT / "android-phone/app/build.gradle.kts").read_text()
    tv = (ROOT / "android-tv/app/build.gradle.kts").read_text()
    assert re.search(r"versionCode = (3[5-9]|[4-9][0-9])\b", ph), "app ĐT phải ≥ 0.9.20 (35)"   # 0.9.21 (36) ở M1
    assert re.search(r"versionCode = (4[5-9]|[5-9][0-9])\b", tv), "TV phải ≥ 1.8.4 (45)"   # 1.9.0 (46) ở nhánh tv-190
