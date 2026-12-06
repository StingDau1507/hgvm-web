"""App TV 1.9.4 (versionCode 50) – sửa theo báo cáo thử 1.9.3 trên XGIMI (~/hgvm-ha/tv-test/report-1.9.3.md, 06/12/2026).

(1) nút micro điều khiển bị hệ thống giữ -> đăng ký vào TÌM KIẾM CHUNG (searchable + nguồn gợi ý, chỉ quyền GLOBAL_SEARCH đọc);
(2) bộ gõ vẫn tự bật (showKeyboardOnFocus=false không đủ) -> ô 2 trạng thái TvSearchField; (3) ◀/▶ ra khỏi ô tìm;
(4) bỏ "phim/tìm/mở/xem…" đầu câu nói; (5) giữ OK ở thẻ kết quả tìm mở bảng; (6) hàng nút trên Phim về đầu khi rời;
(7) sau khi nói đặt lại con trỏ; thêm: OK "Cho phép" không lọt xuống phát nhầm.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"
MAN = ROOT / "android-tv/app/src/main/AndroidManifest.xml"


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def test_version_194():
    g = (ROOT / "android-tv/app/build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r"versionCode = (5[0-9])\b", g)   # 1.9.4 (50); 1.9.5 (51) – test_tv_195


# ---------------- (2)(3) ô tìm 2 trạng thái ----------------

def test_two_state_field_source():
    v = _src("VoiceSearch.kt")
    assert "fun TvSearchField(" in v
    # thường: Box focusable (không phải ô nhập) – không có bộ gõ, D-pad đi qua
    i_box = v.index("if (!editing) {")
    i_edit = v.index("} else {", i_box)
    plain = v[i_box:i_edit]
    assert ".focusable()" in plain and "BasicTextField" not in plain
    assert "ok && e.type == KeyEventType.KeyUp -> { editing = true; true }" in plain
    assert "ok && e.type == KeyEventType.KeyDown -> true" in plain   # DOWN của OK không lọt ra (UP mới chuyển trạng thái)
    edit = v[i_edit:]
    assert "BasicTextField(" in edit
    assert "Key.DirectionDown -> { leave(false); if (!onDown()) back = true; true }" in edit
    assert "Key.DirectionUp -> { leave(true); true }" in edit
    assert "onSearch = { leave(false); if (!onSubmit()) back = true }" in edit
    assert "if (it.isFocused) editHad = true else if (editHad) leave(false)" in edit
    assert "BackHandler(enabled = editing) { leave(true) }" in v
    assert "delay(30); try { editFr.requestFocus() } catch (_: Exception) {}; delay(60); kb?.show()" in v   # 1.9.5: + theo dõi bàn phím
    assert "TvSearchField(q, { q = it }, \"🔍  Tìm video, bài hát, ca sĩ\", fr, 560.dp, 22.sp" in _src("YouTube.kt")
    assert "TvSearchField(q, { q = it }, \"Tên phim (tiếng Việt hoặc tiếng Anh)…\", fr, 520.dp, 20.sp" in _src("Screens.kt")


class Field:
    """Mô phỏng TvSearchField: trạng thái, bộ gõ, con trỏ."""
    def __init__(self, results=True):
        self.editing, self.kb, self.focus, self.results = False, False, "field", results

    def key(self, k, typ="down"):
        if not self.editing:
            if k == "ok":
                if typ == "up":
                    self.editing, self.kb = True, True     # bộ gõ CHỈ bật ở đây
                return
            if typ != "down":
                return
            if k == "down":
                self.focus = "result" if self.results else "below"
            elif k in ("left",):
                self.focus = "rail"                         # ô thường: D-pad đi qua như mọi nút
            elif k == "right":
                self.focus = "mic"
            elif k == "up":
                self.focus = "above"
            return
        if typ != "down":
            return
        if k == "down":
            self.editing = self.kb = False
            self.focus = "result" if self.results else "field"
        elif k == "up" or k == "back":
            self.editing = self.kb = False
            self.focus = "field"
        elif k in ("left", "right"):
            pass                                            # trong lúc nhập: dời con trỏ chữ

    def search(self):
        self.editing = self.kb = False
        self.focus = "result" if self.results else "field"


def test_field_focus_no_keyboard():
    f = Field()
    assert f.kb is False and f.focus == "field"             # nhận con trỏ (mở màn / chọn Tìm kiếm): KHÔNG bộ gõ


def test_field_left_right_leave():
    f = Field(); f.key("left"); assert f.focus == "rail"
    f = Field(); f.key("right"); assert f.focus == "mic"     # tới nút 🎤 không phải đi vòng qua lưới


def test_field_ok_edit_then_search():
    f = Field()
    f.key("ok", "down"); assert f.kb is False
    f.key("ok", "up"); assert f.editing and f.kb
    f.search(); assert not f.kb and f.focus == "result"


def test_field_back_and_up_return_to_field():
    for k in ("back", "up"):
        f = Field(); f.key("ok", "down"); f.key("ok", "up"); f.key(k)
        assert not f.editing and not f.kb and f.focus == "field"


def test_field_down_without_results_stays():
    f = Field(results=False); f.key("ok", "down"); f.key("ok", "up"); f.key("down")
    assert not f.kb and f.focus == "field"


# ---------------- (4) làm sạch câu nói ----------------

LEAD = ["tìm kiếm", "tìm giúp", "tìm cho tôi", "tìm", "cho tôi xem", "cho xem", "mở", "xem", "phát", "bật", "phim"]


def clean(t):
    s = t.strip()
    changed = True
    while changed:
        changed = False
        for w in LEAD:
            if len(s) > len(w) and s.lower().startswith(w + " "):
                s = s[len(w):].strip(); changed = True; break
    return s


def test_clean_voice_source_matches():
    v = _src("VoiceSearch.kt")
    for w in LEAD:
        assert f'"{w}"' in v
    assert "q = cleanVoice(h.second)" in _src("YouTube.kt") and "q = cleanVoice(h.second)" in _src("Screens.kt")


def test_clean_voice_semantics():
    assert clean("phim Mai") == "Mai"
    assert clean("Phim Mai") == "Mai"
    assert clean("tìm phim Mai") == "Mai"
    assert clean("mở phim Lật Mặt 7") == "Lật Mặt 7"
    assert clean("karaoke Hà Anh Tuấn") == "karaoke Hà Anh Tuấn"
    assert clean("Sơn Tùng") == "Sơn Tùng"
    assert clean("phim") == "phim"                           # chỉ một từ: giữ nguyên
    assert clean("phimmai") == "phimmai"                     # không cắt giữa từ
    assert clean("xem Phim Hay") == "Hay"


# ---------------- (5) giữ OK ở thẻ kết quả tìm ----------------

def test_lib_row_has_menu():
    y = _src("YouTube.kt")
    i = y.index('Text("Đã lưu trên web"')
    blk = y[i:i + 1400]
    assert "onMenu = if (c.yt != null) ({ _: Card, fr2: FocusRequester -> menu = MenuReq(c, open, fr2) }) else null" in blk
    assert "onFocusChange = ::videoFocus" in blk


# ---------------- (6) hàng nút trên mục Phim ----------------

def test_topbar_resets_scroll():
    s = _src("Screens.kt")
    assert "LaunchedEffect(topHad) { if (!topHad && topScroll.value != 0) topScroll.scrollTo(0) }" in s
    assert "Row(Modifier.onFocusChanged { topHad = it.hasFocus }.horizontalScroll(topScroll)" in s


# ---------------- (7) con trỏ sau khi nói; OK "Cho phép" ----------------

def test_focus_after_voice_and_permission_ok_mute():
    assert "openSearchField(listState, { fieldFocused }) { fr.requestFocus() }   // 1.9.4" in _src("YouTube.kt")
    assert "delay(60); try { fr.requestFocus() } catch (_: Exception) {}   // 1.9.4" in _src("Screens.kt")
    m = _src("MainActivity.kt")
    assert "KeyGate.muteOkUntil = android.os.SystemClock.uptimeMillis() + 800" in m
    k = _src("MenuKeys.kt")
    assert "if (now < muteOkUntil && keyCode in MenuKeys.OK_KEYS) return true" in k


def test_ok_mute_semantics():
    def swallow(now, until, key):
        return now < until and key in (23, 66, 160)
    assert swallow(100, 800, 23) and not swallow(900, 800, 23) and not swallow(100, 800, 20)


# ---------------- (1) tìm kiếm chung ----------------

def test_global_search_manifest():
    m = MAN.read_text(encoding="utf-8")
    assert '<action android:name="android.intent.action.SEARCH" />' in m
    assert '<data android:scheme="hgvm" android:host="open" />' in m
    assert '<meta-data android:name="android.app.searchable" android:resource="@xml/searchable" />' in m
    # chỉ hệ thống (GLOBAL_SEARCH) đọc được nguồn gợi ý – app khác không dùng được token người xem
    assert re.search(r'android:name="\.SearchProvider"[^>]*android:readPermission="android\.permission\.GLOBAL_SEARCH"', m)
    assert 'android:launchMode="singleTop"' in m                  # không đóng trình phát khi mở lại từ màn chính
    x = (ROOT / "android-tv/app/src/main/res/xml/searchable.xml").read_text(encoding="utf-8")
    assert 'android:includeInGlobalSearch="true"' in x and 'android:searchSuggestAuthority="vn.hgvm.tv.search"' in x
    assert 'android:searchSuggestIntentData="hgvm://open"' in x


def test_global_search_code():
    p = _src("SearchProvider.kt")
    assert "if (!App.api.signedIn.value) return c" in p
    assert "kotlinx.coroutines.withTimeout(4000)" in p
    assert "items.filter { !it.external }.take(10)" in p
    m = _src("MainActivity.kt")
    assert "override fun onNewIntent(intent: Intent)" in m and "handleSearchIntent(intent)" in m
    assert "if (k == \"y\") play(id, null, null, label) else nav.go(Screen.Detail(id))" in m


def parse_open(d):
    if d is None or not d.startswith("hgvm://open/"):
        return None
    rest = d[len("hgvm://open/"):]
    k, _, i = rest.partition("/")
    return (k, i) if k in ("t", "y") and i and "/" not in i else None


def test_parse_open_semantics():
    assert parse_open("hgvm://open/t/m_S2RCUShhoC") == ("t", "m_S2RCUShhoC")
    assert parse_open("hgvm://open/y/abc") == ("y", "abc")
    assert parse_open("hgvm://open/x/abc") is None
    assert parse_open("hgvm://open/t/") is None
    assert parse_open("hgvm://open/t/a/b") is None
    assert parse_open("http://evil/open/t/a") is None
