package vn.hgvm.tv

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import org.json.JSONObject

// ================= 1.9.2: "Xem sau" / "Đã xem" ở thanh trái mục Video (bản tối giản của T3) =================

const val MODE_HOME = "home"
const val MODE_LATER = "later"
const val MODE_WATCHED = "watched"
const val LATER_EMPTY = "Chưa có video nào. Giữ OK trên video để thêm vào Xem sau"
const val WATCHED_EMPTY = "Chưa xem video nào."
/** Phần thanh trái mở rộng đè lên nội dung (nội dung đã lùi RAIL_COLLAPSED). */
const val EMPTY_TEXT_START_DP = RAIL_EXPANDED - RAIL_COLLAPSED

/** Xem sau: danh sách /api/watchlist, chỉ video (đã lưu hoặc phim bộ gom từ video). */
fun laterVideos(all: List<Card>): List<Card> = all.filter { it.isYt }

/** Đã xem: /api/history (mới nhất trước) – chỉ video, mỗi video một lần, tiến độ theo lần xem gần nhất. */
fun watchedVideos(items: List<JSONObject>): List<Card> = items.mapNotNull { j ->
    card(j)?.let { c ->
        val pos = j.optDouble("position", 0.0); val dur = j.optDouble("duration", 0.0)
        c.copy(progress = if (j.optBoolean("finished")) 100 else if (dur > 0) (100 * pos / dur).toInt().coerceIn(0, 100) else c.progress)
    }
}.filter { it.isYt }.distinctBy { it.id }

/** Lưới video của "Xem sau" / "Đã xem": OK phát luôn; giữ OK mở bảng (Bỏ khỏi Xem sau / Mở kênh). */
@Composable
fun VideoListScreen(kind: String, nav: Nav, playLib: (String, String?, Double?, String) -> Unit) {
    val later = kind == MODE_LATER
    val title = if (later) "Xem sau" else "Đã xem"
    var items by remember(kind) { mutableStateOf<List<Card>?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    val refresh by Refresh.v.collectAsState()
    var menu by remember { mutableStateOf<MenuReq?>(null) }
    var hintId by remember { mutableStateOf<String?>(null) }
    var cardFocused by remember { mutableStateOf(false) }
    val firstFr = remember { FocusRequester() }
    val rail = LocalRail.current
    LaunchedEffect(kind, reload, refresh) {
        items = try {
            if (later) laterVideos(cards(App.api.get("/api/watchlist").optJSONArray("items")))
            else watchedVideos(App.api.get("/api/history").optJSONArray("items").objs())
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) { items ?: emptyList() }
        YtLater.load()
    }
    // vào mục: con trỏ tới thẻ đầu khi dữ liệu về (thử lại tới khi thẻ thật sự nhận con trỏ)
    LaunchedEffect(kind, items?.isNotEmpty() == true) {
        if (items.isNullOrEmpty()) return@LaunchedEffect
        repeat(FOCUS_TRIES) { delay(120); try { firstFr.requestFocus() } catch (_: Exception) {}; delay(80); if (cardFocused) return@LaunchedEffect }
    }
    // 1.9.3: vừa bỏ video cuối cùng khỏi Xem sau -> thẻ đang giữ con trỏ bị gỡ; đưa con trỏ về thanh trái
    // (nghi là đường gây văng "ActiveParent with no focused child" của 1.9.2)
    LaunchedEffect(items?.isEmpty() == true) {
        if (items?.isEmpty() == true && menu == null) { delay(50); try { rail?.requestFocus() } catch (_: Exception) {} }
    }
    fun closeMenu() {
        val r = menu ?: return
        try { r.back.requestFocus() } catch (_: Exception) {}
        menu = null
        if (later) reload++   // vừa bỏ khỏi Xem sau -> danh sách mới
    }
    fun videoFocus(c: Card, f: Boolean) {
        if (f) { cardFocused = true; hintId = if (c.yt != null) c.id else null } else if (hintId == c.id) hintId = null
    }
    Box(Modifier.fillMaxSize()) {
        LazyColumn(modifier = Modifier.padding(bottom = HINT_BAR_DP.dp),
            contentPadding = PaddingValues(start = 16.dp, end = 20.dp, top = 20.dp, bottom = BOTTOM_PAD_DP.dp)) {
            item { Text(title, fontSize = 28.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(bottom = 8.dp)) }
            val a = items
            when {
                a == null -> item { Text("Đang tải…", color = Color.Gray, fontSize = 20.sp) }
                // 1.9.3: danh sách trống -> con trỏ ở thanh trái (mở rộng, đè lên nội dung) -> đẩy câu hướng dẫn ra ngoài vùng đè
                a.isEmpty() -> item { Text(if (later) LATER_EMPTY else WATCHED_EMPTY, color = Color(0xFFCCCCCC), fontSize = 22.sp,
                    modifier = Modifier.padding(top = 24.dp, start = EMPTY_TEXT_START_DP.dp)) }
                else -> itemsIndexed(a.chunked(YT_COLS), key = { i, _ -> "$kind-$i" }) { ri, row ->
                    Row(horizontalArrangement = Arrangement.spacedBy(18.dp), modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp, horizontal = 4.dp)) {
                        row.forEachIndexed { ci, c ->
                            val idx = ri * YT_COLS + ci
                            val open = { if (c.yt != null) { YtQueue.cards(a, idx, title); playLib(c.id, null, null, c.name) } else nav.go(Screen.Detail(c.id)) }
                            YtCard(c, "youtube", modifier = Modifier.weight(1f).then(if (idx == 0) Modifier.focusRequester(firstFr) else Modifier),
                                fid = "$kind/${c.id}", restore = false, width = androidx.compose.ui.unit.Dp.Unspecified, big = true,
                                onFocusChange = ::videoFocus, left = if (ci == 0) rail else null,
                                onMenu = if (c.yt != null) ({ _: Card, fr: FocusRequester -> menu = MenuReq(c, open, fr) }) else null) { open() }
                        }
                        repeat(YT_COLS - row.size) { Box(Modifier.weight(1f)) }
                    }
                }
            }
        }
        Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth().height(HINT_BAR_DP.dp).background(Color(0xFF141414)),
            contentAlignment = Alignment.Center) {
            if (hintId != null && menu == null) LongPressHint()
        }
        menu?.let { m -> VideoMenu(m.card, nav, onPlay = { m.open() }, onDismiss = { closeMenu() }) }
    }
}
