package vn.hgvm.tv

import android.content.Context
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Search
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Button
import androidx.tv.material3.ButtonDefaults
import androidx.tv.material3.Icon
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

// ================= 1.9.0: hai mục Phim / Video (giống app điện thoại 0.9.21) =================
// Mục Phim GIỮ NGUYÊN bố cục (chỉ nút "YouTube" trên thanh trên đổi thành "Video", bỏ logo; hàng Xem tiếp chỉ còn phim).
// Mục Video: thanh trái (Trang chủ / Tìm kiếm / Phim), chữ lớn. Mở app: vào mục dùng lần trước (mặc định Phim).
// Bố cục tính theo khung 960x540 dp (XGIMI XK03H: 1920x1080, density 320): thanh trái thu gọn 76 dp,
// lưới 3 cột -> mỗi thẻ ~270 dp (960 - 76 - 16 - 20 - 2x18 = 812 / 3).

enum class AppSection(val key: String, val label: String) {
    Phim("phim", "Phim"),
    Video("video", "Video");

    companion object {
        fun of(key: String?): AppSection = entries.firstOrNull { it.key == key } ?: Phim
    }
}

fun AppSection.root(): Screen = when (this) {
    AppSection.Phim -> Screen.Home
    AppSection.Video -> Screen.YouTube
}

/** Mục đang dùng, nhớ trong SharedPreferences "ui"/"section" (đăng xuất không xoá). */
object SectionState {
    private const val PREFS = "ui"
    private const val KEY = "section"
    private fun prefs() = App.I.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    fun load(): AppSection = AppSection.of(prefs().getString(KEY, null))
    fun save(s: AppSection) = prefs().edit().putString(KEY, s.key).apply()
}

/** Lệnh từ thanh trái -> màn Video (đếm tăng mỗi lần bấm): search = mở ô tìm; home = về lưới, con trỏ ở thẻ đầu. */
object VideoNav {
    val search = MutableStateFlow(0)
    val home = MutableStateFlow(0)
    /** 1.9.1 (mục 3): phần tử nội dung vừa có con trỏ (thẻ / chip / ô tìm) – ▶ từ thanh trái quay về đúng chỗ này. */
    @Volatile var back: FocusRequester? = null
    /** 1.9.3: "Trang chủ" ở thanh trái (FocusGuard đưa con trỏ về đây khi phục hồi). */
    @Volatile var rail: FocusRequester? = null
    /** 1.9.2: nội dung mục Video – MODE_HOME (Trang chủ/Tìm kiếm) / MODE_LATER (Xem sau) / MODE_WATCHED (Đã xem). */
    val mode = MutableStateFlow(MODE_HOME)
    /** Lệnh đã xử lý (màn Trang chủ Video tạo lại khi đổi mục thì không chạy lại lệnh cũ). */
    @Volatile var searchHandled = 0
    @Volatile var homeHandled = 0
}

/** Lệnh mới (chưa xử lý) -> true và ghi nhận đã xử lý. */
fun takeSignal(value: Int, handled: Int): Boolean = value > handled

/** 1.9.1 (mục 2): đích của ◀ từ thẻ đầu hàng / cột đầu lưới = mục "Trang chủ" của thanh trái. */
val LocalRail = staticCompositionLocalOf<FocusRequester?> { null }

/** Ghi nhớ phần tử này là "chỗ vừa rời" khi nó nhận con trỏ (chip, ô tìm…; thẻ video tự làm trong YtCard). */
@Composable
fun Modifier.backTarget(): Modifier {
    val fr = remember { FocusRequester() }
    return this.focusRequester(fr).onFocusChanged { if (it.isFocused) VideoNav.back = fr }
}

/** ▶ từ thanh trái: về phần tử vừa rời; false = không còn (đã cuộn khỏi màn) -> để Compose tự chọn. */
// requestFocus() trả Unit ở Compose 1.7; thẻ đã bị gỡ (cuộn khỏi màn) -> ném IllegalStateException
fun focusBack(): Boolean = VideoNav.back?.let { try { it.requestFocus(); true } catch (_: Exception) { false } } ?: false

/** Bảng thẻ đang mở: thẻ, cách phát, và FocusRequester của thẻ để trả con trỏ về khi đóng (mục 1). */
class MenuReq(val card: Card, val open: () -> Unit, val back: FocusRequester)

