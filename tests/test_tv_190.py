"""App TV 1.9.0 (versionCode 46): T1+T2 (mục Video chữ lớn, lưới 3 cột, Xem tiếp, thanh trái, Back) + M2 (.244 trước .243,
token theo origin). Kiểm tĩnh mã Kotlin + mô phỏng lại các quy tắc bằng Python (không có bộ build Android trên .178)."""
import pathlib
import re
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"
GRADLE = ROOT / "android-tv/app/build.gradle.kts"
HOMES = ["http://192.168.88.244:8092", "http://192.168.88.243:8092"]
OLD_DEFAULT = "http://192.168.88.243:8092"
TUNNEL = "http://127.0.0.1:18092"


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def _code(t):
    """Bỏ dòng chú thích (chỉ xét chữ hiển thị trong mã)."""
    return "\n".join(l for l in t.splitlines() if not l.strip().startswith(("*", "/**", "//")))


# ---------------- phiên bản ----------------

def test_version_190():
    g = GRADLE.read_text(encoding="utf-8")
    assert re.search(r"versionCode = (4[6-9]|[5-9][0-9])\b", g)   # 1.9.0 (46); 1.9.1 (47) – test_tv_191
    # địa chỉ mặc định khi build giữ .243 (bản 1.8.4 trở về trước, tới được từ mạng IoT)
    assert '"http://192.168.88.243:8092"' in g


# ---------------- M2: .244 trước .243, rơi về .243 ----------------

def test_homes_order_244_first():
    s = _src("Homes.kt")
    m = re.search(r'val HOMES = listOf\(([^)]*)\)', s)
    assert m and re.findall(r'"([^"]+)"', m.group(1)) == HOMES
    # trước khi thăm dò xong dùng .243 (địa chỉ cũ, chắc chắn tới được từ IoT)
    assert "var home: String = HOMES.last()" in s


def test_pick_probes_all_in_parallel_and_keeps_order():
    s = _src("Homes.kt")
    assert "HOMES.map { h ->" in s and "async(Dispatchers.IO)" in s and '"$h/healthz"' in s
    assert "HOMES.indices.firstOrNull { probes[it].await() }" in s
    # thăm dò có hạn giờ ngắn: .244 không tới được (IoT) không làm TV chờ lâu
    assert "connectTimeout(2, TimeUnit.SECONDS)" in s and "callTimeout(4, TimeUnit.SECONDS)" in s
    # không cái nào trả lời -> giữ địa chỉ cũ
    assert "pick()?.let { home = it }" in s


def _pick(ok):
    """Mô phỏng Homes.pick: ok = {địa chỉ: trả lời 200?}."""
    return next((h for h in HOMES if ok.get(h)), None)


def _refresh(home, ok):
    return _pick(ok) or home


def test_pick_semantics_iot_falls_back_to_243():
    # mạng chính: cả hai trả lời -> .244
    assert _pick({HOMES[0]: True, HOMES[1]: True}) == HOMES[0]
    # TV ở mạng IoT 192.168.40.x chưa có luật tới .244 -> .244 im lặng -> .243
    assert _pick({HOMES[0]: False, HOMES[1]: True}) == HOMES[1]
    # home (.243) tắt, .178 giữ VIP -> .244
    assert _pick({HOMES[0]: True, HOMES[1]: False}) == HOMES[0]
    # không cái nào (mất mạng) -> giữ địa chỉ đang dùng
    assert _pick({}) is None
    assert _refresh(HOMES[1], {}) == HOMES[1]
    assert _refresh(HOMES[1], {HOMES[0]: True}) == HOMES[0]


def test_reprobe_on_network_error():
    api = _src("Api.kt")
    # lỗi mạng tới địa chỉ trong nhà -> thăm dò lại ở nền, ném lại lỗi như cũ
    assert "catch (e: java.io.IOException)" in api and "Homes.kick()" in api and "throw e" in api
    s = _src("Homes.kt")
    assert "REPROBE_MS" in s and "if (now - lastProbe < REPROBE_MS) return" in s
    # mở app ở nhà -> thăm dò ngay
    assert "Homes.refresh()" in _src("App.kt") and "api.autoHome" in _src("App.kt")


