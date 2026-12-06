"""App TV 1.9.2 (versionCode 48) – sửa sau lần thử 1.9.1 trên XGIMI (06/12/2026).

(1) B8: Back từ trình phát -> Xem tiếp tải lại SAU khi /stop trả về (+1 lần sau 1,5 s), không tải cùng lúc với /stop;
(2) B1: mở app không khôi phục trạng thái phiên trước; con trỏ ở thẻ đầu; chó canh 4 s;
(3) gợi ý "Giữ OK: Xem sau · Mở kênh"; (4) B6: hàng cuối không bị dải chân che;
(5) thanh trái thêm "Xem sau" và "Đã xem"; (6) C4 (giữ OK ≥ 3 s) để thử sau – cổng tự mở sau 15 s.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def test_version_192():
    g = (ROOT / "android-tv/app/build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r"versionCode = (4[89]|[5-9][0-9])\b", g)   # 1.9.2 (48); 1.9.3 (49) – test_tv_193


# ---------------- (1) B8 ----------------

def test_b8_source_order():
    s = _src("StopSync.kt")
    assert "const val AFTER_MS = 1500L" in s and "const val FALLBACK_MS = 5000L" in s
    assert "fun reloadOnResume(now: Long): Boolean = !pending || now - since > FALLBACK_MS" in s
    p = _src("PlayerActivity.kt")
    # luồng /stop: gửi /stop (chờ trả về) -> tải lại -> 1,5 s -> tải lại lần nữa
    i_stop = p.index('App.api.postQuiet("/tv/s/$id/stop"')
    i_done = p.index("StopSync.stopDone(); Refresh.bump()", i_stop)
    i_after = p.index("Thread.sleep(StopSync.AFTER_MS); Refresh.bump()", i_done)
    assert i_stop < i_done < i_after
    assert "if (isFinishing) StopSync.playerLeaving(android.os.SystemClock.elapsedRealtime())" in p
    assert "if (!releasePlayer(sendStop = true)) { StopSync.stopDone(); Refresh.bump() }" in p
    m = _src("MainActivity.kt")
    assert "if (StopSync.reloadOnResume(android.os.SystemClock.elapsedRealtime())) Refresh.bump()" in m
    assert "if (StopSync.pending) { StopSync.stopDone(); Refresh.bump() }" in m


class Sim:
    """Mô phỏng thứ tự Android + máy chủ: ghi lại vị trí mà mỗi lần /api/home đọc được."""
    def __init__(self, server_save_delay=0.0):
        self.pending, self.since = False, 0.0
        self.pos = 100            # vị trí đang lưu trên máy chủ
        self.reads = []           # (thời điểm, vị trí đọc được)
        self.saved_at = None
        self.delay = server_save_delay

    def home(self, t):
        self.reads.append((t, 250 if (self.saved_at is not None and t >= self.saved_at) else self.pos))

    def run(self, has_player=True, stop_rtt=0.3):
        t = 0.0
        # Player.onPause (isFinishing)
        self.pending, self.since = True, t
        # Main.onResume
        t += 0.05
        if (not self.pending) or (t - self.since > 5.0):
            self.home(t)
        else:
            self.fallback = t + 5.0
        # Player.onStop -> /stop
        t += 0.05
        if has_player:
            done = t + stop_rtt
            self.saved_at = done - 0.01 + self.delay      # máy chủ lưu khi xử lý /stop (có thể chậm thêm)
            self.pending = False
            self.home(done)                               # tải lại khi /stop TRẢ VỀ
            self.home(done + 1.5)                         # thêm một lần sau 1,5 s
        else:
            self.pending = False
            self.home(t)
        return self.reads


def test_b8_reload_after_stop_sees_new_position():
    r = Sim().run()
    assert r and r[0][1] == 250                       # lần tải đầu tiên đã có vị trí mới
    assert all(t > 0.05 for t, _ in r)               # không tải lúc onResume (trùng /stop)


def test_b8_slow_server_save_caught_by_second_reload():
    r = Sim(server_save_delay=1.0).run()
    assert r[-1][1] == 250                            # lần tải sau 1,5 s bắt kịp máy chủ lưu chậm


def test_b8_old_behaviour_repro():
    """1.9.1: tải lúc onResume (trước /stop) -> vị trí cũ."""
    s = Sim()
    s.home(0.05)
    assert s.reads[0][1] == 100


def test_b8_no_player_still_reloads():
    r = Sim().run(has_player=False)
    assert len(r) == 1


def reload_on_resume(pending, since, now):
    return (not pending) or now - since > 5000


def test_b8_resume_semantics():
    assert reload_on_resume(False, 0, 10) is True     # quay về từ app khác: tải ngay như cũ
    assert reload_on_resume(True, 0, 50) is False     # vừa thoát trình phát: chờ /stop
    assert reload_on_resume(True, 0, 6000) is True    # kẹt cờ: dự phòng


# ---------------- (2) B1 ----------------

def test_b1_no_state_restore_and_focus_first():
    m = _src("MainActivity.kt")
    assert "super.onCreate(null)" in m and "super.onCreate(savedInstanceState)" not in m
    assert "KeyGate.lastUserKey = event.eventTime" in m
    y = _src("YouTube.kt")
    assert "kotlinx.coroutines.withTimeoutOrNull(15_000)" in y
    assert "repeat(FOCUS_TRIES) {" in y and "if (cardFocused) return" in y
    assert "const val FOCUS_WATCHDOG_MS = 4000L" in y
    assert "if (focusWatchdog(cardFocused, KeyGate.lastUserKey, openedAt)) focusFirst()" in y
    assert "fun focusWatchdog(cardFocused: Boolean, lastUserKey: Long, openedAt: Long): Boolean = !cardFocused && lastUserKey < openedAt" in y
    # lệnh thanh trái cũ không chạy lại khi màn Video tạo lại
    assert "takeSignal(searchSignal, VideoNav.searchHandled)" in y and "takeSignal(homeSignal, VideoNav.homeHandled)" in y


def watchdog(card_focused, last_key, opened):
    return (not card_focused) and last_key < opened


def test_b1_watchdog_semantics():
    assert watchdog(False, 0, 1000) is True          # chưa thẻ nào, chưa bấm phím -> đặt con trỏ
    assert watchdog(True, 0, 1000) is False          # đã có thẻ
    assert watchdog(False, 3000, 1000) is False      # người xem đã bấm phím (vd. ◀ vào thanh trái) -> không giành


def test_b1_signal_semantics():
    taken = lambda v, h: v > h
    assert taken(1, 0) and not taken(1, 1) and not taken(0, 0)


# ---------------- (3) gợi ý ----------------

def test_hint_text():
    t = _src("TvSections.kt")
    assert 'const val HINT = "Giữ OK: Xem sau · Mở kênh"' in t
    assert "Menu /" not in t.split("const val HINT")[1].splitlines()[0]
    # phím Menu/⏯ vẫn mở bảng (không hại)
    assert "KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE" in _src("MenuKeys.kt")


# ---------------- (4) B6 ----------------

def test_b6_bottom_row_visible():
    y = _src("YouTube.kt")
    assert "const val BOTTOM_PAD_DP = 96" in y and "bottom = BOTTOM_PAD_DP.dp" in y
    u = _src("Ui.kt")
    assert "Modifier.bringIntoViewRequester(biv)" in u
    assert "if (it.isFocused && big) bivScope.launch" in u
    # đệm dưới đủ cho dòng tên 2 dòng (26 sp) + "kênh · thời gian" (16 sp) + khoảng cách
    assert 96 >= 2 * 26 + 20 + 8 + 10


# ---------------- (5) Xem sau / Đã xem ----------------

def test_later_and_watched_in_rail():
    t = _src("TvSections.kt")
    assert 'RailItem(Icons.Default.Star, "Xem sau", open, selected = mode == MODE_LATER) { VideoNav.mode.value = MODE_LATER }' in t
    assert 'RailItem(Icons.Default.CheckCircle, "Đã xem", open, selected = mode == MODE_WATCHED) { VideoNav.mode.value = MODE_WATCHED }' in t
    assert "MODE_LATER, MODE_WATCHED -> VideoListScreen(mode, nav, playLib)" in t
    # Phim vẫn ở thanh trái, sau cùng
    assert t.index('"Đã xem"') < t.index('RailItem(Icons.Default.ArrowBack, "Phim"')


def test_later_screen_behaviour():
    v = _src("VideoLists.kt")
    assert 'App.api.get("/api/watchlist")' in v and 'App.api.get("/api/history")' in v
    assert 'const val LATER_EMPTY = "Chưa có video nào. Giữ OK trên video để thêm vào Xem sau"' in v
    # OK phát luôn; giữ OK mở bảng; đóng bảng ở Xem sau -> tải lại danh sách
    assert "YtQueue.cards(a, idx, title); playLib(c.id, null, null, c.name)" in v
    assert "({ _: Card, fr: FocusRequester -> menu = MenuReq(c, open, fr) })" in v
    assert "if (later) reload++" in v
    assert "left = if (ci == 0) rail else null" in v
    # bảng có "Bỏ khỏi Xem sau" khi thẻ đã trong Xem sau, và "Mở kênh"
    t = _src("TvSections.kt")
    assert '"✓  Bỏ khỏi Xem sau" else "+  Thêm vào Xem sau"' in t and '"Mở kênh: $ch"' in t
    assert "YtLater.load()" in v


def test_back_from_later_goes_home():
    t = _src("TvSections.kt")
    assert 'fun backAction(mode: String, railFocused: Boolean): String = when {' in t
    assert '"home" -> { VideoNav.mode.value = MODE_HOME;' in t
    assert "VideoNav.mode.value = MODE_HOME; home()" in _src("MainActivity.kt")   # đổi mục -> lần sau vào Trang chủ Video


def back_action(mode, rail):
    if mode != "home":
        return "home"
    return "ask" if rail else "rail"


def test_back_semantics_192():
    assert back_action("later", False) == "home"
    assert back_action("watched", True) == "home"
    assert back_action("home", False) == "rail"
    assert back_action("home", True) == "ask"


def later(cards):
    return [c for c in cards if c.get("yt") or c.get("wide")]


def watched(items):
    out, seen = [], set()
    for j in items:
        if not (j.get("yt") or j.get("wide")) or j["id"] in seen:
            continue
        seen.add(j["id"])
        dur, pos = j.get("duration", 0), j.get("position", 0)
        out.append((j["id"], 100 if j.get("finished") else (int(100 * pos / dur) if dur else None)))
    return out


def test_later_watched_semantics():
    assert [c["id"] for c in later([{"id": "m"}, {"id": "v", "yt": "x"}, {"id": "s", "wide": True}])] == ["v", "s"]
    hist = [{"id": "v", "yt": "x", "position": 30, "duration": 60}, {"id": "v", "yt": "x", "finished": True},
            {"id": "m"}, {"id": "w", "yt": "y", "finished": True}]
    assert watched(hist) == [("v", 50), ("w", 100)]   # mới nhất trước, mỗi video một lần, bỏ phim


# ---------------- (6) C4 ----------------

def test_c4_gate_self_release_documented():
    s = _src("MenuKeys.kt")
    assert "MAX_HOLD_MS = 15_000L" in s
