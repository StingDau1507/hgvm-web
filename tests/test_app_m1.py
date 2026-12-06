"""M1 – app điện thoại 0.9.21 (36), GĐ G bước 1 (05/12/2026).

(1) Danh sách địa chỉ trong nhà HOMES = [.244, .243] (.244 trước), thăm dò cùng lúc, chọn địa chỉ ĐẦU TIÊN THEO THỨ TỰ trả lời.
(2) Token đăng nhập CHỈ gắn cho đúng .244:8092, .243:8092 và LOCAL (127.0.0.1:18092) – so scheme + host + cổng, không so tiền tố.
(3) Mục lớn Phim / YouTube: bảng Section, nhớ mục lần trước, chưa chọn -> màn chọn, đổi mục bằng nút trên đầu màn hình.
Không có công cụ Kotlin trên .178: kiểm mã nguồn + mô phỏng đúng logic Kotlin bằng Python (như test_app_resume_start.py).
"""
import pathlib
import re
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
PH = ROOT / "android-phone/app/src/main/java/vn/hgvm/phone"
HOMES = ["http://192.168.88.244:8092", "http://192.168.88.243:8092"]
LOCAL = "http://127.0.0.1:18092"


def _src(name):
    return (PH / name).read_text(encoding="utf-8")


def _fn(src, header):
    """Thân hàm Kotlin từ dòng khai báo tới dòng đóng cùng thụt lề."""
    i = src.index(header)
    indent = src[src.rindex("\n", 0, i) + 1:i]
    j = src.index("\n" + indent + "}", i)
    return src[i:j]


# ---------- (1) danh sách địa chỉ ----------
def test_homes_order_244_first():
    s = _src("Net.kt")
    m = re.search(r'val HOMES = listOf\(([^)]*)\)', s)
    assert m, "thiếu HOMES"
    assert re.findall(r'"([^"]+)"', m.group(1)) == HOMES


def _code(t):
    """Bỏ dòng chú thích (/** … */, * …, // …) – chỉ đếm địa chỉ trong mã thật."""
    return "\n".join(l for l in t.splitlines() if not l.strip().startswith(("*", "/**", "//")))


def test_no_single_home_constant_left():
    s = _src("Net.kt")
    assert "const val HOME " not in s and "Conn.HOME" not in s and "$HOME" not in s
    for f in PH.glob("*.kt"):          # địa chỉ trong nhà chỉ ghi ở HOMES (Net.kt), không file nào khác
        c = _code(f.read_text(encoding="utf-8"))
        for addr in ("192.168.88.243:8092", "192.168.88.244:8092"):
            assert c.count(addr) == (1 if f.name == "Net.kt" else 0), (f.name, addr)


def test_pick_home_probes_all_and_keeps_order():
    s = _src("Net.kt")
    body = _fn(s, "private suspend fun pickHome(")
    assert "HOMES.map" in body and "async(Dispatchers.IO)" in body           # thăm dò cùng lúc
    assert '"$h/healthz"' in body and "it.code == 200" in body
    assert "HOMES.indices.firstOrNull { probes[it].await() }" in body       # theo THỨ TỰ HOMES, không theo ai về trước
    at = _fn(s, "suspend fun atHome()")
    assert "pickHome(c)" in at and "home = h" in at


def _pick(results):
    """Mô phỏng pickHome: results[i] = HOMES[i] trả 200?"""
    return next((HOMES[i] for i in range(len(HOMES)) if results[i]), None)


def test_pick_semantics():
    assert _pick([True, True]) == HOMES[0]        # cả hai sống -> .244
    assert _pick([False, True]) == HOMES[1]       # .244 không trả lời -> .243
    assert _pick([True, False]) == HOMES[0]
    assert _pick([False, False]) is None          # không ở nhà -> đường hầm


def test_home_address_used_everywhere():
    s = _src("Net.kt")
    assert "State.Ready(home, true)" in s                          # route()
    assert '"${Conn.home}/tv/tunnel/enroll"' in s                  # đăng ký ở nhà
    assert "State.Ready(Conn.home, true)" in s
    assert "LOCAL else home" in s                                  # base mặc định


# ---------- (2) token ----------
def test_token_only_for_trusted_origins():
    s = _src("Net.kt")
    assert "private val TRUSTED: List<HttpUrl> = (HOMES + LOCAL).map { it.toHttpUrl() }" in s
    assert "fun trusted(u: HttpUrl): Boolean = TRUSTED.any { it.scheme == u.scheme && it.host == u.host && it.port == u.port }" in s
    assert 'if (t != null && Conn.trusted(req.url)) b.header("Authorization", "Bearer $t")' in s
    assert s.count('"Authorization"') == 1                         # không chỗ nào khác gắn token
    assert "startsWith(Conn." not in s                             # bỏ so tiền tố chuỗi (…:80920, …244.x)