def _is_auto(saved):
    s = (saved or "").strip().rstrip("/")
    return s == "" or s in HOMES or s == OLD_DEFAULT


def _base(tunnel, saved, home):
    if tunnel:
        return TUNNEL
    return home if _is_auto(saved) else saved.strip().rstrip("/")


def test_base_semantics():
    s = _src("Api.kt")
    assert "Homes.isAuto(s)) Homes.home else" in s
    assert "if (Tunnel.configured) Tunnel.base()" in s
    # TV đã lưu địa chỉ mặc định cũ (.243) từ 1.8.4 -> vẫn tự chọn (được .244 khi tới được)
    assert _base(False, OLD_DEFAULT, HOMES[0]) == HOMES[0]
    assert _base(False, OLD_DEFAULT + "/", HOMES[0]) == HOMES[0]
    assert _base(False, None, HOMES[1]) == HOMES[1]
    # máy chủ người dùng tự đặt -> dùng đúng địa chỉ đó
    assert _base(False, "http://10.0.0.5:8092", HOMES[0]) == "http://10.0.0.5:8092"
    # đường hầm (TV ở ngoài) -> luôn 127.0.0.1
    assert _base(True, None, HOMES[0]) == TUNNEL


def test_settings_default_resets_to_auto():
    s = _src("SettingsScreen.kt")
    assert "App.api.resetServer()" in s and "Homes.refresh()" in s
    assert "server = BuildConfig.SERVER_URL; App.api.base = server" not in s
    assert 'fun resetServer() { prefs.edit().remove("server").apply() }' in _src("Api.kt")


# ---------------- M2: token theo origin ----------------

def test_token_by_origin_not_prefix():
    api = _src("Api.kt")
    assert "req.url.toString().startsWith(base)" not in api
    assert "Homes.trusted(req.url, base)" in api
    s = _src("Homes.kt")
    assert "it.scheme == u.scheme && it.host == u.host && it.port == u.port" in s
    assert "(HOMES + base)" in s


def _origin(u):
    p = urlsplit(u)
    port = p.port or (443 if p.scheme == "https" else 80)
    return (p.scheme, p.hostname, port)


def _trusted(u, base):
    try:
        o = _origin(u)
    except ValueError:      # cổng không hợp lệ (vd. 80920) -> OkHttp cũng không tạo được URL
        return False
    return o in {_origin(x) for x in HOMES + [base]}


def test_trusted_semantics():
    for base in (HOMES[0], HOMES[1], TUNNEL):
        # cả hai địa chỉ trong nhà luôn tin (đổi .244 <-> .243 giữa chừng vẫn gửi token)
        assert _trusted("http://192.168.88.244:8092/api/home", base)
        assert _trusted("http://192.168.88.243:8092/img/x.jpg", base)
        assert _trusted(base + "/tv/play", base)
        # chuỗi có cùng tiền tố nhưng khác gốc -> KHÔNG gửi (lỗi của startsWith cũ)
        assert not _trusted("http://192.168.88.244:80920/x", base)
        assert not _trusted("http://192.168.88.243:8092.evil.example/x", base)
        assert not _trusted("https://192.168.88.244:8092/x", base)
        # ảnh/thumbnail ngoài (i.ytimg.com…) -> không gửi
        assert not _trusted("https://i.ytimg.com/vi/abc/hq.jpg", base)
    # đường hầm: 127.0.0.1 tin, cổng khác không
    assert _trusted("http://127.0.0.1:18092/api/home", TUNNEL)
    assert not _trusted("http://127.0.0.1:18093/x", TUNNEL)


# ---------------- T1+T2: mục Phim / Video ----------------

def test_no_brand_in_ui():
    for f in TV.glob("*.kt"):
        t = f.read_text(encoding="utf-8")
        assert "YtLogo" not in t, f.name
        for lit in re.findall(r'"((?:[^"\\]|\\.)*)"', _code(t)):
            if "youtube.com" in lit or "youtu.be" in lit or lit.startswith(("/", "http")):
                continue
            assert "YouTube" not in lit, (f.name, lit)


