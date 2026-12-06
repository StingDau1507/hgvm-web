"""Y1–Y2 – app điện thoại 0.9.22 (37), mục Video (06/12/2026).

Y1: Trang chủ Video chữ/nút to, ô tìm luôn hiện; thanh dưới Trang chủ / Kênh / Thư viện / Tôi.
Y2: Thư viện = Xem tiếp / Xem sau / Đã xem; nút "Xem sau" trên thẻ video. Máy chủ KHÔNG đổi (chỉ dùng API có sẵn).
Không có công cụ Kotlin trên .178: kiểm mã nguồn + mô phỏng logic Kotlin bằng Python (như test_app_m1.py). Bản build thật trên home.
"""
import functools
import locale
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
PH = ROOT / "android-phone/app/src/main/java/vn/hgvm/phone"


def _src(name):
    return (PH / name).read_text(encoding="utf-8")


def _fn(src, header):
    i = src.index(header)
    indent = src[src.rindex("\n", 0, i) + 1:i]
    j = src.index("\n" + indent + "}", i)
    return src[i:j]


# ---------- thanh dưới ----------
def test_bottom_tabs_video_section():
    m = _src("MainActivity.kt")
    shell = _fn(m, "fun SectionShell(")
    yt = shell[shell.index("Section.YouTube -> listOf("):]
    yt = yt[:yt.index("\n            }")]
    tabs = re.findall(r'Triple\(Screen\.(\w+), "([^"]+)"', yt)
    assert tabs == [("YouTube", "Trang chủ"), ("YtChannels", "Kênh"), ("YtLibrary", "Thư viện"), ("Me", "Tôi")]
    assert "fontSize = if (section == Section.YouTube) 13.sp else 11.sp" in shell     # chữ nút dưới to hơn ở mục Video
    # mục Phim giữ nguyên 5 nút
    ph = re.findall(r'Triple\(Screen\.(\w+), "([^"]+)"', shell[shell.index("Section.Phim -> listOf("):shell.index("Section.YouTube -> listOf(")])
    assert [t for t, _ in ph] == ["Home", "Search", "MyList", "Requests", "Me"]


def test_every_screen_object_has_a_branch():
    m = _src("MainActivity.kt")
    sealed = m[m.index("sealed interface Screen"):]
    sealed = sealed[:sealed.index("\n}")]
    objs = re.findall(r"data object (\w+) : Screen", sealed)
    assert "YtChannels" in objs and "YtLibrary" in objs
    body = _fn(m, "fun SectionShell(")
    for o in objs:
        assert f"Screen.{o} ->" in body, o
    assert "Screen.YtChannels -> YtChannelsScreen { go(it) }" in body
    assert "Screen.YtLibrary -> YtLibraryScreen({ go(it) }, ctx.ytPlay)" in body


# ---------- Y1: Trang chủ chữ/nút to ----------
def test_home_big_text_and_search():
    y = _src("YouTube.kt")
    body = _fn(y, "fun YouTubeScreen(")
    for c in ('"Tất cả"', '"Âm nhạc"', '"Karaoke"', '"Video"', '"Phim bộ"'):
        assert f"BigChip({c}" in body, c
    assert "Chip(\"Tất cả\"" not in body.replace("BigChip(", "")
    assert '"Tìm video, hoặc dán đường link"' in body and "if (!searchOpen && q.isBlank()) Row(" in body
    assert ".height(52.dp)" in body and "clickable { searchOpen = true }" in body
    assert "searchFocus.requestFocus()" in body and ".focusRequester(searchFocus)" in body
    assert 'Text("Video", fontSize = 24.sp' in body
    item = _fn(y, "fun YtFeedItem(")
    assert "fontSize = 17.sp" in item and "fontSize = 14.sp" in item and "ChanAvatar(channel, 40, onChannel)" in item
    t = _src("YtTabs.kt")
    chip = _fn(t, "fun BigChip(")
    assert "fontSize = 16.sp" in chip and "vertical = 10.dp" in chip


# ---------- tab Kênh ----------
def test_channels_screen_uses_existing_api():
    t = _src("YtTabs.kt")
    body = _fn(t, "fun YtChannelsScreen(")
    assert 'App.api.get("/api/search?yt=1&limit=1").optJSONArray("channels")' in body
    assert "go(Screen.YtChannel(name))" in body and "ChanAvatar(name, 52)" in body
    assert 'BigChip("Nhiều video", sort == "n")' in body and 'BigChip("Tên A–Z", sort == "az")' in body


def _channel_list(all_, q, sort):
    """Mô phỏng channelList (Kotlin; so sánh tiếng Việt xấp xỉ bằng casefold)."""
    t = q.strip().lower()
    f = [c for c in all_ if c[0].strip() and (not t or t in c[0].lower())]
    key = lambda s: s.casefold()
    if sort == "az":
        return sorted(f, key=lambda c: key(c[0]))
    return sorted(f, key=lambda c: (-c[1], key(c[0])))


def test_channel_list_semantics():
    t = _src("YtTabs.kt")
    f = _fn(t, "fun channelList(")
    assert "it.first.isNotBlank()" in f and "it.first.lowercase().contains(t)" in f
    assert 'Collator.getInstance(java.util.Locale.forLanguageTag("vi"))' in f
    assert "compareByDescending<Pair<String, Int>> { it.second }.thenBy(col) { it.first }" in f
    ch = [("Bolero", 5), ("an nhiên", 12), ("", 3), ("Cải lương", 12), ("Âm nhạc quê", 1)]
    assert _channel_list(ch, "", "n") == [("an nhiên", 12), ("Cải lương", 12), ("Bolero", 5), ("Âm nhạc quê", 1)]
    assert _channel_list(ch, "  BOL ", "n") == [("Bolero", 5)]          # tìm không phân biệt hoa thường, bỏ khoảng trắng
    assert _channel_list(ch, "xyz", "az") == []
    assert ("", 3) not in _channel_list(ch, "", "az")                    # kênh không tên bị bỏ


