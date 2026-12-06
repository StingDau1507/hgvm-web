package vn.hgvm.tv

import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import kotlinx.coroutines.launch
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Border
import androidx.tv.material3.Button
import androidx.tv.material3.Card
import androidx.tv.material3.ButtonDefaults
import androidx.tv.material3.CardDefaults
import androidx.tv.material3.MaterialTheme
import androidx.tv.material3.Text
import androidx.tv.material3.darkColorScheme
import coil.compose.AsyncImage
import coil.request.ImageRequest

val Red = Color(0xFFE50914)
val Bg = Color(0xFF141414)

@Composable
fun HgvmTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = darkColorScheme(primary = Red, background = Bg, surface = Color(0xFF1F1F1F),
        onSurface = Color.White, onBackground = Color.White), content = content)
}

/** Ảnh từ server (đường dẫn /img/... -> URL đầy đủ, kèm Bearer qua ImageLoader của App). */
@Composable
fun Img(path: String?, modifier: Modifier = Modifier, scale: ContentScale = ContentScale.Crop, align: Alignment = Alignment.Center) {
    val ctx = LocalContext.current
    val url = App.api.url(path)
    if (url == null) {
        Box(modifier.background(Color(0xFF2A2A2A)))
        return
    }
    AsyncImage(model = remember(url) { ImageRequest.Builder(ctx).data(url).crossfade(true).build() },
        contentDescription = null, contentScale = scale, alignment = align, modifier = modifier)
}

/** Ghi nhớ thẻ đang chọn để quay lại (Back) thì con trỏ về đúng chỗ cũ. */
/**
 * Nhớ thẻ đang chọn của từng màn. Đưa con trỏ về thẻ đã nhớ CHỈ MỘT LẦN mỗi "lượt" (đổi màn / quay lại app),
 * trong vài giây đầu – thẻ hiện lại khi cuộn không tự giành con trỏ nữa.
 */
object FocusMemory {
    val last = HashMap<String, String>() // màn hình -> id thẻ
    val epoch = mutableIntStateOf(0)
    private var at = android.os.SystemClock.uptimeMillis()
    private val done = HashMap<String, Int>()
    val reqs = HashMap<String, FocusRequester>()   // "màn|id" -> FocusRequester của thẻ đang hiện
    const val WINDOW_MS = 4000L

    /** Gọi khi đổi màn hoặc quay lại app (từ trình phát…). */
    fun arm() { at = android.os.SystemClock.uptimeMillis(); epoch.intValue++ }
    fun canRestore(screen: String) = done[screen] != epoch.intValue && android.os.SystemClock.uptimeMillis() - at < WINDOW_MS
    fun restored(screen: String) { done[screen] = epoch.intValue }
    fun focus(screen: String, id: String): Boolean = reqs["$screen|$id"]?.let {
        try { it.requestFocus(); true } catch (_: Exception) { false } } ?: false
}

@Composable
fun Modifier.rememberFocus(screen: String, id: String, onFocus: () -> Unit = {}): Modifier {
    val fr = remember { FocusRequester() }
    DisposableEffect(screen, id) {
        FocusMemory.reqs["$screen|$id"] = fr
        onDispose { if (FocusMemory.reqs["$screen|$id"] === fr) FocusMemory.reqs.remove("$screen|$id") }
    }
    val ep = FocusMemory.epoch.intValue
    if (FocusMemory.last[screen] == id) {
        LaunchedEffect(ep) {
            if (FocusMemory.canRestore(screen)) try { fr.requestFocus(); FocusMemory.restored(screen) } catch (_: Exception) {}
        }
    }
    return this.focusRequester(fr).onFocusChanged {
        if (it.isFocused) { FocusMemory.last[screen] = id; onFocus() }
    }
}

/** Hàng cuộn về đầu khi thẻ đầu đổi: con trỏ không ở hàng, hàng đang cuộn, và không có thẻ cần trả con trỏ về trong hàng. */
fun rowShouldReset(hasFocus: Boolean, want: String?, ids: List<String>, firstVisible: Int): Boolean =
    !hasFocus && firstVisible != 0 && (want == null || want !in ids)

/**
 * Hàng thẻ cuộn ngang: khi quay lại màn (hoặc hàng vừa sắp xếp lại, vd. "Xem tiếp" đưa phim vừa xem lên đầu)
 * mà thẻ đã nhớ nằm ngoài khung -> cuộn tới rồi đặt con trỏ vào đó.
 */