def _origin(u):
    p = urlsplit(u)
    try:
        port = p.port
    except ValueError:        # cổng > 65535: okhttp không tạo được HttpUrl -> không có yêu cầu nào tới đó
        return None
    return p.scheme, (p.hostname or "").lower(), port or {"http": 80, "https": 443}.get(p.scheme)


TRUSTED = {_origin(u) for u in HOMES + [LOCAL]}


def _trusted(u):
    """Mô phỏng Conn.trusted (okhttp HttpUrl: scheme, host thường, cổng đã điền mặc định)."""
    return _origin(u) in TRUSTED


def test_trusted_semantics():
    for ok in ("http://192.168.88.244:8092/api/home", "http://192.168.88.243:8092/tv/s/x/seg/1.m4s",
               "http://127.0.0.1:18092/tv/play", "http://192.168.88.244:8092/img/a?b=1"):
        assert _trusted(ok), ok
    for bad in ("http://192.168.88.243:80920/api", "http://192.168.88.244.evil.com:8092/api",
                "https://192.168.88.244:8092/api", "http://192.168.88.242:8092/api", "http://192.168.88.244/api",
                "http://127.0.0.1:8092/api", "https://netbird.hgvm.io.vn/hgvm/enroll", "https://i.ytimg.com/vi/x/hq.jpg",
                "http://user@192.168.88.245:8092/"):
        assert not _trusted(bad), bad


# ---------- (3) mục Phim / YouTube ----------
def test_sections_table():
    s = _src("Sections.kt")
    body = _fn(s, "enum class Section(")
    entries = re.findall(r'(\w+)\("(\w+)", "([^"]+)"\)', body)
    # Y0: tên nội bộ giữ YouTube, nhãn giao diện "Video" (không dùng tên thương hiệu)
    assert entries[:2] == [("Phim", "phim", "Phim"), ("YouTube", "youtube", "Video")]
    m = _src("MainActivity.kt")
    root = _fn(m, "fun Section.root()")
    assert "Section.Phim -> Screen.Home" in root and "Section.YouTube -> Screen.YouTube" in root
    # mọi mục trong bảng đều có màn hình gốc (thêm mục mà quên root -> when không đầy đủ -> lỗi build; test nhắc sớm)
    for name, _, _ in entries:
        assert f"Section.{name} ->" in root


def test_section_remembered():
    s = _src("Sections.kt")
    st = _fn(s, "object SectionState")
    assert 'PREFS = "ui"' in st and 'KEY = "section"' in st
    assert "prefs().getString(KEY, null)" in _fn(st, "fun load()")
    sw = _fn(st, "fun switchTo(s: Section)")
    assert "prefs().edit().putString(KEY, s.key).apply()" in sw and "current.value = s" in sw
    m = _src("MainActivity.kt")
    shell = _fn(m, "fun MainShell()")
    assert "remember { SectionState.load() }" in shell
    assert "if (s == null) { SectionChooser(); return }" in shell   # chỉ hiện màn chọn khi CHƯA nhớ mục nào
    assert "key(s) { SectionShell(s) }" in shell


def _load(saved):
    """Mô phỏng SectionState.load + Section.of."""
    return {"phim": "Phim", "youtube": "YouTube"}.get(saved)


def test_remember_semantics():
    assert _load(None) is None            # lần đầu -> màn chọn
    assert _load("youtube") == "YouTube"  # lần sau -> thẳng YouTube
    assert _load("phim") == "Phim"
    assert _load("lạ") is None            # giá trị hỏng -> màn chọn, không treo


def test_switch_buttons_on_top():
    m = _src("MainActivity.kt")
    assert "SectionSwitch(Section.Phim)" in m                    # đầu trang chủ Phim
    assert "go(Screen.YouTube)" not in m                         # lối vào YouTube cũ đã thay bằng đổi mục
    assert "{ SectionState.switchTo(Section.YouTube) }" in m     # "xem tất cả" hàng YouTube trên trang Phim
    y = _src("YouTube.kt")
    assert "fun YouTubeScreen(back: (() -> Unit)?," in y
    assert "if (back == null) SectionSwitch(Section.YouTube)" in y
    shell = _fn(m, "fun SectionShell(section: Section)")
    assert "BackHandler(stack.size == 1 && tab != root) { stack.clear(); stack.add(root) }" in shell
    # Y1 (0.9.22): nút dưới mục Video = Trang chủ / Kênh / Thư viện / Tôi – kiểm chi tiết ở test_app_y2.py
    assert 'Section.YouTube -> listOf(Triple(Screen.YouTube, "Trang chủ", Icons.Filled.Home)' in shell and 'Triple(Screen.Me, "Tôi"' in shell
    assert shell.count('Triple(Screen.Me, "Tôi"') == 2                # "Tôi" ở cả hai mục