def test_phim_keeps_layout_only_pill_renamed():
    s = _src("Screens.kt")
    # nút trên thanh trên mục Phim: "Video", không biểu tượng
    assert 'Pill("Video") { nav.switchTo(AppSection.Video) }' in s
    assert 'Pill("YouTube"' not in s
    # hàng trang chủ do máy chủ đặt tên "YouTube" hiện là "Video"
    assert "CardRow(rowLabel(row), row.items" in s
    assert 'fun rowLabel(row: Row): String = if (row.key == "youtube") "Video" else row.title' in _src("TvSections.kt")


def test_sections_and_nav():
    t = _src("TvSections.kt")
    assert 'Phim("phim", "Phim")' in t and 'Video("video", "Video")' in t
    assert "?: Phim" in t   # mặc định mục Phim
    assert "AppSection.Phim -> Screen.Home" in t and "AppSection.Video -> Screen.YouTube" in t
    m = _src("MainActivity.kt")
    assert "val stack = mutableStateListOf<Screen>(section.root())" in m
    assert "fun home() { FocusMemory.arm(); stack.clear(); stack.add(section.root()) }" in m
    assert "fun switchTo(s: AppSection) { SectionState.save(s); section = s; VideoNav.mode.value = MODE_HOME; home() }" in m
    assert "Screen.YouTube -> VideoShell(nav, ::play) { YouTubeScreen(" in m


def _section(saved):
    return {"phim": "Phim", "video": "Video"}.get(saved, "Phim")


def test_section_remember_semantics():
    assert _section(None) == "Phim"
    assert _section("video") == "Video"
    assert _section("rac") == "Phim"


def test_rail_has_phim_and_search():
    t = _src("TvSections.kt")
    for icon, label in (("Home", "Trang chủ"), ("Search", "Tìm kiếm"), ("ArrowBack", "Phim")):
        assert f'RailItem(Icons.Default.{icon}, "{label}", open' in t, label
    assert "nav.switchTo(AppSection.Phim)" in t
    assert "VideoNav.search.value++" in t and "VideoNav.home.value++" in t
    # thanh trái: thu gọn vẫn có chữ (đọc được "Phim"), mở rộng chữ 22 sp
    assert "const val RAIL_COLLAPSED = 76" in t and "const val RAIL_EXPANDED = 236" in t
    assert "fontSize = 22.sp, fontWeight = FontWeight.SemiBold" in t   # nhãn thu gọn: xem test_tv_191
    y = _src("YouTube.kt")
    assert "rememberSearchSignal()" in y and "LaunchedEffect(searchSignal)" in y
    assert "rememberHomeSignal()" in y and "LaunchedEffect(homeSignal)" in y


def test_layout_fits_960dp():
    """XGIMI XK03H: 1920x1080 @ density 320 -> 960x540 dp. Thẻ phải ~260–280 dp, không 360 dp."""
    y = _src("YouTube.kt")
    t = _src("TvSections.kt")
    rail = int(re.search(r"RAIL_COLLAPSED = (\d+)", t).group(1))
    m = re.search(r"PaddingValues\(start = (\d+)\.dp, end = (\d+)\.dp, top = 20\.dp", y)
    start, end = int(m.group(1)), int(m.group(2))
    g = re.search(r"Row\(horizontalArrangement = Arrangement\.spacedBy\((\d+)\.dp\), modifier = Modifier\.fillMaxWidth\(\)\.padding\(vertical = 8\.dp, horizontal = (\d+)\.dp\)", y)
    gap, hpad = int(g.group(1)), int(g.group(2))
    card = (960 - rail - start - end - 2 * hpad - (3 - 1) * gap) / 3
    assert 260 <= card <= 280, card
    cd = int(re.search(r"const val YT_CARD_DP = (\d+)", y).group(1))
    assert 260 <= cd <= 280 and "width = YT_CARD_DP.dp" in y
    assert "360.dp" not in y and "300.dp" not in y
    # ô tìm vừa khung (không tràn 960 dp)
    assert "fr, 560.dp, 22.sp, Modifier.backTarget()" in y   # 1.9.4: TvSearchField rộng 560 dp