@Composable
fun rememberRowRestore(screen: String, ids: List<String>): Pair<LazyListState, Modifier> {
    val st = rememberLazyListState()
    var had by remember { mutableStateOf(false) }          // hàng đang giữ con trỏ
    var lostAt by remember { mutableStateOf(0L) }
    val ep = FocusMemory.epoch.intValue
    LaunchedEffect(ep, ids) {
        val want = FocusMemory.last[screen] ?: return@LaunchedEffect
        val i = ids.indexOf(want)
        if (i < 0) return@LaunchedEffect
        val justLost = had || android.os.SystemClock.uptimeMillis() - lostAt < 800
        if (!justLost && !FocusMemory.canRestore(screen)) return@LaunchedEffect
        // cuộn khi thẻ không hiện hoặc chỉ hiện một phần (vd. "Xem tiếp" vừa đổi thứ tự: thẻ lên đầu nhưng hàng giữ vị trí cũ)
        val li = st.layoutInfo
        val info = li.visibleItemsInfo.firstOrNull { it.key == want }
        if (info == null || info.offset < 0 || info.offset + info.size > li.viewportEndOffset - li.afterContentPadding) st.scrollToItem(i)
        kotlinx.coroutines.delay(80)
        if (FocusMemory.focus(screen, want)) FocusMemory.restored(screen)
    }
    // 1.9.3 (B8 phụ): thẻ đầu đổi (vd. "Xem tiếp" có video mới lên đầu) mà con trỏ KHÔNG ở hàng này và không cần về thẻ nào
    // trong hàng -> cuộn hàng về đầu (trước đây hàng giữ vị trí theo key, thẻ mới nằm khuất bên trái)
    LaunchedEffect(ids.firstOrNull()) {
        if (rowShouldReset(had, FocusMemory.last[screen], ids, st.firstVisibleItemIndex)) st.scrollToItem(0)
    }
    return st to Modifier.onFocusChanged {
        if (had && !it.hasFocus) lostAt = android.os.SystemClock.uptimeMillis()
        had = it.hasFocus
    }
}

private val cardBorder @Composable get() = CardDefaults.border(
    focusedBorder = Border(BorderStroke(3.dp, Color.White), shape = RoundedCornerShape(8.dp)))

