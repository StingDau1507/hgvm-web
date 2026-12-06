package vn.hgvm.tv

import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.foundation.background
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.foundation.gestures.LocalBringIntoViewSpec
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Button
import androidx.tv.material3.ButtonDefaults
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Tăng số này -> các màn đang mở tải lại dữ liệu (vd. quay về từ trình phát). */
const val HERO_DP = 170
const val HOME_TAIL_DP = 420

/** Banner trang chủ Phim co lại khi con trỏ không ở hàng đầu. */
fun homeHeroCollapsed(focusedRow: Int): Boolean = focusedRow > 0

/** Không tự cuộn theo thẻ được chọn (trang chủ Phim tự cuộn cả hàng lên đầu). */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
val NoScroll = object : androidx.compose.foundation.gestures.BringIntoViewSpec {
    override fun calculateScrollDistance(offset: Float, size: Float, containerSize: Float): Float = 0f
}

object Refresh {
    val v = MutableStateFlow(0)
    fun bump() { v.update { it + 1 } }   // gọi được từ luồng nền (trình phát gửi /stop xong)
}

/** Dữ liệu trang chủ giữ trong bộ nhớ: quay lại không phải chờ tải. */
object HomeCache {
    var rows: List<Row>? = null
}

// ================= Trang chủ =================
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun HomeScreen(nav: Nav, play: (String, String?, Double?, String) -> Unit) {
    var rows by remember { mutableStateOf(HomeCache.rows) }
    var err by remember { mutableStateOf<String?>(null) }
    var focused by remember { mutableStateOf<Card?>(null) }
    val refresh by Refresh.v.collectAsState()
    var reload by remember { mutableIntStateOf(0) }
    LaunchedEffect(refresh, reload) {
        try {
            val r = rows(App.api.get("/api/home"))
            HomeCache.rows = r; rows = r; err = null
        } catch (e: Exception) {
            if (rows == null) err = e.message ?: "Không kết nối được máy chủ"
        }
    }
    val r = rows?.let(::phimRows)   // 1.9.0: hàng Xem tiếp của mục Phim chỉ có phim (video ở mục Video)
    when {
        r == null && err != null -> { ErrorBox(err!!) { err = null; reload++ }; return }
        r == null -> { Loading(); return }
    }
    val hero = focused ?: r!!.firstOrNull()?.items?.firstOrNull()
    // lần đầu mở: đặt con trỏ vào thẻ đầu tiên để bấm OK là chạy ngay
    if (FocusMemory.last["home"] == null) r!!.firstOrNull()?.let { row -> row.items.firstOrNull()?.let { FocusMemory.last["home"] = rowFid(rowLabel(row), it.id) } }
    val listState = rememberLazyListState()
    // 1.9.1 (mục 7, lỗi có từ 1.8.4): hàng có con trỏ luôn cuộn lên ĐẦU danh sách (sát dưới banner) -> không còn dải
    // hàng trên bị cắt lộ ra; xuống hàng dưới thì banner co lại + ảnh nền mờ đi
    var focusedRow by remember { mutableIntStateOf(0) }
    LaunchedEffect(focusedRow) { try { listState.animateScrollToItem(focusedRow) } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {} }
    val down = homeHeroCollapsed(focusedRow)
    val heroH by androidx.compose.animation.core.animateDpAsState(if (down) 0.dp else HERO_DP.dp, label = "hero")
    val heroA by androidx.compose.animation.core.animateFloatAsState(if (down) 0.35f else 1f, label = "heroA")
    val outerSpec = LocalBringIntoViewSpec.current
    Box(Modifier.fillMaxSize()) {
        // nền: ảnh ngang của phim đang chọn
        Img(hero?.backdrop, Modifier.fillMaxWidth().fillMaxHeight(0.62f).align(Alignment.TopEnd).graphicsLayer { alpha = heroA })
        Box(Modifier.fillMaxSize().background(Brush.horizontalGradient(0f to Bg, 0.45f to Color(0xCC141414), 1f to Color.Transparent)))
        Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0.35f to Color.Transparent, 0.62f to Bg)))
        Column(Modifier.fillMaxSize()) {
            TopBar(nav)
            HeroInfo(hero, Modifier.padding(start = 48.dp, top = 8.dp).height(heroH).clipToBounds().graphicsLayer { alpha = heroA })
            // chiều dọc: KHÔNG tự cuộn theo thẻ (NoScroll) – tự cuộn hàng lên đầu ở LaunchedEffect(focusedRow);
            // trong từng hàng trả lại kiểu cuộn ngang mặc định (outerSpec)
            CompositionLocalProvider(LocalBringIntoViewSpec provides NoScroll) {
                // đệm dưới lớn: hàng cuối cũng cuộn lên được tới đầu (không để hàng trên bị cắt ở cuối trang)
                LazyColumn(state = listState, contentPadding = PaddingValues(top = 8.dp, bottom = HOME_TAIL_DP.dp)) {
                    itemsIndexed(r!!, key = { _, it -> it.key }) { idx, row ->
                        CompositionLocalProvider(LocalBringIntoViewSpec provides outerSpec) {
                            Box(Modifier.onFocusChanged { if (it.hasFocus) focusedRow = idx }) {
                                CardRow(rowLabel(row), row.items, row.wide, "home", onFocus = { focused = it }, onMore = moreOf(row, nav)) { c ->
                                    val res = c.resume
                                    if (row.key == "continue" && res != null) play(c.id, res.episodeId, res.position, c.name)
                                    else if (c.yt != null) play(c.id, null, null, c.name)   // video: phát luôn, không mở trang chi tiết
                                    else nav.go(Screen.Detail(c.id))
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun TopBar(nav: Nav) {
    // 1.9.3: chữ "HGVM" đứng NGOÀI phần cuộn ngang (trước đây cuộn theo nút -> chữ H bị cắt sau khi bấm "Video")
    Row(Modifier.padding(start = 48.dp, top = 20.dp), verticalAlignment = Alignment.CenterVertically) {
    Text("HGVM", color = Red, fontSize = 24.sp, fontWeight = FontWeight.Black, modifier = Modifier.padding(end = 18.dp))
    // cuộn ngang được: nhiều nút + nút Cập nhật vẫn không tràn trên màn hình nhỏ
    Row(Modifier.horizontalScroll(rememberScrollState()).padding(end = 48.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
        Pill("Tìm kiếm") { nav.go(Screen.Search) }
        Pill("Phim lẻ") { nav.go(Screen.Browse("movie", "Phim lẻ")) }
        Pill("Phim bộ") { nav.go(Screen.Browse("tv", "Phim bộ")) }
        Pill("Khám phá") { nav.go(Screen.Explore) }
        Pill("Video") { nav.switchTo(AppSection.Video) }   // 1.9.0: mục Video (không tên/logo thương hiệu)
        Pill("Yêu cầu phim") { nav.go(Screen.Requests()) }
        Pill("Danh sách") { nav.go(Screen.MyList) }
        Spacer(Modifier.width(24.dp))
        val upd by Updater.available.collectAsState()
        upd?.let { u -> Pill("⬆ Cập nhật ${u.optString("version_name")}") { Updater.dismissed.value = false } }
        val nProfiles by Profiles.count.collectAsState()
        val who by Profiles.current.collectAsState()
        if (nProfiles > 1) Pill("👤 ${who ?: "Hồ sơ"}") { nav.go(Screen.Profiles) }
        Pill("Cài đặt") { nav.go(Screen.Settings) }
    }
    }
}

@Composable
fun HeroInfo(c: Card?, modifier: Modifier) {
    Column(modifier.width(560.dp)) {
        if (c == null) return@Column
        Text(c.name, fontSize = 30.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 2, overflow = TextOverflow.Ellipsis)
        Spacer(Modifier.height(6.dp))
        MetaLine(listOf(c.year?.toString(), c.rating?.let { "★ %.1f".format(it) }, c.quality,
            c.episodes?.let { "$it tập" }, c.genres.take(3).joinToString(" · ")))
        c.resume?.label?.let { Text("Đang xem: $it", color = Color.LightGray, fontSize = 14.sp, modifier = Modifier.padding(top = 6.dp)) }
    }
}

/** "Xem tất cả" của hàng trang chủ (theo link trên web) -> màn tương ứng; null = hàng không có trang riêng. */
fun moreOf(row: Row, nav: Nav): (() -> Unit)? {
    val link = row.link ?: return null
    if (link == "/hot") return { nav.go(Screen.Hot) }
    if (link == "/youtube") return { nav.switchTo(AppSection.Video) }
    if (!link.startsWith("/browse?")) return null
    val q = link.substringAfter('?').split('&').mapNotNull { p -> p.split('=', limit = 2).takeIf { it.size == 2 }?.let { it[0] to java.net.URLDecoder.decode(it[1], "UTF-8") } }.toMap()
    val kind = q["kind"] ?: row.items.firstOrNull()?.kind ?: return null
    if (kind != "movie" && kind != "tv") return null
    return { nav.go(Screen.Browse(kind, row.title, q["sort"] ?: "updated", q["category"])) }
}

// ================= Đang hot trên các nền tảng (Xem tất cả) =================
@Composable
fun HotScreen(nav: Nav) {
    var secs by remember { mutableStateOf<List<Pair<String, List<Card>>>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    LaunchedEffect(reload) {
        try {
            secs = App.api.get("/api/hot").optJSONArray("sections").objs()
                .map { it.optString("title") to cards(it.optJSONArray("items")) }.filter { it.second.isNotEmpty() }
        } catch (e: Exception) { err = e.message ?: "Không kết nối được máy chủ" }
    }
    val s = secs
    when {
        s == null && err != null -> { ErrorBox(err!!) { err = null; reload++ }; return }
        s == null -> { Loading(); return }
    }
    // mở lần đầu: con trỏ ở thẻ đầu tiên (Back từ trang phim thì về đúng thẻ cũ)
    if (FocusMemory.last["hot"] == null) s!!.firstOrNull()?.let { (t, l) -> l.firstOrNull()?.let { FocusMemory.last["hot"] = rowFid(t, it.id) } }
    LazyColumn(contentPadding = PaddingValues(top = 24.dp, bottom = 48.dp)) {
        item {
            Text("Đang hot trên các nền tảng", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White,
                modifier = Modifier.padding(start = 48.dp, bottom = 16.dp))
        }
        items(s!!, key = { it.first }) { (title, list) ->
            CardRow(title, list, false, "hot", onFocus = {}) { c -> nav.go(Screen.Detail(c.id)) }
        }
        if (s.isEmpty()) item { Text("Chưa có dữ liệu bảng xếp hạng.", color = Color.Gray, modifier = Modifier.padding(start = 48.dp)) }
    }
}

// ================= Duyệt theo loại + danh mục =================
@Composable
fun BrowseScreen(kind: String, title: String, nav: Nav, sort0: String = "updated", cat0: String? = null) {
    // link = mục đặc biệt (Chiếu Rạp: phim ra rạp 12 tháng, /api/theatrical) – không lọc theo thư mục
    data class Cat(val slug: String?, val name: String, val link: Boolean = false)
    var cats by remember { mutableStateOf(listOf(Cat(null, "Tất cả"))) }
    var cat by rememberSaveable { mutableStateOf(cat0) }
    var sort by rememberSaveable { mutableStateOf(sort0) }
    LaunchedEffect(Unit) {
        try {
            val a = App.api.get("/api/categories").optJSONArray("categories").objs()
                .filter { it.optString("kind") == kind }
            cats = listOf(Cat(null, "Tất cả")) + a.map { Cat(it.optString("slug"), it.optString("name"), it.has("link")) }
        } catch (_: Exception) {}
    }
    val theatrical = cats.any { it.link && it.slug == cat }
    val path = if (theatrical) "/api/theatrical" else buildString {
        append("/api/titles?kind=$kind&sort=$sort")
        cat?.let { append("&category=$it") }
    }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.padding(start = 48.dp, top = 24.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(end = 24.dp))
            if (theatrical) Text("Phim ra rạp 12 tháng gần đây – phim chưa có bấm vào để yêu cầu", color = Color.Gray, fontSize = 14.sp)
            else listOf("updated" to "Mới cập nhật", "added" to "Mới thêm", "rating" to "Đánh giá cao", "year" to "Năm").forEach { (k, l) ->
                Chip(l, sort == k) { sort = k }
            }
        }
        LazyRow(contentPadding = PaddingValues(horizontal = 48.dp), horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.padding(bottom = 12.dp)) {
            items(cats, key = { it.slug ?: "_all" }) { c -> Chip(c.name, cat == c.slug) { cat = c.slug } }
        }
        // Chiếu Rạp (cả danh sách về trong 1 trang): phim đã có lên trên, phim chưa có xuống dưới, giữ thứ tự ngày ra rạp
        key2(path) { PagedGrid(path, "browse:$kind", nav, if (theatrical) { l -> l.sortedBy { it.external } } else null) }
    }
}

@Composable
private fun key2(k: String, content: @Composable () -> Unit) = androidx.compose.runtime.key(k) { content() }

@Composable
fun Chip(text: String, selected: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Button(onClick = onClick, contentPadding = PaddingValues(horizontal = 14.dp, vertical = 4.dp),
        colors = if (selected) ButtonDefaults.colors(containerColor = Color.White, contentColor = Color.Black)
        else ButtonDefaults.colors(containerColor = Color(0xFF2A2A2A), contentColor = Color.White),
        modifier = modifier.padding(end = 6.dp)) { Text(text, fontSize = 13.sp) }
}

/** Lưới poster có phân trang (/api/titles?...&page=N). */
@Composable
fun PagedGrid(path: String, screen: String, nav: Nav, order: ((List<Card>) -> List<Card>)? = null) {
    val items = remember { mutableStateListOf<Card>() }
    var page by remember { mutableIntStateOf(0) }
    var total by remember { mutableIntStateOf(-1) }
    var loading by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    fun more() {
        if (loading || (total >= 0 && items.size >= total)) return
        loading = true
        scope.launch {
            try {
                val sep = if (path.contains('?')) "&" else "?"
                val j = App.api.get("$path${sep}page=${page + 1}&size=48")
                val new = cards(j.optJSONArray("items")).filter { n -> items.none { it.id == n.id } }
                items.addAll(order?.invoke(new) ?: new); page++; total = j.optInt("total", items.size); err = null
            } catch (e: Exception) { err = e.message }
            loading = false
        }
    }
    LaunchedEffect(Unit) { more() }
    val state = rememberLazyGridState()
    val nearEnd by remember { derivedStateOf { (state.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0) > items.size - 16 } }
    LaunchedEffect(nearEnd, items.size) { if (nearEnd) more() }
    if (items.isEmpty()) {
        if (err != null) ErrorBox(err!!) { err = null; more() } else if (loading || total < 0) Loading() else
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { Text("Chưa có phim nào", color = Color.Gray) }
        return
    }
    val allYt = items.all { it.yt != null || it.wide }   // danh mục Âm nhạc / Video YouTube: lưới thẻ ngang 16:9
    LazyVerticalGrid(columns = GridCells.Adaptive(if (allYt) 250.dp else 140.dp), state = state,
        contentPadding = PaddingValues(start = 48.dp, end = 48.dp, top = 8.dp, bottom = 48.dp),
        horizontalArrangement = Arrangement.spacedBy(14.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        items(items, key = { it.id }) { c -> PosterCard(c, screen) { nav.go(Screen.Detail(it.id)) } }
    }
}

// ================= Danh sách của tôi =================
@Composable
fun MyListScreen(nav: Nav) {
    var items by remember { mutableStateOf<List<Card>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    val refresh by Refresh.v.collectAsState()
    LaunchedEffect(refresh) {
        try { items = cards(App.api.get("/api/watchlist").optJSONArray("items")) } catch (e: Exception) { err = e.message }
    }
    Column(Modifier.fillMaxSize()) {
        Text("Danh sách của tôi", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White,
            modifier = Modifier.padding(start = 48.dp, top = 24.dp, bottom = 12.dp))
        val l = items
        when {
            l == null && err != null -> ErrorBox(err!!) { err = null; Refresh.bump() }
            l == null -> Loading()
            l.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("Chưa có phim nào. Mở một phim và chọn \"Thêm vào danh sách\".", color = Color.Gray)
            }
            else -> {
                // vào lần đầu (chưa nhớ thẻ nào / thẻ đã bị gỡ): chọn sẵn thẻ đầu, khỏi phải bấm phím mới thấy focus
                val firstFr = remember { FocusRequester() }
                LaunchedEffect(l) {
                    if (l.none { it.id == FocusMemory.last["mylist"] }) { delay(50); try { firstFr.requestFocus() } catch (_: Exception) {} }
                }
                LazyVerticalGrid(columns = GridCells.Adaptive(140.dp),
                    contentPadding = PaddingValues(start = 48.dp, end = 48.dp, top = 8.dp, bottom = 48.dp),
                    horizontalArrangement = Arrangement.spacedBy(14.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                    itemsIndexed(l, key = { _, c -> c.id }) { i, c ->
                        PosterCard(c, "mylist", modifier = if (i == 0) Modifier.focusRequester(firstFr) else Modifier) { nav.go(Screen.Detail(it.id)) }
                    }
                }
            }
        }
    }
}

// ================= Tìm kiếm =================
@Composable
fun SearchScreen(nav: Nav) {
    var q by rememberSaveable { mutableStateOf("") }
    var items by remember { mutableStateOf<List<Card>>(emptyList()) }
    var searching by remember { mutableStateOf(false) }
    val fr = remember { FocusRequester() }
    val firstFr = remember { FocusRequester() }
    val fm = LocalFocusManager.current
    val kb = LocalSoftwareKeyboardController.current
    LaunchedEffect(q) {
        if (q.isBlank()) { items = emptyList(); return@LaunchedEffect }
        delay(350)
        searching = true
        try {
            val j = App.api.get("/api/search?q=" + java.net.URLEncoder.encode(q, "UTF-8"))
            items = cards(j.optJSONArray("items")) + cards(j.optJSONArray("external")) // phim chưa có: thẻ "Chưa có" -> yêu cầu
        } catch (_: Exception) {}
        searching = false
    }
    LaunchedEffect(Unit) { if (q.isEmpty()) try { fr.requestFocus() } catch (_: Exception) {} }
    // 1.9.3: câu nói (nút 🎤 / phím giọng nói) -> điền ô và tìm
    val voiceHeard by VoiceSearch.heard.collectAsState()
    LaunchedEffect(voiceHeard) {
        val h = voiceHeard ?: return@LaunchedEffect
        if (h.first > VoiceSearch.phimHandled) { VoiceSearch.phimHandled = h.first; q = h.second }
    }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.padding(start = 48.dp, top = 24.dp, end = 48.dp, bottom = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("Tìm kiếm", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(end = 24.dp))
            var tfFocus by remember { mutableStateOf(false) }
            Box(Modifier.width(520.dp).background(if (tfFocus) Color(0xFF444444) else Color(0xFF2A2A2A), RoundedCornerShape(8.dp))) {
                BasicTextField(value = q, onValueChange = { q = it }, singleLine = true,
                    textStyle = TextStyle(color = Color.White, fontSize = 20.sp), cursorBrush = SolidColor(Color.White),
                    // 1.9.3: bàn phím chỉ bật khi bấm OK vào ô (không che màn hình / không chen lúc đang nghe giọng nói)
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search, showKeyboardOnFocus = false),
                    // nút Tìm trên bàn phím ảo: ẩn bàn phím, xuống kết quả
                    keyboardActions = KeyboardActions(onSearch = { kb?.hide(); if (items.isNotEmpty()) try { firstFr.requestFocus() } catch (_: Exception) {} }),
                    modifier = Modifier.fillMaxWidth().padding(14.dp).focusRequester(fr)
                        // ô nhập giữ phím ▼/▲ để dời con trỏ -> người xem kẹt ở ô tìm kiếm; chuyển thành dời focus
                        .onPreviewKeyEvent { e ->
                            if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
                            when (e.key) {
                                Key.DirectionDown -> { kb?.hide(); if (items.isNotEmpty()) try { firstFr.requestFocus(); true } catch (_: Exception) { fm.moveFocus(FocusDirection.Down) } else fm.moveFocus(FocusDirection.Down) }
                                Key.DirectionUp -> fm.moveFocus(FocusDirection.Up)
                                else -> false
                            }
                        }
                        .onFocusChanged { tfFocus = it.isFocused }
                        .okShowsKeyboard(kb),
                    decorationBox = { inner ->
                        if (q.isEmpty()) Text("Tên phim (tiếng Việt hoặc tiếng Anh)…", color = Color.Gray, fontSize = 20.sp)
                        inner()
                    })
            }
            MicButton()
            if (searching) Text("  Đang tìm…", color = Color.Gray)
        }
        if (q.isNotBlank() && items.isEmpty() && !searching) {
            Text("Không thấy phim nào khớp \"$q\"", color = Color.Gray, modifier = Modifier.padding(start = 48.dp))
            Pill("Tìm \"$q\" để yêu cầu…", Modifier.padding(start = 48.dp, top = 12.dp)) { nav.go(Screen.Requests(q.trim())) }
        }
        LazyVerticalGrid(columns = GridCells.Adaptive(140.dp),
            contentPadding = PaddingValues(start = 48.dp, top = 12.dp, end = 48.dp, bottom = 48.dp),
            horizontalArrangement = Arrangement.spacedBy(14.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            itemsIndexed(items, key = { _, c -> c.id }) { i, c ->
                PosterCard(c, "search", modifier = if (i == 0) Modifier.focusRequester(firstFr) else Modifier) { nav.go(Screen.Detail(it.id)) }
            }
        }
    }
}

@Suppress("unused")
private fun unusedJson() = JSONObject()