/** Thẻ của hàng "Xem tiếp" trong mục Video: chỉ thẻ video (đã lưu / phim bộ gom từ video) của hàng continue /api/home. */
fun continueVideos(rows: List<Row>): List<Card> = rows.firstOrNull { it.key == "continue" }?.items.orEmpty().filter { it.isYt }

/** Hàng trang chủ mục Phim: hàng Xem tiếp bỏ thẻ video (video xem dở hiện ở mục Video); hàng rỗng sau khi lọc thì ẩn. */
fun phimRows(rows: List<Row>): List<Row> = rows.mapNotNull { r ->
    if (r.key != "continue") r else r.copy(items = r.items.filterNot { it.isYt }).takeIf { it.items.isNotEmpty() }
}

/** Tên hàng hiển thị trong mục Phim: hàng video của máy chủ ("YouTube") hiện là "Video" (không dùng tên thương hiệu). */
fun rowLabel(row: Row): String = if (row.key == "youtube") "Video" else row.title

/** Danh sách "Xem sau" (watchlist) – chỉ dùng để biết thẻ video đã có trong Xem sau chưa. */
object YtLater {
    val ids = MutableStateFlow<Set<String>>(emptySet())

    suspend fun load() {
        try { ids.value = cards(App.api.get("/api/watchlist").optJSONArray("items")).map { it.id }.toSet() }
        catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
    }