/** Thẻ video YouTube: ảnh 16:9 theo đúng khung của video, tên bên dưới. */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun YtCard(c: Card, screen: String, onFocus: (Card) -> Unit = {}, modifier: Modifier = Modifier, restore: Boolean = true,
           fid: String = c.id, width: androidx.compose.ui.unit.Dp = 240.dp, big: Boolean = false,
           onMenu: ((Card, FocusRequester) -> Unit)? = null, onFocusChange: ((Card, Boolean) -> Unit)? = null,
           left: FocusRequester? = null, onClick: (Card) -> Unit) {
    // 1.9.1: onMenu = bảng thẻ (giữ OK / Menu / ⏯ – xem MenuKeys); selfFr để trả con trỏ về đúng thẻ khi đóng bảng;
    // left = đích của ◀ (thanh trái mục Video); thẻ ở mục Video ghi nhớ mình là "thẻ vừa rời" cho ▶ từ thanh trái
    val selfFr = remember { FocusRequester() }
    // 1.9.2 (B6): thẻ lớn nhận con trỏ -> kéo CẢ khối (ảnh + tên + "kênh · thời gian") vào khung, không chỉ phần ảnh
    val biv = remember { androidx.compose.foundation.relocation.BringIntoViewRequester() }
    val bivScope = androidx.compose.runtime.rememberCoroutineScope()
    // big = mục Video 1.9.0 (chữ lớn cho người xem ngồi xa); width = Dp.Unspecified -> theo khung cha (lưới 3 cột)
    // restore=false: trong danh sách cuộn dài (màn YouTube/trang kênh) không tự giành con trỏ khi thẻ hiện lại
    val focusMod = if (restore) Modifier.rememberFocus(screen, fid) { onFocus(c) }
        else Modifier.onFocusChanged { if (it.isFocused) onFocus(c) }
    Column(modifier.width(width).then(if (big) Modifier.bringIntoViewRequester(biv) else Modifier)) {
        Card(onClick = { onClick(c) },
            modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f).then(focusMod).focusRequester(selfFr)
                .then(if (left != null) Modifier.focusProperties { this.left = left } else Modifier)
                .onFocusChanged {
                    if (it.isFocused && screen == "youtube") VideoNav.back = selfFr
                    if (it.isFocused && big) bivScope.launch { kotlinx.coroutines.delay(30); try { biv.bringIntoView() } catch (_: Exception) {} }
                    onFocusChange?.invoke(c, it.isFocused)
                }
                .then(if (onMenu != null) Modifier.onPreviewKeyEvent { e ->
                    val n = e.nativeKeyEvent
                    when (MenuKeys.onCard(n.action, n.keyCode, n.repeatCount, n.isLongPress)) {
                        MenuKeys.Act.OPEN -> { KeyGate.hold(n.keyCode, n.eventTime); onMenu(c, selfFr); true }
                        MenuKeys.Act.CONSUME -> true
                        MenuKeys.Act.PASS -> false
                    }
                } else Modifier),
            shape = CardDefaults.shape(RoundedCornerShape(8.dp)), border = cardBorder, scale = CardDefaults.scale(focusedScale = 1.05f)) {
            Box(Modifier.fillMaxSize()) {
                Img(c.thumb ?: c.backdrop ?: c.poster, Modifier.fillMaxSize())
                (if (c.kind == "tv" && (c.episodes ?: 0) > 0) "${c.episodes} tập" else ytLen(c.duration))?.let {
                    Text(it, Modifier.align(Alignment.BottomEnd).padding(6.dp)
                        .background(Color(0xCC000000), RoundedCornerShape(4.dp)).padding(horizontal = 5.dp, vertical = 1.dp),
                        fontSize = if (big) 16.sp else 12.sp, color = Color.White, fontWeight = FontWeight.SemiBold)
                }
                if (c.yt == null) c.quality?.let {
                    Text(it, Modifier.align(Alignment.BottomEnd).padding(4.dp).background(Color(0xAA000000), RoundedCornerShape(4.dp))
                        .padding(horizontal = 4.dp), fontSize = 10.sp, color = Color.White)
                }
                c.progress?.let { p ->
                    Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(4.dp).background(Color(0x66FFFFFF)))
                    Box(Modifier.align(Alignment.BottomStart).fillMaxWidth(p.coerceIn(2, 100) / 100f).height(4.dp).background(Red))
                }
            }
        }
        // dưới ảnh kiểu YouTube: avatar kênh + tiêu đề 2 dòng + "kênh · 3 ngày trước"
        val series = c.kind == "tv"
        androidx.compose.foundation.layout.Row(Modifier.padding(top = 8.dp, start = 2.dp, end = 2.dp)) {
            ChanAvatar(if (series) c.name else c.channel, if (big) 40 else 30)
            Column(Modifier.padding(start = 10.dp)) {
                Text(c.name, fontSize = if (big) 20.sp else 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = Color.White,
                    lineHeight = if (big) 26.sp else 17.sp, fontWeight = FontWeight.Medium)
                val meta = if (series) listOfNotNull(if (big) "Nhiều tập" else "Phim bộ", c.year?.toString()).joinToString(" · ")
                    else listOfNotNull(c.channel, ytAgo(c.added)).joinToString(" · ")
                if (meta.isNotEmpty()) Text(meta, fontSize = if (big) 16.sp else 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = Color(0xFFAAAAAA))
            }
        }
    }
}

private val ChanColors = listOf(0xFFE53935, 0xFF8E24AA, 0xFF3949AB, 0xFF039BE5, 0xFF00897B, 0xFF7CB342, 0xFFF4511E, 0xFF6D4C41, 0xFFD81B60, 0xFF5E35B1)

/** Avatar kênh: chữ cái đầu trên nền màu cố định theo tên (giống YouTube khi kênh không có ảnh). */
@Composable
fun ChanAvatar(name: String?, size: Int = 30) {
    val n = name?.trim().orEmpty()
    Box(Modifier.width(size.dp).height(size.dp).background(if (n.isEmpty()) Color(0xFF3A3A3A) else Color(ChanColors[(n.hashCode() and 0x7fffffff) % ChanColors.size]),
        androidx.compose.foundation.shape.CircleShape), contentAlignment = Alignment.Center) {
        Text(n.take(1).uppercase().ifEmpty { "▶" }, color = Color.White, fontWeight = FontWeight.Bold, fontSize = (size * 0.42).sp)
    }
}