def test_connection_shows_address():
    m = _src("MainActivity.kt")
    assert '"Trong mạng nhà – xem trực tiếp (${c.base.removePrefix("http://")})"' in m


def test_version_m1():
    g = (ROOT / "android-phone/app/build.gradle.kts").read_text()
    # Y1–Y2 (06/12/2026) nâng lên 0.9.22 (37) – cùng nhánh M1, chưa phát hành
    assert "versionCode = 37" in g and 'versionName = "0.9.22"' in g
    tv = (ROOT / "android-tv/app/build.gradle.kts").read_text()
    assert "versionCode = 46" in tv and 'versionName = "1.9.0"' in tv   # M1 không đụng app TV (TV 1.9.0: nhánh tv-190)


# ---------- (4) HTTP không mã hoá: mọi địa chỉ HOMES + LOCAL phải được phép (lỗi thật 05/12: thiếu .244 -> app luôn rơi về .243) ----------
def test_cleartext_allows_every_home():
    import xml.etree.ElementTree as ET
    root = ET.parse(ROOT / "android-phone/app/src/main/res/xml/network_security_config.xml").getroot()
    assert root.find("base-config").get("cleartextTrafficPermitted") == "false"      # ngoài các địa chỉ này: cấm HTTP
    allowed = {d.text.strip() for dc in root.findall("domain-config") if dc.get("cleartextTrafficPermitted") == "true"
               for d in dc.findall("domain")}
    hosts = {urlsplit(u).hostname for u in HOMES + [LOCAL]}
    assert hosts <= allowed, hosts - allowed
    assert allowed == hosts                                                         # không mở thêm địa chỉ nào khác
    man = (ROOT / "android-phone/app/src/main/AndroidManifest.xml").read_text()
    assert 'android:networkSecurityConfig="@xml/network_security_config"' in man and "usesCleartextTraffic" not in man


# ---------- (5) chọn Phim thì chỉ hiện phim, chọn YouTube thì chỉ hiện YouTube (yêu cầu 05/12) ----------
def test_phim_section_filters_youtube_source():
    m = (PH / "Models.kt").read_text(encoding="utf-8")
    assert "val Card.isYt: Boolean get() = yt != null || wide" in m
    assert "fun List<Card>.phimOnly(): List<Card> = filterNot { it.isYt }" in m
    assert 'filter { it.key != "youtube" && it.link != "/youtube" }' in m
    assert ".map { it.copy(items = it.items.phimOnly()) }.filter { it.items.isNotEmpty() }" in m
    a = _src("MainActivity.kt")
    assert 'val r = rows(j).phimOnlyRows(); val h = cards(j.optJSONArray("hero")).phimOnly()' in a     # trang chủ + hero + Xem tiếp
    assert '(cards(j.optJSONArray("items")) + cards(j.optJSONArray("external"))).phimOnly()' in a      # Tìm kiếm
    assert 'PagedGrid("/api/titles?sort=added", open, keep = { !it.isYt })' in a
    shell = _fn(a, "fun SectionShell(section: Section)")
    assert "val keep: (Card) -> Boolean = if (section == Section.Phim) ({ !it.isYt }) else ({ true })" in shell
    assert 'PagedGrid("/api/watchlist", ::open, keep = keep)' in shell and "PagedGrid(top.path, ::open, keep = keep)" in shell
    assert a.count("PagedGrid(") == 3                     # không còn lưới nào trong mục Phim mà quên lọc


def test_youtube_section_only_youtube_source():
    y = _src("YouTube.kt")
    body = _fn(y, "fun YouTubeScreen(")
    # mục YouTube chỉ gọi API YouTube (yt=1 / /api/yt/…) hoặc danh mục phim bộ gom từ YouTube – không gọi /api/home, /api/titles chung
    for call in re.findall(r'App\.api\.get\("([^"]+)', body):
        if call == "/api/home":
            continue   # chỉ cho hàng Xem tiếp – kiểm riêng ở test_video_continue_row_only_videos
        assert call.startswith(("/api/yt/", "/api/search?yt=1", "/api/titles?category=phim-bo-online")), call
    # /api/home chỉ được gọi đúng 1 lần và kết quả BẮT BUỘC qua continueVideos (lọc isYt)
    assert body.count('App.api.get("/api/home")') <= 1
    assert re.search(r'continueVideos\(rows\(App\.api\.get\("/api/home"\)\)\)', body) or "/api/home" not in body