# ---------- Y2: Thư viện ----------
def test_library_tabs_and_sources():
    t = _src("YtTabs.kt")
    assert 'val LIB_TABS = listOf("cont" to "Xem tiếp", "later" to "Xem sau", "seen" to "Đã xem")' in t
    body = _fn(t, "fun YtLibraryScreen(")
    assert 'continueVideos(rows(App.api.get("/api/home")))' in body
    assert "later = YtLater.load()" in body
    assert 'watchedVideos(App.api.get("/api/history").optJSONArray("items").objs())' in body
    assert "LaunchedEffect(gen, retry)" in body and "val gen = resumeGen()" in body   # quay về từ trình phát -> đọc lại
    assert '"later" -> later?.filter { it.id in laterIds }' in body                 # bỏ khỏi Xem sau -> biến mất ngay
    assert "openYtCard(list, i, c, label, go, p)" in body
    rg = _fn(t, "fun resumeGen()")
    assert "Lifecycle.Event.ON_RESUME) gen++" in rg and "removeObserver(obs)" in rg


def test_later_uses_watchlist_only_videos():
    t = _src("YtTabs.kt")
    obj = _fn(t, "object YtLater")
    assert 'App.api.get("/api/watchlist")' in obj and "laterVideos(" in obj
    tg = _fn(obj, "suspend fun toggle(")
    assert 'App.api.delete("/api/watchlist/${c.id}")' in tg and 'App.api.post("/api/watchlist/${c.id}")' in tg
    assert "catch (e: CancellationException) { throw e }" in tg
    assert "fun laterVideos(all: List<Card>): List<Card> = all.filter { it.isYt }" in t
    # mục Phim: Danh sách và hàng watchlist trên Trang chủ vẫn lọc bỏ thẻ video (không lẫn Xem sau vào Phim)
    m = _src("MainActivity.kt")
    assert "if (section == Section.Phim) ({ !it.isYt })" in m
    assert 'PagedGrid("/api/watchlist", ::open, keep = keep)' in m


def test_later_button_on_saved_videos_only():
    y = _src("YouTube.kt")
    fc = _fn(y, "fun YtFeedCard(")
    assert "later: Boolean = true" in fc and "if (later && c.yt != null) ({ LaterButton(c) }) else null" in fc
    b = _fn(_src("YtTabs.kt"), "fun LaterButton(")
    assert '"✓ Xem sau" else "+ Xem sau"' in b and "YtLater.toggle(c)" in b
    home = _fn(y, "fun YouTubeScreen(")
    assert "YtLater.load()" in home                                       # dấu ✓ đúng ngay trên Trang chủ


def _watched(items):
    """Mô phỏng watchedVideos: items = dict(id, yt, wide, position, duration, finished, progress)."""
    out, seen = [], set()
    for j in items:
        if not j.get("id"):
            continue
        dur, pos = j.get("duration") or 0, j.get("position") or 0
        pr = 100 if j.get("finished") else (max(0, min(100, int(100 * pos / dur))) if dur > 0 else j.get("progress"))
        if not (j.get("yt") or j.get("wide")):
            continue
        if j["id"] in seen:
            continue
        seen.add(j["id"]); out.append((j["id"], pr))
    return out


def test_watched_semantics():
    t = _src("YtTabs.kt")
    f = t[t.index("fun watchedVideos("):]
    f = f[:f.index("\n\n")]
    assert 'if (j.optBoolean("finished")) 100' in f and "(100 * pos / dur).toInt().coerceIn(0, 100)" in f
    assert f.rstrip().endswith("}.filter { it.isYt }.distinctBy { it.id }")
    items = [dict(id="v1", yt="a", position=30, duration=120), dict(id="m1", position=10, duration=100),
             dict(id="s1", wide=True, position=5, duration=10, finished=True), dict(id="v1", yt="a", position=120, duration=120, finished=True),
             dict(id="v2", yt="b", position=0, duration=0, progress=None)]
    # mới nhất trước (thứ tự máy chủ), phim bị bỏ, video lặp (nhiều dòng tiến độ) chỉ giữ lần gần nhất
    assert _watched(items) == [("v1", 25), ("s1", 100), ("v2", None)]


def test_open_card():
    f = _fn(_src("YtTabs.kt"), "fun openYtCard(")
    assert "if (c.yt != null) { YtQueue.cards(list, i, label); p.lib(c.id, c.name) } else go(Screen.Detail(c.id))" in f


def test_server_untouched_by_app_branch():
    # Y1–Y2 chỉ dùng API có sẵn: các đường này phải tồn tại ở máy chủ (app/catalog.py)
    c = (ROOT / "app/catalog.py").read_text(encoding="utf-8")
    for r in ('Route("/api/home", home)', 'Route("/api/watchlist", my_list)', 'Route("/api/watchlist/{id}", watchlist_toggle, methods=["POST", "DELETE"])',
              'Route("/api/history", history)', 'Route("/api/search", search)'):
        assert r in c, r
    assert '"channels": chans' in c


def test_version_y2():
    g = (ROOT / "android-phone/app/build.gradle.kts").read_text()
    assert "versionCode = 37" in g and 'versionName = "0.9.22"' in g
    tv = (ROOT / "android-tv/app/build.gradle.kts").read_text()
    assert "versionCode = 46" in tv and 'versionName = "1.9.0"' in tv     # TV 1.9.0 riêng (nhánh tv-190, test_tv_190)