fun ytLen(s: Int?): String? = when {
    s == null || s <= 0 -> null
    s >= 3600 -> "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60)
    else -> "%d:%02d".format(s / 60, s % 60)
}

/** "3 ngày trước" như YouTube. */
fun ytAgo(ts: Long?): String? {
    if (ts == null || ts <= 0) return null
    val d = System.currentTimeMillis() / 1000 - ts
    return when {
        d < 3600 -> "${maxOf(1, d / 60)} phút trước"
        d < 86400 -> "${d / 3600} giờ trước"
        d < 7 * 86400 -> "${d / 86400} ngày trước"
        d < 30 * 86400 -> "${d / (7 * 86400)} tuần trước"
        d < 365 * 86400 -> "${d / (30 * 86400)} tháng trước"
        else -> "${d / (365 * 86400)} năm trước"
    }
}

@Composable
fun PosterCard(c: Card, screen: String, onFocus: (Card) -> Unit = {}, modifier: Modifier = Modifier, fid: String = c.id, onClick: (Card) -> Unit) {
    if (c.yt != null || c.wide) return YtCard(c, screen, onFocus, modifier, fid = fid, onClick = onClick)
    Card(onClick = { onClick(c) }, modifier = modifier.width(132.dp).aspectRatio(2f / 3f).rememberFocus(screen, fid) { onFocus(c) },
        shape = CardDefaults.shape(RoundedCornerShape(8.dp)), border = cardBorder, scale = CardDefaults.scale(focusedScale = 1.08f)) {
        Box(Modifier.fillMaxSize()) {
            Img(c.poster, Modifier.fillMaxSize())
            if (c.poster == null) Text(c.name, Modifier.align(Alignment.Center).padding(8.dp), fontSize = 13.sp)
            c.badge?.let {
                Text(it, Modifier.align(Alignment.TopStart)
                    .background(if (c.external) (if (c.requested) Color(0xEE2E7D32) else Color(0xEE455A64)) else Red, RoundedCornerShape(bottomEnd = 6.dp))
                    .padding(horizontal = 6.dp, vertical = 2.dp), fontSize = 10.sp, color = Color.White, fontWeight = FontWeight.Bold)
            }
            c.quality?.let {
                Text(it, Modifier.align(Alignment.BottomEnd).padding(4.dp).background(Color(0xAA000000), RoundedCornerShape(4.dp))
                    .padding(horizontal = 4.dp), fontSize = 10.sp, color = Color.White)
            }
        }
    }
}

@Composable
fun WideCard(c: Card, screen: String, onFocus: (Card) -> Unit = {}, fid: String = c.id, onClick: (Card) -> Unit) {
    Column(Modifier.width(240.dp)) {
        Card(onClick = { onClick(c) }, modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f).rememberFocus(screen, fid) { onFocus(c) },
            shape = CardDefaults.shape(RoundedCornerShape(8.dp)), border = cardBorder, scale = CardDefaults.scale(focusedScale = 1.06f)) {
            Box(Modifier.fillMaxSize()) {
                Img(c.backdrop ?: c.poster, Modifier.fillMaxSize())
                Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color.Transparent, Color(0xCC000000)))))
                Text(c.name, Modifier.align(Alignment.BottomStart).padding(start = 8.dp, bottom = 10.dp, end = 8.dp),
                    fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = Color.White, fontWeight = FontWeight.SemiBold)
                c.progress?.let { p ->
                    Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(4.dp).background(Color(0x66FFFFFF)))
                    Box(Modifier.align(Alignment.BottomStart).fillMaxWidth(p.coerceIn(2, 100) / 100f).height(4.dp).background(Red))
                }
            }
        }
        c.resume?.label?.let { Text(it, fontSize = 12.sp, color = Color.LightGray, modifier = Modifier.padding(top = 4.dp, start = 2.dp)) }
    }
}