    /** Thêm / bỏ khỏi Xem sau; trả câu báo cho người xem. */
    suspend fun toggle(c: Card): String {
        val had = c.id in ids.value
        return try {
            if (had) App.api.delete("/api/watchlist/${c.id}") else App.api.post("/api/watchlist/${c.id}")
            ids.value = if (had) ids.value - c.id else ids.value + c.id
            if (had) "Đã bỏ khỏi Xem sau" else "Đã thêm vào Xem sau"
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { e.message ?: "Lỗi, thử lại sau" }
    }
}

const val RAIL_COLLAPSED = 76
const val RAIL_EXPANDED = 236
private val RailBg = Color(0xFF101010)

/**
 * Khung mục Video: thanh trái + nội dung. Thanh trái thu gọn (biểu tượng + chữ nhỏ) khi con trỏ ở nội dung, mở rộng
 * đè lên nội dung (chữ 22 sp) khi con trỏ vào thanh. Back ở màn gốc mục Video: lần 1 đưa con trỏ về thanh trái,
 * lần 2 (con trỏ đang ở thanh trái) hỏi "Ở lại / Về mục Phim / Thoát ứng dụng". Nút "Phim" luôn ở thanh trái.
 */
@Composable
fun VideoShell(nav: Nav, playLib: (String, String?, Double?, String) -> Unit, content: @Composable () -> Unit) {
    var railFocused by remember { mutableStateOf(false) }
    var asking by remember { mutableStateOf(false) }
    val homeFr = remember { FocusRequester() }
    androidx.compose.runtime.DisposableEffect(homeFr) { VideoNav.rail = homeFr; onDispose { if (VideoNav.rail === homeFr) VideoNav.rail = null } }
    val ctx = LocalContext.current
    val mode by VideoNav.mode.collectAsState()
    BackHandler(enabled = nav.stack.size == 1 && !asking) {
        when (backAction(mode, railFocused)) {
            "home" -> { VideoNav.mode.value = MODE_HOME; try { homeFr.requestFocus() } catch (_: Exception) {} }   // Xem sau/Đã xem -> Trang chủ
            "rail" -> try { homeFr.requestFocus() } catch (_: Exception) { asking = true }
            else -> asking = true
        }
    }
    Box(Modifier.fillMaxSize()) {
        Box(Modifier.fillMaxSize().padding(start = RAIL_COLLAPSED.dp)) {
            CompositionLocalProvider(LocalRail provides homeFr) {
                when (mode) {
                    MODE_LATER, MODE_WATCHED -> VideoListScreen(mode, nav, playLib)
                    else -> content()
                }
            }
        }
        val open = railFocused
        Column(Modifier.width((if (open) RAIL_EXPANDED else RAIL_COLLAPSED).dp).fillMaxHeight()
            .background(if (open) Color(0xF2101010) else RailBg).padding(top = 28.dp, start = 6.dp, end = 6.dp)
            .onFocusChanged { railFocused = it.hasFocus }
            // ▶ từ thanh trái -> về đúng thẻ / chip vừa rời (mục 3)
            .onPreviewKeyEvent { e -> e.type == KeyEventType.KeyDown && e.key == Key.DirectionRight && focusBack() },
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            RailItem(Icons.Default.Home, "Trang chủ", open, Modifier.focusRequester(homeFr), mode == MODE_HOME) {
                VideoNav.mode.value = MODE_HOME; VideoNav.home.value++ }
            RailItem(Icons.Default.Search, "Tìm kiếm", open) { VideoNav.mode.value = MODE_HOME; VideoNav.search.value++ }
            RailItem(Icons.Default.Star, "Xem sau", open, selected = mode == MODE_LATER) { VideoNav.mode.value = MODE_LATER }
            RailItem(Icons.Default.CheckCircle, "Đã xem", open, selected = mode == MODE_WATCHED) { VideoNav.mode.value = MODE_WATCHED }
            Spacer(Modifier.padding(top = 10.dp))
            RailItem(Icons.Default.ArrowBack, "Phim", open) { nav.switchTo(AppSection.Phim) }
        }
        if (asking) ExitDialog(onStay = { asking = false; try { homeFr.requestFocus() } catch (_: Exception) {} },
            onPhim = { asking = false; nav.switchTo(AppSection.Phim) },
            onExit = { (ctx as? android.app.Activity)?.finish() })
    }
}

/** Back ở màn gốc mục Video: "home" (đang ở Xem sau/Đã xem -> về Trang chủ), "rail" (con trỏ về thanh trái), "ask" (hỏi thoát). */
fun backAction(mode: String, railFocused: Boolean): String = when {
    mode != MODE_HOME -> "home"
    railFocused -> "ask"
    else -> "rail"
}

/** Mục thanh trái: thu gọn = biểu tượng + chữ nhỏ bên dưới (vẫn đọc được "Phim"); mở rộng = biểu tượng + chữ 22 sp. */
@Composable
private fun RailItem(icon: ImageVector, text: String, open: Boolean, modifier: Modifier = Modifier, selected: Boolean = false,
                     onClick: () -> Unit) {
    Button(onClick = onClick, modifier = modifier.fillMaxWidth(), shape = ButtonDefaults.shape(RoundedCornerShape(12.dp)),
        colors = ButtonDefaults.colors(containerColor = if (selected) Color(0xFF333333) else Color.Transparent, contentColor = Color.White,
            focusedContainerColor = Color.White, focusedContentColor = Color.Black),
        contentPadding = PaddingValues(horizontal = if (open) 14.dp else 2.dp, vertical = if (open) 12.dp else 8.dp)) {
        if (open) {
            Icon(icon, contentDescription = null, modifier = Modifier.size(30.dp))
            Text(text, fontSize = 22.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, modifier = Modifier.padding(start = 14.dp))
        } else Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
            // 1.9.1 (mục 4): biểu tượng lớn + nhãn ĐỦ CHỮ, xuống dòng theo từ ("Trang / chủ") – không cắt "Trang", "Tìm"
            Icon(icon, contentDescription = text, modifier = Modifier.size(32.dp))
            Text(text, fontSize = 14.sp, lineHeight = 16.sp, maxLines = 2, softWrap = true, textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = 2.dp))
        }
    }
}