def test_search_not_autofocused():
    y = _src("YouTube.kt")
    # không còn lệnh focus ô tìm khi mở màn; ô tìm chỉ hiện khi chọn Tìm kiếm (hoặc đang có chữ)
    assert 'if (FocusMemory.last["youtube"] == null) { delay(50); try { fr.requestFocus()' not in y
    assert 'LaunchedEffect(Unit) { if (FocusMemory.last["youtube"] == null) focusFirst() }' in y
    assert "if (showSearch || q.isNotBlank()) Row(" in y
    assert "showSearch = true\n            openSearchField(listState, { fieldFocused }) { fr.requestFocus() }" in y   # 1.9.3
    # thẻ đầu: Xem tiếp nếu có, không thì lưới
    assert "if (cont.isNotEmpty() && cat == \"\") contFr.requestFocus() else libFr.requestFocus()" in y
    assert "Modifier.focusRequester(contFr)" in y
    # "Trang chủ" ở thanh trái: đóng ô tìm, ẩn bàn phím, về Tất cả
    assert 'kb?.hide(); showSearch = false; searchOwnsFocus = false; q = ""; cat = ""; focusFirst()' in y


def test_long_press_menu_and_hint():
    # 1.9.1: giữ OK xử lý bằng MenuKeys + KeyGate (test_tv_191), không dùng onLongClick của Card
    t = _src("TvSections.kt")
    for s_ in ('"▶  Phát"', '"✓  Bỏ khỏi Xem sau" else "+  Thêm vào Xem sau"', '"Mở kênh: $ch"'):
        assert s_ in t, s_
    assert 'App.api.post("/api/watchlist/${c.id}")' in t and 'App.api.delete("/api/watchlist/${c.id}")' in t
    assert 'const val HINT = "Giữ OK: Xem sau · Mở kênh"' in t
    assert "BackHandler { onDismiss() }" in t and "focusRequester(playFr)" in t
    y = _src("YouTube.kt")
    assert y.count("({ _: Card, fr: FocusRequester -> menu = MenuReq(c, open, fr) })") == 2
    assert "if (hintId != null && menu == null) LongPressHint()" in y
    assert "VideoMenu(m.card, nav, onPlay = { m.open() }, onDismiss = { closeMenu() })" in y
    # tvsvc cho TV gọi watchlist (không cần sửa máy chủ)
    sv = (ROOT / "tvsvc/server.py").read_text(encoding="utf-8")
    assert '("POST", r"/api/watchlist/[A-Za-z0-9_-]+"), ("DELETE", r"/api/watchlist/[A-Za-z0-9_-]+")' in sv


def test_phim_continue_only_movies():
    assert "val r = rows?.let(::phimRows)" in _src("Screens.kt")
    t = _src("TvSections.kt")
    assert 'if (r.key != "continue") r else r.copy(items = r.items.filterNot { it.isYt }).takeIf { it.items.isNotEmpty() }' in t


def _phim_rows(rows):
    out = []
    for key, items in rows:
        if key == "continue":
            items = [c for c in items if not (c.get("yt") or c.get("wide"))]
            if not items:
                continue
        out.append((key, items))
    return out


def test_phim_rows_semantics():
    rows = [("continue", [{"id": "1", "yt": "v"}, {"id": "2"}]), ("youtube", [{"id": "9", "yt": "z"}])]
    assert _phim_rows(rows) == [("continue", [{"id": "2"}]), ("youtube", [{"id": "9", "yt": "z"}])]
    assert _phim_rows([("continue", [{"id": "1", "yt": "v"}])]) == []
    # mỗi thẻ đang xem dở hiện ở ĐÚNG một mục
    shown = [c["id"] for _, it in _phim_rows(rows) if _ == "continue" for c in it] + [c["id"] for c in _continue_videos(rows)]
    assert sorted(shown) == ["1", "2"]