/** Ô cuối hàng: mở trang xem toàn bộ danh sách. */
@Composable
fun MoreCard(wide: Boolean, focusKey: String, onClick: () -> Unit) {
    Card(onClick = onClick, modifier = (if (wide) Modifier.width(240.dp).aspectRatio(16f / 9f) else Modifier.width(132.dp).aspectRatio(2f / 3f))
        .rememberFocus(focusKey, "_more"),
        shape = CardDefaults.shape(RoundedCornerShape(8.dp)), border = cardBorder, scale = CardDefaults.scale(focusedScale = 1.08f),
        colors = CardDefaults.colors(containerColor = Color(0xFF2A2A2A), focusedContainerColor = Color(0xFF444444))) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text("›", fontSize = 40.sp, color = Color.White, fontWeight = FontWeight.Bold)
                Text("Xem tất cả", fontSize = 15.sp, color = Color.White, fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

fun rowFid(row: String, id: String) = "$row/$id"

@Composable
fun CardRow(title: String, items: List<Card>, wide: Boolean, screen: String, onFocus: (Card) -> Unit, onMore: (() -> Unit)? = null,
            onClick: (Card) -> Unit) {
    Column(Modifier.padding(bottom = 18.dp)) {
        Text(title, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = Color.White,
            modifier = Modifier.padding(start = 48.dp, bottom = 8.dp))
        // khoá con trỏ = "tên hàng/mã": cùng một phim ở hai hàng (Xem tiếp + Đang hot) không giành chỗ của nhau
        val (st, mod) = rememberRowRestore(screen, items.map { rowFid(title, it.id) })
        LazyRow(state = st, modifier = mod, contentPadding = PaddingValues(horizontal = 48.dp), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            items(items, key = { it.id }) { c ->
                val fid = rowFid(title, c.id)
                if (wide) WideCard(c, screen, onFocus, fid, onClick) else PosterCard(c, screen, onFocus, fid = fid, onClick = onClick)
            }
            if (onMore != null) item(key = "_more") { MoreCard(wide, "$screen:$title", onMore) }
        }
    }
}

@Composable
fun Loading(text: String = "Đang tải…") {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { Text(text, color = Color.LightGray, fontSize = 18.sp) }
}

@Composable
fun ErrorBox(msg: String, onRetry: () -> Unit) {
    val fr = remember { FocusRequester() }
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(msg, color = Color.White, fontSize = 18.sp, modifier = Modifier.padding(bottom = 16.dp))
            Button(onClick = onRetry, modifier = Modifier.focusRequester(fr)) { Text("Thử lại") }
        }
    }
    LaunchedEffect(Unit) { try { fr.requestFocus() } catch (_: Exception) {} }
}

@Composable
fun Pill(text: String, modifier: Modifier = Modifier, icon: (@Composable () -> Unit)? = null, onClick: () -> Unit) {
    Button(onClick = onClick, modifier = modifier, contentPadding = PaddingValues(horizontal = 16.dp, vertical = 6.dp)) {
        if (icon != null) { icon(); androidx.compose.foundation.layout.Spacer(Modifier.width(6.dp)) }
        Text(text, fontSize = 14.sp)
    }
}

@Composable
fun MetaLine(parts: List<String?>) {
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        parts.filterNotNull().filter { it.isNotBlank() }.forEach { Text(it, color = Color(0xFFCCCCCC), fontSize = 14.sp) }
    }
}

/** Ô nhập trên TV: ▼/▲ dời focus ra khỏi ô (mặc định ô nhập giữ hai phím này để dời con trỏ -> người xem kẹt trong ô).
 *  onDown trả true nếu đã tự chuyển focus (vd. vào kết quả đầu tiên). */
@Composable
fun Modifier.tvFieldNav(onDown: (() -> Boolean)? = null): Modifier {
    val fm = androidx.compose.ui.platform.LocalFocusManager.current
    val kb = androidx.compose.ui.platform.LocalSoftwareKeyboardController.current
    return this.onPreviewKeyEvent { e ->
        if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
        when (e.key) {
            Key.DirectionDown -> { kb?.hide(); onDown?.invoke() ?: fm.moveFocus(androidx.compose.ui.focus.FocusDirection.Down) }
            Key.DirectionUp -> fm.moveFocus(androidx.compose.ui.focus.FocusDirection.Up)
            else -> false
        }
    }
}


/** Chip lớn cho mục Video (chữ 18 sp). */
@Composable
fun BigChip(text: String, selected: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Button(onClick = onClick, contentPadding = PaddingValues(horizontal = 20.dp, vertical = 8.dp),
        colors = if (selected) ButtonDefaults.colors(containerColor = Color.White, contentColor = Color.Black)
        else ButtonDefaults.colors(containerColor = Color(0xFF2A2A2A), contentColor = Color.White),
        modifier = modifier.padding(end = 10.dp)) { Text(text, fontSize = 18.sp, fontWeight = FontWeight.Medium) }
}