/** Hỏi khi bấm Back ở màn gốc mục Video. Con trỏ mặc định ở "Ở lại" (bấm nhầm OK không thoát). Back = Ở lại. */
@Composable
fun ExitDialog(onStay: () -> Unit, onPhim: () -> Unit, onExit: () -> Unit) {
    val stayFr = remember { FocusRequester() }
    BackHandler { onStay() }
    LaunchedEffect(Unit) { delay(50); try { stayFr.requestFocus() } catch (_: Exception) {} }
    Box(Modifier.fillMaxSize().background(Color(0xCC000000)), contentAlignment = Alignment.Center) {
        Column(Modifier.background(Color(0xFF1E1E1E), RoundedCornerShape(16.dp)).padding(32.dp),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Text("Bạn muốn làm gì?", color = Color.White, fontSize = 26.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(bottom = 8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                DialogButton("Ở lại", Modifier.focusRequester(stayFr), onStay)
                DialogButton("Về mục Phim", Modifier, onPhim)
                DialogButton("Thoát ứng dụng", Modifier, onExit)
            }
        }
    }
}

/**
 * Bảng của thẻ video (mở bằng GIỮ OK – không dựa vào phím Menu, máy chiếu có thể không có):
 * Phát / Thêm vào (Bỏ khỏi) Xem sau / Mở kênh. Con trỏ mặc định ở "Phát". Back = đóng.
 */
@Composable
fun VideoMenu(c: Card, nav: Nav, onPlay: (Card) -> Unit, onDismiss: () -> Unit) {
    // KHÔNG đóng theo focus (mục 8c): chỉ đóng khi chọn một mục hoặc Back. Con trỏ mặc định ở "Phát".
    val playFr = remember { FocusRequester() }
    val later by YtLater.ids.collectAsState()
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    BackHandler { onDismiss() }
    LaunchedEffect(Unit) { delay(50); try { playFr.requestFocus() } catch (_: Exception) {} }
    Box(Modifier.fillMaxSize().background(Color(0xCC000000)), contentAlignment = Alignment.Center) {
        Column(Modifier.width(520.dp).background(Color(0xFF1E1E1E), RoundedCornerShape(16.dp)).padding(28.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(c.name, color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold, maxLines = 2,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(bottom = 6.dp))
            DialogButton("▶  Phát", Modifier.fillMaxWidth().focusRequester(playFr)) { onDismiss(); onPlay(c) }
            DialogButton(if (c.id in later) "✓  Bỏ khỏi Xem sau" else "+  Thêm vào Xem sau", Modifier.fillMaxWidth()) {
                scope.launch { val m = YtLater.toggle(c); Toast.makeText(ctx, m, Toast.LENGTH_SHORT).show(); onDismiss() }
            }
            c.channel?.takeIf { it.isNotBlank() }?.let { ch ->
                DialogButton("Mở kênh: $ch", Modifier.fillMaxWidth()) { onDismiss(); nav.go(Screen.YtChannel(ch)) }
            }
        }
    }
}

/** Dòng gợi ý ở dải chân màn RIÊNG (không đè lên thẻ – mục 6), ghi rõ cả hai cách mở bảng (mục 8d). */
const val HINT = "Giữ OK: Xem sau · Mở kênh"   // 1.9.2: XGIMI không có phím Menu/⏯ (mã vẫn nhận nếu có)
const val HINT_BAR_DP = 36

@Composable
fun LongPressHint(modifier: Modifier = Modifier) {
    Text(HINT, modifier.padding(horizontal = 14.dp, vertical = 4.dp), color = Color(0xFFDDDDDD), fontSize = 16.sp, maxLines = 1)
}

@Composable
private fun DialogButton(text: String, modifier: Modifier, onClick: () -> Unit) {
    Button(onClick = onClick, modifier = modifier, contentPadding = PaddingValues(horizontal = 24.dp, vertical = 12.dp)) {
        Text(text, fontSize = 22.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
fun rememberSearchSignal(): Int {
    val v by VideoNav.search.collectAsState()
    return v
}

@Composable
fun rememberHomeSignal(): Int {
    val v by VideoNav.home.collectAsState()
    return v
}

/** 1.9.3: phục hồi khi Compose văng vì trạng thái con trỏ cũ ("ActiveParent with no focused child"). */
object FocusGuard {
    @Volatile var manager: androidx.compose.ui.focus.FocusManager? = null
    @Volatile var recovered = 0
        private set

    fun isStaleFocus(e: Throwable): Boolean = staleFocusMessage(e.message)

    fun recover() {
        recovered++
        android.util.Log.w("HGVMKEY", "focus recover #$recovered")
        try { manager?.clearFocus(force = true) } catch (_: Exception) {}
        if (!focusBack()) try { VideoNav.rail?.requestFocus() } catch (_: Exception) {}
    }
}

fun staleFocusMessage(m: String?): Boolean = m != null && ("focused child" in m || "ActiveParent" in m)


/** 1.9.5: thông báo "Đã gửi – chờ duyệt" / "Đang tải" tự ẩn; lỗi thì giữ. */
const val MSG_HIDE_MS = 8000L
fun msgAutoHides(m: String?): Boolean = m != null && (m.startsWith("Đã gửi") || m.startsWith("Đang tải"))

@androidx.compose.runtime.Composable
fun AutoHideMsg(msg: String?, clear: () -> Unit) {
    androidx.compose.runtime.LaunchedEffect(msg) { if (msgAutoHides(msg)) { kotlinx.coroutines.delay(MSG_HIDE_MS); clear() } }
}
