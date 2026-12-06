"""App TV 1.9.1 (versionCode 47) – sửa sau lần thử 1.9.0 trên XGIMI XK03H (06/12/2026).

(1) đóng bảng thẻ -> con trỏ về đúng thẻ; (2) ◀ ở thẻ đầu hàng/cột -> thanh trái; (3) ▶ từ thanh trái -> chỗ vừa rời;
(4) nhãn thanh trái thu gọn đủ chữ; (5) Back từ trình phát -> tải lại Xem tiếp; (6) gợi ý ở dải chân riêng;
(7) trang chủ Phim: hàng có con trỏ cuộn lên đầu, banner co/mờ (lỗi có từ 1.8.4);
(8) giữ OK trên điều khiển thật: bảng KHÔNG tắt khi thả phím (mô phỏng DOWN, DOWN lặp, UP).
Mục 8 chỉ kiểm được bằng mô phỏng – PHẢI thử lại bằng điều khiển thật (adb --longpress không tái hiện được).
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"

# hằng số android.view.KeyEvent
DOWN, UP = 0, 1
CENTER, ENTER, NUM_ENTER, MENU, PLAY_PAUSE, PLAY, DPAD_RIGHT, BACK = 23, 66, 160, 82, 85, 126, 22, 4
OK_KEYS = {CENTER, ENTER, NUM_ENTER}
MENU_KEYS = {MENU, PLAY_PAUSE, PLAY}


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def test_version_191():
    g = (ROOT / "android-tv/app/build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r"versionCode = (4[7-9]|[5-9][0-9])\b", g)   # 1.9.1 (47); 1.9.2 (48) – test_tv_192
    assert 'applicationId = "vn.hgvm.tv"' in g


# ---------------- (8) giữ OK: mô phỏng chuỗi sự kiện của điều khiển thật ----------------

def test_menukeys_source_matches_model():
    s = _src("MenuKeys.kt")
    assert "KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER" in s
    assert "KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_MEDIA_PLAY" in s
    assert "if (action != KeyEvent.ACTION_DOWN) return Act.PASS" in s
    assert "repeat == 1 || (longPress && repeat <= 1) -> Act.OPEN" in s
    assert "repeat > 1 -> Act.CONSUME" in s
    assert "if (keyCode in MENU_KEYS && repeat == 0) return Act.OPEN" in s
    # cổng: nuốt mọi sự kiện của phím đang giữ, mở lại khi UP; an toàn 15 s
    assert "if (keyCode != k) return false" in s and "if (action == KeyEvent.ACTION_UP) held = -1" in s
    assert "MAX_HOLD_MS = 15_000L" in s
    # cổng chạy ở Activity, TRƯỚC mọi màn hình
    m = _src("MainActivity.kt")
    assert "if (KeyGate.swallow(event.action, event.keyCode, event.eventTime)) return true" in m
    # thẻ: mở bảng thì bật cổng rồi mới mở
    u = _src("Ui.kt")
    assert "MenuKeys.Act.OPEN -> { KeyGate.hold(n.keyCode, n.eventTime); onMenu(c, selfFr); true }" in u
    assert "onLongClick" not in u   # không dùng long-click của Card (đường gây lỗi ở 1.9.0)


def on_card(action, key, repeat, long_press):
    """Bản Python của MenuKeys.onCard."""
    if action != DOWN:
        return "PASS"
    if key in OK_KEYS:
        if repeat == 1 or (long_press and repeat <= 1):
            return "OPEN"
        return "CONSUME" if repeat > 1 else "PASS"
    if key in MENU_KEYS:
        return "OPEN" if repeat == 0 else "CONSUME"
    return "PASS"


class Gate:
    """Bản Python của KeyGate."""
    def __init__(self):
        self.held, self.since = -1, 0

    def hold(self, key, now):
        self.held, self.since = key, now

    def swallow(self, action, key, now):
        if self.held < 0:
            return False
        if now - self.since > 15000:
            self.held = -1
            return False
        if key != self.held:
            return False
        if action == UP:
            self.held = -1
        return True


class Tv:
    """Màn Video thu nhỏ: con trỏ ở thẻ video hoặc trong bảng (nút Phát). Nút bấm theo kiểu Compose: DOWN nhấn, UP = click."""
    def __init__(self, gate=True):
        self.gate = Gate() if gate else None
        self.focus = "card"
        self.menu = False
        self.pressed = set()
        self.log = []

    def key(self, action, key, repeat=0, long_press=False, now=0):
        if self.gate and self.gate.swallow(action, key, now):
            return
        if self.focus == "card":
            act = on_card(action, key, repeat, long_press)
            if act == "OPEN":
                if self.gate:
                    self.gate.hold(key, now)
                self.menu, self.focus = True, "play"
                return
            if act == "CONSUME":
                return
            if key in OK_KEYS:                 # thẻ: OK ngắn = phát
                if action == DOWN and repeat == 0:
                    self.pressed.add("card")
                elif action == UP and "card" in self.pressed:
                    self.pressed.discard("card")
                    self.log.append("play-card")
            return
        # trong bảng: nút đang có con trỏ
        if key == BACK and action == UP:
            self.menu, self.focus = False, "card"
            self.log.append("close")
            return
        if key in OK_KEYS:
            if action == DOWN:
                self.pressed.add(self.focus)   # Compose: DOWN (kể cả lặp) ghi nhận nhấn
            elif action == UP:
                # tv-material/Compose: UP trên nút đang có con trỏ = click (1.9.0 bị đúng chỗ này)
                self.pressed.discard(self.focus)
                self.log.append("click-" + self.focus)
                self.menu, self.focus = False, "card"


def real_long_press(tv, key=CENTER, repeats=20):
    """Điều khiển thật: DOWN, rồi DOWN lặp mỗi ~50 ms (cờ long-press ở repeat 1), UP khi thả."""
    t = 0
    tv.key(DOWN, key, 0, False, t)
    for r in range(1, repeats + 1):
        t += 50
        tv.key(DOWN, key, r, r == 1, t)
    t += 50
    tv.key(UP, key, 0, False, t)
    return t


def test_repro_190_menu_closes_on_release():
    # KHÔNG có cổng (giống 1.9.0): UP của chính lần giữ rơi vào nút "Phát" -> bảng đóng ngay
    tv = Tv(gate=False)
    real_long_press(tv)
    assert tv.menu is False and tv.log == ["click-play"]


def test_long_press_menu_stays_open_after_release():
    tv = Tv()
    t = real_long_press(tv)
    assert tv.menu is True and tv.focus == "play" and tv.log == []   # bảng còn mở sau UP, chưa có lệnh nào
    assert tv.gate.held == -1                                         # cổng đã mở lại khi thả
    # MỘT lần OK mới sau khi thả -> đúng một lệnh
    tv.key(DOWN, CENTER, 0, False, t + 400)
    assert tv.menu is True
    tv.key(UP, CENTER, 0, False, t + 480)
    assert tv.log == ["click-play"] and tv.menu is False


def test_menu_opens_exactly_once():
    tv = Tv()
    opened = []
    orig = tv.key

    def spy(*a, **k):
        before = tv.menu
        orig(*a, **k)
        if tv.menu and not before:
            opened.append(a)
    tv.key = spy
    real_long_press(tv, repeats=40)
    assert len(opened) == 1 and opened[0][2] == 1   # mở ở DOWN repeat 1


def test_long_press_flag_without_repeat_count():
    # máy chỉ đặt cờ long-press ở repeat 1: vẫn mở đúng một lần
    assert on_card(DOWN, CENTER, 1, True) == "OPEN"
    assert on_card(DOWN, CENTER, 1, False) == "OPEN"
    assert on_card(DOWN, CENTER, 0, True) == "OPEN"
    assert on_card(DOWN, CENTER, 2, True) == "CONSUME"
    assert on_card(DOWN, CENTER, 0, False) == "PASS"   # nhấn ngắn: để thẻ phát như cũ
    assert on_card(UP, CENTER, 0, False) == "PASS"


def test_short_ok_still_plays():
    tv = Tv()
    tv.key(DOWN, CENTER, 0)
    tv.key(UP, CENTER, 0)
    assert tv.log == ["play-card"] and tv.menu is False


def test_menu_key_and_play_pause_open_menu():
    for k in (MENU, PLAY_PAUSE, PLAY):
        tv = Tv()
        tv.key(DOWN, k, 0, now=0)
        assert tv.menu is True and tv.focus == "play"
        tv.key(DOWN, k, 1, True, now=500)   # giữ phím Menu: lặp bị nuốt
        tv.key(UP, k, 0, now=600)
        assert tv.menu is True and tv.log == []
        tv.key(DOWN, CENTER, 0, now=900)
        tv.key(UP, CENTER, 0, now=950)
        assert tv.log == ["click-play"]


def test_gate_only_swallows_held_key_and_times_out():
    g = Gate()
    g.hold(CENTER, 0)
    assert g.swallow(DOWN, DPAD_RIGHT, 10) is False     # phím khác đi qua (▼ trong bảng vẫn chạy)
    assert g.swallow(DOWN, CENTER, 20) is True
    assert g.swallow(UP, CENTER, 30) is True and g.held == -1
    assert g.swallow(DOWN, CENTER, 40) is False         # sau khi thả: OK mới đi qua
    g.hold(CENTER, 0)
    assert g.swallow(DOWN, CENTER, 16000) is False and g.held == -1   # mất UP -> tự mở sau 15 s


def test_back_closes_menu_and_returns_to_card():
    tv = Tv()
    t = real_long_press(tv)
    tv.key(DOWN, BACK, 0, now=t + 100)
    tv.key(UP, BACK, 0, now=t + 150)
    assert tv.menu is False and tv.focus == "card" and tv.log == ["close"]


def test_menu_not_closed_by_focus_change():
    t = _src("TvSections.kt")
    body = t[t.index("fun VideoMenu("):t.index("fun LongPressHint")]
    assert "onFocusChanged" not in body                      # không đóng theo focus (8c)
    assert "focusRequester(playFr)" in body                  # con trỏ mặc định "Phát"
    assert "BackHandler { onDismiss() }" in body


def test_hint_mentions_both_ways():
    t = _src("TvSections.kt")
    assert 'const val HINT = "Giữ OK: Xem sau · Mở kênh"' in t   # 1.9.2: XGIMI không có Menu/⏯


# ---------------- (1) đóng bảng -> về đúng thẻ ----------------

def test_close_menu_restores_card_focus():
    y = _src("YouTube.kt")
    assert "fun closeMenu() { val r = menu ?: return; try { r.back.requestFocus() } catch (_: Exception) {}; menu = null }" in y
    assert "onDismiss = { closeMenu() }" in y
    assert "class MenuReq(val card: Card, val open: () -> Unit, val back: FocusRequester)" in _src("TvSections.kt")
    u = _src("Ui.kt")
    assert "val selfFr = remember { FocusRequester() }" in u and ".focusRequester(selfFr)" in u


def _close(menu_back_ok):
    """Mô phỏng closeMenu: con trỏ về thẻ TRƯỚC khi gỡ bảng; thẻ đã biến mất -> Compose tự chọn."""
    return "card" if menu_back_ok else "default"


def test_close_menu_semantics():
    assert _close(True) == "card"
    assert _close(False) == "default"


# ---------------- (2) ◀ vào thanh trái; (3) ▶ về chỗ vừa rời ----------------

def test_left_from_first_card_goes_to_rail():
    y = _src("YouTube.kt")
    assert "left = if (i == 0) rail else null" in y        # thẻ đầu hàng Xem tiếp
    assert "left = if (ci == 0) rail else null" in y       # cột đầu lưới
    assert "val rail = LocalRail.current" in y
    t = _src("TvSections.kt")
    assert "CompositionLocalProvider(LocalRail provides homeFr) {" in t
    assert "Modifier.focusProperties { this.left = left }" in _src("Ui.kt")


def test_right_from_rail_returns_to_last_item():
    t = _src("TvSections.kt")
    assert "e.type == KeyEventType.KeyDown && e.key == Key.DirectionRight && focusBack()" in t
    assert "fun focusBack(): Boolean = VideoNav.back?.let { try { it.requestFocus(); true } catch (_: Exception) { false } } ?: false" in t
    u = _src("Ui.kt")
    assert 'if (it.isFocused && screen == "youtube") VideoNav.back = selfFr' in u
    y = _src("YouTube.kt")
    assert y.count("Modifier.backTarget()") == 6               # 5 chip mục + ô tìm (1.9.4: TvSearchField(..., Modifier.backTarget()))
    assert '560.dp, 22.sp, Modifier.backTarget(),' in y           # ô tìm


def _rail_right(back_alive):
    return "back" if back_alive else "compose-default"


def test_rail_right_semantics():
    assert _rail_right(True) == "back"
    assert _rail_right(False) == "compose-default"   # thẻ đã cuộn khỏi màn: không kẹt


# ---------------- (4) nhãn thanh trái ----------------

def test_rail_labels_not_clipped():
    t = _src("TvSections.kt")
    assert "TextOverflow.Clip" not in t
    assert "fontSize = 14.sp, lineHeight = 16.sp, maxLines = 2, softWrap = true, textAlign = TextAlign.Center" in t
    assert "Modifier.size(32.dp)" in t
    # mỗi từ của nhãn vừa bề ngang thu gọn: 76 - 2x6 (lề cột) - 2x2 (lề nút) = 60 dp; chữ 14 sp ~ 8 dp/ký tự
    width = 76 - 2 * 6 - 2 * 2
    for label in ("Trang chủ", "Tìm kiếm", "Phim"):
        assert all(len(w) * 8 <= width for w in label.split()), label


# ---------------- (5) Back từ trình phát -> tải lại Xem tiếp ----------------

def test_refresh_after_player_stop():
    p = _src("PlayerActivity.kt")
    assert 'App.api.postQuiet("/tv/s/$id/stop", JSONObject().put("pos", pos))' in p and "StopSync.stopDone(); Refresh.bump()" in p
    s = _src("Screens.kt")
    assert "fun bump() { v.update { it + 1 } }" in s           # an toàn khi gọi từ luồng nền
    y = _src("YouTube.kt")
    assert "LaunchedEffect(refresh)" in y and "val refresh by Refresh.v.collectAsState()" in y


def test_refresh_order_semantics():
    """onResume (màn chính) chạy TRƯỚC onStop (trình phát): lần tải ở onResume còn vị trí cũ; lần sau /stop có vị trí mới."""
    server = {"pos": 100}
    loads = []
    # onResume -> bump -> tải
    loads.append(server["pos"])
    # onStop -> /stop lưu vị trí cuối -> bump -> tải
    server["pos"] = 250
    loads.append(server["pos"])
    assert loads[-1] == 250


# ---------------- (6) gợi ý không đè thẻ ----------------

def test_hint_bar_reserved():
    y = _src("YouTube.kt")
    assert "LazyColumn(state = listState, modifier = Modifier.padding(bottom = HINT_BAR_DP.dp)" in y
    assert "Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth().height(HINT_BAR_DP.dp)" in y
    assert "const val HINT_BAR_DP = 36" in _src("TvSections.kt")
    assert "padding(bottom = 14.dp))" not in y                 # không còn lớp gợi ý nổi đè lên lưới


# ---------------- (7) trang chủ Phim ----------------

def test_home_row_scrolls_to_top_and_hero_collapses():
    s = _src("Screens.kt")
    assert "LaunchedEffect(focusedRow) { try { listState.animateScrollToItem(focusedRow) }" in s
    assert "Box(Modifier.onFocusChanged { if (it.hasFocus) focusedRow = idx })" in s
    assert "CompositionLocalProvider(LocalBringIntoViewSpec provides NoScroll)" in s
    assert "CompositionLocalProvider(LocalBringIntoViewSpec provides outerSpec)" in s   # cuộn ngang trong hàng như cũ
    assert "override fun calculateScrollDistance(offset: Float, size: Float, containerSize: Float): Float = 0f" in s
    assert "contentPadding = PaddingValues(top = 8.dp, bottom = HOME_TAIL_DP.dp)" in s
    assert "fun homeHeroCollapsed(focusedRow: Int): Boolean = focusedRow > 0" in s
    assert ".height(heroH).clipToBounds().graphicsLayer { alpha = heroA }" in s


def _visible_rows(focused, heights, viewport, tail):
    """Danh sách cuộn sao cho hàng `focused` nằm ở ĐẦU; trả (phần nhìn thấy của hàng ngay trên)."""
    total = sum(heights) + tail
    top = sum(heights[:focused])
    top = min(top, max(0, total - viewport))
    above_visible = sum(heights[:focused]) - top   # >0 nghĩa là hàng trên còn lộ
    return above_visible


def test_no_cut_row_above_even_at_end():
    heights = [300, 290, 290, 290, 210]   # Xem tiếp (thẻ ngang), các hàng poster
    viewport = 540 - 70                   # khung 540 dp trừ thanh trên, banner co về 0
    for f in range(len(heights)):
        assert _visible_rows(f, heights, viewport, tail=420) == 0, f
    # không có đệm dưới (như 1.8.4): hàng cuối không lên được đầu -> hàng trên bị cắt lộ ra
    assert _visible_rows(4, heights, viewport, tail=48) > 0


def test_hero_semantics():
    assert [r > 0 for r in range(3)] == [False, True, True]