def test_paged_grid_keeps_loading_when_page_filtered():
    u = _src("Ui.kt")
    g = _fn(u, "fun PagedGrid(")
    assert "keep: (Card) -> Boolean = { true }" in g
    assert "items.addAll(raw.filter { n -> keep(n) && items.none { it.id == n.id } })" in g
    assert "while (total == Int.MAX_VALUE && items.size == before && ++tries < 5)" in g
    assert "if (end) total = items.size" in g


def _phim_rows(rows):
    """Mô phỏng phimOnlyRows. rows = [(key, link, [(id, yt, wide)])]"""
    out = []
    for key, link, items in rows:
        if key == "youtube" or link == "/youtube":
            continue
        keep = [c for c in items if not (c[1] or c[2])]
        if keep:
            out.append((key, link, keep))
    return out


def test_phim_rows_semantics():
    rows = [("continue", None, [("m_phim", None, False), ("m_karaoke", "abc", False), ("t_ser", None, True)]),
            ("youtube", "/youtube", [("m_v", "x", False)]),
            ("cat-phim-bo-online", "/browse?category=phim-bo-online", [("t_ser2", None, True)]),
            ("new-movies", "/browse?kind=movie", [("m_a", None, False)])]
    assert _phim_rows(rows) == [("continue", None, [("m_phim", None, False)]), ("new-movies", "/browse?kind=movie", [("m_a", None, False)])]


# ---------- 0.9.21 bổ sung: hàng "Xem tiếp" trong mục Video + Y0 (không tên/logo thương hiệu) ----------
def test_video_continue_row_only_videos():
    y = _src("YouTube.kt")
    f = y[y.index("fun continueVideos("):]
    f = f[:f.index("\n")]
    # đúng hàng "continue" của /api/home, chỉ thẻ video (isYt)
    assert 'it.key == "continue"' in f and "filter { it.isYt }" in f
    body = _fn(y, "fun YouTubeScreen(")
    assert 'YtCardRow("Xem tiếp", cont, null)' in body
    # chỉ hiện ở chip "Tất cả"; làm mới khi quay lại màn hình (từ trình phát)
    assert 'if (cat == "" && cont.isNotEmpty())' in body
    assert "Lifecycle.Event.ON_RESUME) contGen++" in body and "LaunchedEffect(contGen)" in body


def _continue_videos(rows):
    """Mô phỏng continueVideos (Kotlin). rows = [(key, link, [(id, yt, wide)])] như _phim_rows."""
    r = next((r for r in rows if r[0] == "continue"), None)
    return [c for c in (r[2] if r else []) if c[1] or c[2]]


def test_continue_videos_semantics():
    film, vid, fb, ser = ("1", None, False), ("2", "abc", False), ("3", "fb-1", False), ("4", None, True)
    rows = [("youtube", "/youtube", [vid]), ("continue", None, [film, vid, fb, ser])]
    assert _continue_videos(rows) == [vid, fb, ser]
    assert _continue_videos([("trending", None, [vid])]) == []
    # mục Phim lọc đúng phần bù -> mỗi thẻ đang xem dở hiện ở ĐÚNG một mục
    shown = [c[0] for r in _phim_rows(rows) for c in r[2]] + [c[0] for c in _continue_videos(rows)]
    assert sorted(shown) == ["1", "2", "3", "4"]


def test_no_brand_in_ui():
    # Y0: không còn biểu tượng vẽ giống logo, không chữ "YouTube" trong chuỗi giao diện (chú thích/tên nội bộ thì được)
    for f in PH.glob("*.kt"):
        t = f.read_text(encoding="utf-8")
        assert "YtLogo" not in t, f.name
        for lit in re.findall(r'"((?:[^"\\]|\\.)*)"', _code(t)):
            if "youtube.com" in lit or "youtu.be" in lit or lit.startswith(("/", "http")):
                continue   # đường dẫn / link, không phải chữ hiển thị
            assert "YouTube" not in lit, (f.name, lit)
    # Y1: nút dưới của mục Video là "Trang chủ" (tên mục vẫn "Video" – xem test_sections_table)
    assert 'Triple(Screen.YouTube, "Trang chủ"' in _src("MainActivity.kt")