def test_series_chip_name_and_launcher():
    y = _src("YouTube.kt")
    assert 'BigChip("Video nhiều tập", cat == "phim-bo"' in y and 'BigChip("Phim bộ"' not in y
    assert '"🔍  Tìm video, bài hát, ca sĩ"' in y
    man = (ROOT / "android-tv/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    # nhãn & gói giữ nguyên (ghép đôi/token/chứng chỉ không đổi); chữ trên banner đổi trong ảnh
    assert 'android:label="HGVM Phim"' in man and "YouTube" not in man
    assert 'applicationId = "vn.hgvm.tv"' in GRADLE.read_text(encoding="utf-8")


def test_back_always_has_way_out():
    t = _src("TvSections.kt")
    # màn gốc mục Video: Back lần 1 -> thanh trái, lần 2 -> hộp hỏi
    assert "BackHandler(enabled = nav.stack.size == 1 && !asking)" in t
    assert 'when (backAction(mode, railFocused)) {' in t and '"rail" -> try { homeFr.requestFocus() } catch (_: Exception) { asking = true }' in t
    # hộp hỏi: Ở lại (mặc định) / Về mục Phim / Thoát; Back trong hộp = Ở lại
    for label in ('"Ở lại"', '"Về mục Phim"', '"Thoát ứng dụng"'):
        assert "DialogButton(" + label in t
    assert "Modifier.focusRequester(stayFr)" in t and "BackHandler { onStay() }" in t
    # màn con (stack > 1) vẫn lùi một màn như cũ
    assert "BackHandler(enabled = nav.stack.size > 1) { nav.back() }" in _src("MainActivity.kt")


def _back(state):
    """Mô phỏng Back ở mục Video. state: (stack_size, rail_focused, asking) -> hành động."""
    size, rail, asking = state
    if asking:
        return "stay"
    if size > 1:
        return "pop"
    return "ask" if rail else "rail"


def test_back_semantics():
    assert _back((3, False, False)) == "pop"
    assert _back((1, False, False)) == "rail"
    assert _back((1, True, False)) == "ask"
    assert _back((1, True, True)) == "stay"


def test_big_text_and_three_columns():
    y = _src("YouTube.kt")
    assert "const val YT_COLS = 3" in y
    assert "a.chunked(YT_COLS)" in y and "ri * YT_COLS + ci" in y and "a.chunked(4)" not in y
    assert "Modifier.weight(1f)" in y and "big = true" in y
    assert "repeat(YT_COLS - row.size) { Box(Modifier.weight(1f)) }" in y   # hàng cuối thiếu thẻ không giãn thẻ
    u = _src("Ui.kt")
    assert "fontSize = if (big) 20.sp else 13.sp" in u and "fontSize = if (big) 16.sp else 11.sp" in u
    assert "fun BigChip(" in u and "fontSize = 18.sp" in u
    for c in ('"Tất cả", cat == ""', '"Âm nhạc"', '"Karaoke"', '"Video nhiều tập", cat == "phim-bo"'):
        assert "BigChip(" + c in y, c
    assert "560.dp, 22.sp" in y   # ô tìm (TvSearchField, 1.9.4)


def test_continue_row():
    y = _src("YouTube.kt")
    assert 'continueVideos(rows(App.api.get("/api/home")))' in y
    assert "LaunchedEffect(refresh)" in y
    assert 'q.isBlank() && cat == "" && cont.isNotEmpty()' in y
    assert 'Text("Xem tiếp", fontSize = 24.sp' in y
    assert "fun continueVideos(rows: List<Row>): List<Card> = rows.firstOrNull { it.key == \"continue\" }?.items.orEmpty().filter { it.isYt }" in _src("TvSections.kt")
    assert "val Card.isYt: Boolean get() = yt != null || wide" in _src("Models.kt")


def _continue_videos(rows):
    for key, items in rows:
        if key == "continue":
            return [c for c in items if c.get("yt") or c.get("wide")]
    return []


def test_continue_semantics():
    rows = [("trending", [{"id": "x", "yt": "a"}]),
            ("continue", [{"id": "1", "yt": "v1"}, {"id": "2"}, {"id": "3", "wide": True}])]
    assert [c["id"] for c in _continue_videos(rows)] == ["1", "3"]
    assert _continue_videos([("trending", [{"id": "x", "yt": "a"}])]) == []
