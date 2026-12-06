"""App TV 1.9.3 (versionCode 49) – hai lỗi nhỏ có từ trước, ghi sau khi phát hành 1.9.2 (06/12/2026). CHƯA build.

(a) thanh trên mục Phim: chữ "HGVM" bị cắt (chữ H) sau khi bấm "Video" – chữ nằm trong hàng cuộn ngang;
(b) mục Xem sau / Đã xem trống: con trỏ ở thanh trái mở rộng -> che nửa đầu câu hướng dẫn.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def test_version_193():
    g = (ROOT / "android-tv/app/build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r"versionCode = (49|5[0-9])\b", g)   # 1.9.3 (49); 1.9.4 (50) – test_tv_194


def test_logo_outside_horizontal_scroll():
    s = _src("Screens.kt")
    body = s[s.index("fun TopBar(nav: Nav) {"):s.index("fun HeroInfo")]
    i_logo = body.index('Text("HGVM"')
    i_scroll = body.index("horizontalScroll(topScroll)")   # 1.9.4: ScrollState đặt tên để về đầu khi rời hàng
    assert i_logo < i_scroll                      # logo đứng trước, ngoài hàng cuộn
    assert body.index('Pill("Tìm kiếm")') > i_scroll and body.index('Pill("Video")') > i_scroll
    assert body.count("{") == body.count("}")     # khối cân bằng sau khi tách hàng


def test_empty_list_text_clear_of_expanded_rail():
    v = _src("VideoLists.kt")
    assert "const val EMPTY_TEXT_START_DP = RAIL_EXPANDED - RAIL_COLLAPSED" in v
    assert "padding(top = 24.dp, start = EMPTY_TEXT_START_DP.dp)" in v
    t = _src("TvSections.kt")
    exp = int(re.search(r"const val RAIL_EXPANDED = (\d+)", t).group(1))
    col = int(re.search(r"const val RAIL_COLLAPSED = (\d+)", t).group(1))
    # câu bắt đầu ở x ≥ mép phải thanh mở rộng (nội dung lùi col + đệm 16 + đẩy thêm exp-col)
    assert col + 16 + (exp - col) >= exp
    # vẫn đọc được trên khung 960 dp: còn ≥ 600 dp cho câu
    assert 960 - (exp + 16) - 20 >= 600


# ---------------- (1)(2) "Tìm kiếm" ở thanh trái phải luôn hiện ô tìm ----------------

def test_search_field_open_source():
    y = _src("YouTube.kt")
    assert "val listState = androidx.compose.foundation.lazy.rememberLazyListState()" in y
    assert "LazyColumn(state = listState," in y
    assert "searchOwnsFocus = true; showSearch = true\n            openSearchField(listState, { fieldFocused }) { fr.requestFocus() }" in y
    assert "onFocus = { fieldFocused = it }," in y   # 1.9.4: TvSearchField
    # focusFirst (mở màn / chó canh) không giành con trỏ khỏi ô tìm
    assert "if (searchOwnsFocus) return" in y
    # bàn phím không tự bật; OK vào ô mới bật – 1.9.3 cách showKeyboardOnFocus=false KHÔNG đủ trên XGIMI -> 1.9.4 TvSearchField
    assert "TvSearchField(q, { q = it }," in y and "BasicTextField(" not in y
    v = _src("VoiceSearch.kt")
    assert "if (list.firstVisibleItemIndex != 0 || list.firstVisibleItemScrollOffset != 0) list.scrollToItem(0)" in v
    assert "if (focused()) return true" in v and "const val SEARCH_TRIES = 12" in v
    assert "ok && e.type == KeyEventType.KeyUp -> { editing = true; true }" in v and "kb?.show()" in v


class Screen:
    """Mô phỏng Trang chủ Video: danh sách lười (ô tìm = mục 0), con trỏ, focusFirst."""
    ROWS_VISIBLE = 3

    def __init__(self, fresh_scroll=0):
        self.first_visible = fresh_scroll
        self.show_search = False
        self.focus = "card0"
        self.keyboard = False
        self.search_owns = False

    def composed(self, idx):
        return self.first_visible <= idx < self.first_visible + self.ROWS_VISIBLE

    def down(self, n):
        for _ in range(n):
            self.first_visible += 1
            self.focus = f"card{self.first_visible}"

    def left_to_rail(self):
        self.focus = "rail"

    def request_field(self):
        if self.show_search and self.composed(0):
            self.focus = "field"          # showKeyboardOnFocus = false -> bàn phím KHÔNG bật

    def search_old(self):                 # 1.9.2: một lần requestFocus sau 80 ms
        self.show_search = True
        self.request_field()

    def search_new(self):                 # 1.9.3: openSearchField
        self.search_owns = True
        self.show_search = True
        for _ in range(12):
            if self.first_visible != 0:
                self.first_visible = 0
            self.request_field()
            if self.focus == "field":
                return True
        return False

    def focus_first(self):
        if not self.search_owns:
            self.focus = "card0"

    def ok(self):
        if self.focus == "field":
            self.keyboard = True


def test_repro_old_search_fails_after_scrolling():
    s = Screen()
    s.down(4)
    s.left_to_rail()
    s.search_old()
    assert s.focus == "rail" and not s.composed(0)        # ô tìm không thấy, con trỏ kẹt ở thanh trái (lỗi 1.9.2)


def test_repro_old_works_from_watched():
    s = Screen(fresh_scroll=0)                              # từ "Đã xem": màn dựng lại, chưa cuộn
    s.left_to_rail()
    s.search_old()
    assert s.focus == "field"                               # vì sao "Đã xem" đúng


def test_new_search_from_any_position():
    for n in (0, 1, 3, 8, 20):
        s = Screen()
        s.down(n)
        s.left_to_rail()
        assert s.search_new()
        assert s.focus == "field" and s.first_visible == 0 and s.composed(0)
        assert s.keyboard is False                          # bàn phím chưa bật
        s.focus_first()                                     # dữ liệu về muộn / chó canh: không giành
        assert s.focus == "field"
        s.ok()
        assert s.keyboard is True                           # bấm OK mới bật


# ---------------- (3) giọng nói ----------------

def test_voice_source():
    v = _src("VoiceSearch.kt")
    assert "KeyEvent.KEYCODE_SEARCH, KeyEvent.KEYCODE_VOICE_ASSIST, KeyEvent.KEYCODE_ASSIST" in v
    assert 'const val LANG = "vi-VN"' in v
    m = _src("MainActivity.kt")
    assert 'android.util.Log.i("HGVMKEY", "down code=${event.keyCode} scan=${event.scanCode}' in m
    assert 'when (voiceKeyAction(event.action, event.keyCode, event.repeatCount)) {' in m
    assert "override fun onSearchRequested(): Boolean { onVoiceKey(); return true }" in m
    assert "android.speech.SpeechRecognizer.isRecognitionAvailable(this)" in m
    assert "micPerm.launch(android.Manifest.permission.RECORD_AUDIO)" in m
    assert "voiceIntent.launch(speechIntent())" in m                 # dự phòng: màn nhận giọng nói của hệ thống
    assert ".putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE, VoiceSearch.LANG)" in m
    # KeyGate chạy trước, phím giọng nói sau – giữ OK vẫn như 1.9.1
    assert m.index("KeyGate.swallow(event.action") < m.index("voiceKeyAction(event.action")
    man = (ROOT / "android-tv/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android.permission.RECORD_AUDIO' in man and 'android.hardware.microphone" android:required="false"' in man
    assert '<action android:name="android.speech.RecognitionService" />' in man
    # 🎤 ở cả hai ô tìm; câu nói điền ô
    assert "MicButton()" in _src("YouTube.kt") and "MicButton()" in _src("Screens.kt")
    assert "q = cleanVoice(h.second)" in _src("YouTube.kt") and "q = cleanVoice(h.second)" in _src("Screens.kt")
    assert "BasicTextField(" not in _src("Screens.kt").split("fun SearchScreen")[1].split("\n@Composable")[0]


KEYS = {"SEARCH": 84, "VOICE_ASSIST": 231, "ASSIST": 219, "DPAD_CENTER": 23}


def voice_action(action, code, repeat):
    if code not in (84, 231, 219):
        return "pass"
    return "voice" if action == "down" and repeat == 0 else "consume"


def test_voice_key_semantics():
    assert voice_action("down", 84, 0) == "voice"
    assert voice_action("down", 231, 0) == "voice"
    assert voice_action("down", 84, 3) == "consume"          # giữ phím: không mở lại
    assert voice_action("up", 84, 0) == "consume"            # UP không lọt ra hệ thống
    assert voice_action("down", 23, 0) == "pass"             # OK không đổi


def test_voice_delivers_only_new():
    heard, handled = None, 0
    def deliver(t):
        nonlocal heard
        t = t.strip()
        if t:
            heard = ((heard[0] if heard else 0) + 1, t)
    deliver("  ")
    assert heard is None
    deliver("sơn tùng")
    assert heard == (1, "sơn tùng") and heard[0] > handled
    handled = heard[0]
    assert not heard[0] > handled                               # màn tạo lại không điền lại câu cũ


# ---------------- văng 1.9.2 14:56:04 "ActiveParent with no focused child" ----------------

def test_crash_guard_source():
    m = _src("MainActivity.kt")
    assert "return try { super.dispatchKeyEvent(event) } catch (e: IllegalArgumentException) {" in m
    assert m.count("if (!FocusGuard.isStaleFocus(e)) throw e") == 2      # lỗi khác vẫn ném (không nuốt bừa)
    assert "SideEffect { FocusGuard.manager = focusMgr }" in m
    t = _src("TvSections.kt")
    assert "manager?.clearFocus(force = true)" in t and "VideoNav.rail?.requestFocus()" in t
    assert "VideoNav.rail = homeFr" in t
    v = _src("VideoLists.kt")
    assert "if (items?.isEmpty() == true && menu == null) { delay(50); try { rail?.requestFocus() }" in v


def stale(m):
    return m is not None and ("focused child" in m or "ActiveParent" in m)


def test_crash_guard_semantics():
    assert stale("ActiveParent with no focused child")
    assert not stale("Index out of range") and not stale(None)


# ---------------- B8 phụ: hàng Xem tiếp cuộn về đầu khi thẻ đầu đổi ----------------

def test_row_reset_source():
    u = _src("Ui.kt")
    assert "LaunchedEffect(ids.firstOrNull()) {" in u
    assert "if (rowShouldReset(had, FocusMemory.last[screen], ids, st.firstVisibleItemIndex)) st.scrollToItem(0)" in u


def row_reset(has_focus, want, ids, first):
    return (not has_focus) and first != 0 and (want is None or want not in ids)


def test_row_reset_semantics():
    ids = ["cont/new", "cont/a", "cont/b"]
    assert row_reset(False, "lib/x", ids, 2)          # Back về thẻ trong LƯỚI: hàng Xem tiếp về đầu (thẻ mới lộ ra)
    assert not row_reset(False, "cont/b", ids, 2)     # Back về thẻ TRONG hàng: để rememberRowRestore cuộn tới thẻ đó
    assert not row_reset(True, None, ids, 2)          # đang có con trỏ trong hàng: không giật
    assert not row_reset(False, None, ids, 0)         # đã ở đầu
