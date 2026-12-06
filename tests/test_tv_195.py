"""App TV 1.9.5 (versionCode 51) – sửa theo báo cáo thử 1.9.4 trên XGIMI (~/hgvm-ha/tv-test/report-1.9.4.md, 06/12/2026).

(1) ô tìm thường không thấy con trỏ -> viền trắng; (2) Gboard TV giữ ▲/◀, Back chỉ tắt bàn phím -> Back chặn TRƯỚC bộ gõ,
bàn phím bị tắt thì thôi nhập, ô thường mà bàn phím còn hiện thì ẩn; (3) màn Tìm kiếm Phim: phim trước video (user chốt);
(4) "Đã gửi – chờ quản trị duyệt" tự ẩn sau 8 s (lỗi thì giữ).
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def test_version_195():
    g = (ROOT / "android-tv/app/build.gradle.kts").read_text(encoding="utf-8")
    assert "versionCode = 51" in g and 'versionName = "1.9.5"' in g


# ---------------- (1) viền ----------------

def test_field_border_when_focused():
    v = _src("VoiceSearch.kt")
    assert "const val FIELD_BORDER_DP = 3" in v
    assert ".border(FIELD_BORDER_DP.dp, if (focused) androidx.compose.ui.graphics.Color.White else androidx.compose.ui.graphics.Color.Transparent, shape)" in v
    assert "import androidx.compose.foundation.border" in v


# ---------------- (2) bàn phím ----------------

def test_back_before_ime_leaves_editing():
    v = _src("VoiceSearch.kt")
    assert "@OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)\n@Composable\nfun TvSearchField(" in v
    i = v.index(".onInterceptKeyBeforeSoftKeyboard { e ->")
    blk = v[i:i + 200]
    assert "e.key == Key.Back" in blk and "KeyEventType.KeyUp) leave(true); true } else false" in blk
    # chỉ Back – D-pad vẫn để bàn phím dùng
    assert "DirectionUp" not in blk and "DirectionLeft" not in blk


def test_leave_hides_ime_both_ways():
    v = _src("VoiceSearch.kt")
    assert "fun leave(returnFocus: Boolean) { kb?.hide(); hideIme(view);" in v
    assert "hideSoftInputFromWindow(v.windowToken, 0)" in v


def _closed(seen, visible):  # mô phỏng imeClosedWhileEditing
    return seen and visible is False


def test_ime_poll_logic_simulation():
    v = _src("VoiceSearch.kt")
    assert "fun imeClosedWhileEditing(seen: Boolean, visible: Boolean?): Boolean = seen && visible == false" in v
    # chuỗi đo: chưa hiện (False lúc đầu – bàn phím đang mở) không được thoát; hiện rồi ẩn -> thoát
    def run(seq):
        seen = False
        for i, vis in enumerate(seq):
            if vis is True:
                seen = True
            if _closed(seen, vis):
                return i
        return None
    assert run([False, False, True, True, False]) == 4
    assert run([False, None, False]) is None          # máy không báo insets -> không tự thoát
    assert run([None, True, None, True]) is None      # không rõ != ẩn
    i = v.index("var seen = false")
    loop = v[i:i + 400]
    assert "while (editing)" in loop and "if (imeClosedWhileEditing(seen, vis)) { leave(true); break }" in loop


def test_plain_state_hides_stray_ime():
    v = _src("VoiceSearch.kt")
    assert "repeat(IME_CHECKS_PLAIN) { delay(IME_POLL_MS); if (imeVisible(view) == true) hideIme(view) }" in v


# ---------------- (3) phim trước video ----------------

def test_phim_first_source():
    s = _src("Screens.kt")
    assert "fun phimFirst(list: List<Card>): List<Card> = list.filter { !it.isYt } + list.filter { it.isYt }" in s
    assert 'items = phimFirst(cards(j.optJSONArray("items"))) + cards(j.optJSONArray("external"))' in s


def test_phim_first_simulation():
    items = [("v1", True), ("Mai", False), ("v2", True), ("Mai 2", False)]
    out = [n for n, yt in items if not yt] + [n for n, yt in items if yt]
    assert out == ["Mai", "Mai 2", "v1", "v2"]   # giữ thứ tự máy chủ trong nhóm


# ---------------- (4) banner tự ẩn ----------------

def test_msg_autohide():
    t = _src("TvSections.kt")
    assert "const val MSG_HIDE_MS = 8000L" in t
    assert 'm.startsWith("Đã gửi") || m.startsWith("Đang tải")' in t
    for f, n in (("YouTube.kt", 1), ("YtChannel.kt", 2)):
        s = _src(f)
        assert s.count("var msg by remember { mutableStateOf<String?>(null) }\n    AutoHideMsg(msg) { msg = null }") == n


def test_msg_autohide_simulation():
    def hides(m):
        return m is not None and (m.startswith("Đã gửi") or m.startswith("Đang tải"))
    assert hides('Đã gửi – chờ quản trị duyệt: "SAU LỜI TỪ KHƯỚC"')
    assert hides("Đang tải 3 video")
    assert not hides("HTTP 500")          # lỗi giữ lại
    assert not hides(None)
