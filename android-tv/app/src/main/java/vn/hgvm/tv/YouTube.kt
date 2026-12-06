package vn.hgvm.tv

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.gestures.LocalBringIntoViewSpec
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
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
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import org.json.JSONObject

const val YT_PAGE = 300   // video đã tải về: mỗi lần lấy ngần này (máy chủ trả tổng thật)
const val YT_COLS = 3     // 1.9.0: lưới video 3 cột (trước 4), chữ lớn
const val FOCUS_TRIES = 10
const val BOTTOM_PAD_DP = 96   // B6: hàng cuối đang chọn cuộn lên đủ để thấy dòng "kênh · thời gian" trên dải chân
const val FOCUS_WATCHDOG_MS = 4000L

/** B1: chó canh đặt con trỏ – chỉ khi chưa thẻ nào được chọn VÀ người xem chưa bấm phím kể từ lúc mở màn. */
fun focusWatchdog(cardFocused: Boolean, lastUserKey: Long, openedAt: Long): Boolean = !cardFocused && lastUserKey < openedAt

const val YT_CARD_DP = 268 // 1.9.0: thẻ ~ (960 - 76 thanh trái - 16 - 20 - 8 - 2x18) / 3 dp ở khung 960x540 dp

private fun fmtLen(s: Int?): String = when {
    s == null || s <= 0 -> ""
    s >= 3600 -> "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60)
    else -> "%d:%02d".format(s / 60, s % 60)
}

private val ACTIVE = setOf("pending", "approved", "downloading", "importing")

/** YouTube & Âm nhạc: tìm -> ▶ Phát (phát thẳng, không tải về) hoặc 💾 Lưu (xin tải về, quản trị duyệt). */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun YouTubeScreen(nav: Nav, playYt: (String, String, String?) -> Unit, playLib: (String, String?, Double?, String) -> Unit) {
    var q by rememberSaveable { mutableStateOf("") }
    var kind by rememberSaveable { mutableStateOf("music") }
    var res by remember { mutableStateOf<List<JSONObject>?>(null) }
    var pl by remember { mutableStateOf<JSONObject?>(null) }       // dán link danh sách phát / album -> thông tin danh sách
    var lib by remember { mutableStateOf<List<Card>>(emptyList()) }
    var all by remember { mutableStateOf<List<Card>?>(null) }      // toàn bộ video đã tải về (khi chưa gõ gì)
    var allTotal by remember { mutableIntStateOf(0) }
    var allCat by remember { mutableStateOf<String?>(null) }
    val seed = remember { kotlin.random.Random.nextInt(1, Int.MAX_VALUE) }   // xáo ngẫu nhiên, video mình yêu cầu lên đầu
    var cat by rememberSaveable { mutableStateOf("") }               // "" | am-nhac | karaoke | youtube-video
    var chans by remember { mutableStateOf<List<Pair<String, Int>>>(emptyList()) }
    var searching by remember { mutableStateOf(false) }
    // 1.9.0: ô tìm CHỈ hiện khi chọn "Tìm kiếm" ở thanh trái (hoặc đang có chữ tìm); mở mục Video vào thẳng lưới video
    var showSearch by rememberSaveable { mutableStateOf(false) }
    var menu by remember { mutableStateOf<MenuReq?>(null) }   // bảng thẻ (giữ OK / Menu / ⏯): thẻ + cách phát + FocusRequester thẻ
    val rail = LocalRail.current
    // đóng bảng: đưa con trỏ về ĐÚNG thẻ trước rồi mới gỡ bảng (không để con trỏ rơi về thanh trái – mục 1)
    fun closeMenu() { val r = menu ?: return; try { r.back.requestFocus() } catch (_: Exception) {}; menu = null }
    var hintId by remember { mutableStateOf<String?>(null) }                 // thẻ video đang có con trỏ -> gợi ý "Giữ OK"
    val contFr = remember { FocusRequester() }
    var contDone by remember { mutableStateOf(false) }
    var mine by remember { mutableStateOf<List<JSONObject>?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val fr = remember { FocusRequester() }
    var fieldFocused by remember { mutableStateOf(false) }
    val listState = androidx.compose.foundation.lazy.rememberLazyListState()
    val firstFr = remember { FocusRequester() }
    val libFr = remember { FocusRequester() }
    val fm = androidx.compose.ui.platform.LocalFocusManager.current
    val kb = androidx.compose.ui.platform.LocalSoftwareKeyboardController.current
    LaunchedEffect(reload) { try { mine = App.api.get("/api/yt/requests").optJSONArray("items").objs() } catch (_: Exception) {} }
    // 1.9.0: hàng "Xem tiếp" (thẻ video của hàng continue /api/home); đọc lại mỗi lần quay về từ trình phát (Refresh)
    var cont by remember { mutableStateOf<List<Card>>(emptyList()) }
    val refresh by Refresh.v.collectAsState()
    LaunchedEffect(refresh) {
        try { cont = continueVideos(rows(App.api.get("/api/home"))) }
        catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
        contDone = true
        YtLater.load()
    }
    LaunchedEffect(cat, reload) {
        try {
            if (cat == "phim-bo") {   // phim bộ gom từ video YouTube/Facebook: mở trang phim bộ
                all = cards(App.api.get("/api/titles?category=phim-bo-online&size=96").optJSONArray("items")).also { allTotal = it.size }; allCat = cat
            } else {
                val j = App.api.get("/api/search?yt=1&cat=$cat&order=mix&seed=$seed&limit=$YT_PAGE&offset=0")
                chans = j.optJSONArray("channels").objs().map { it.optString("name") to it.optInt("n") }
                all = cards(j.optJSONArray("items")).also { allTotal = j.optInt("total", it.size) }; allCat = cat
            }
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) { if (all == null) all = emptyList() }
    }
    LaunchedEffect(q) {
        if (q.isBlank()) { res = null; lib = emptyList(); return@LaunchedEffect }
        delay(700)
        searching = true
        msg = null
        val t = q.trim()
        val isLink = Regex("youtu\\.?be|facebook\\.com|fb\\.watch|^[\\w-]{11}$").containsMatchIn(t)
        lib = if (isLink) emptyList() else try {
            cards(App.api.get("/api/search?yt=1&q=" + java.net.URLEncoder.encode(t, "UTF-8")).optJSONArray("items")).take(12)
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) { emptyList() }
        pl = null
        res = try {
            val j = App.api.get("/api/yt/search?q=" + java.net.URLEncoder.encode(t, "UTF-8"))
            pl = j.optJSONObject("playlist")
            j.optJSONArray("items").objs()
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message; emptyList() }
        searching = false
    }
    // 1.9.0: mở lần đầu: KHÔNG focus ô tìm (không bật bàn phím) – con trỏ vào thẻ đầu (Xem tiếp, không có thì lưới);
    // quay lại (từ trang kênh, trình phát…): về thẻ / kênh vừa chọn (rememberFocus "youtube")
    // 1.9.2 (B1): chờ dữ liệu (tối đa 15 s), rồi thử lại tới khi một thẻ THẬT SỰ nhận con trỏ (thẻ có thể chưa kịp vẽ)
    var cardFocused by remember { mutableStateOf(false) }
    var searchOwnsFocus by remember { mutableStateOf(false) }   // 1.9.3: vừa chọn "Tìm kiếm" -> không tự đưa con trỏ về thẻ
    suspend fun focusFirst() {
        kotlinx.coroutines.withTimeoutOrNull(15_000) { androidx.compose.runtime.snapshotFlow { all != null && contDone }.first { it } }
        repeat(FOCUS_TRIES) {
            delay(120)
            if (searchOwnsFocus) return
            try { if (cont.isNotEmpty() && cat == "") contFr.requestFocus() else libFr.requestFocus() } catch (_: Exception) {}
            delay(80)
            if (cardFocused) return
        }
    }
    val openedAt = remember { android.os.SystemClock.uptimeMillis() }
    LaunchedEffect(Unit) { if (FocusMemory.last["youtube"] == null) focusFirst() }
    // dự phòng: 4 s sau khi vào mục Video mà chưa thẻ nào được chọn và người xem chưa bấm phím -> đặt con trỏ khi dữ liệu về
    LaunchedEffect(Unit) {
        delay(FOCUS_WATCHDOG_MS)
        if (focusWatchdog(cardFocused, KeyGate.lastUserKey, openedAt)) focusFirst()
    }
    // thanh trái "Tìm kiếm" -> hiện ô tìm rồi đặt con trỏ vào (bàn phím ảo của TV bật khi ô nhận focus)
    val searchSignal = rememberSearchSignal()
    // chỉ lệnh MỚI (màn này tạo lại khi quay từ Xem sau/Đã xem thì không mở lại ô tìm theo lệnh cũ)
    // 1.9.3 (lỗi "ô tìm không hiện"): ô tìm là mục ĐẦU của danh sách lười. Đã cuộn xuống lưới thì mục đầu KHÔNG được dựng ->
    // fr.requestFocus() lỗi (bị nuốt), ô tìm không thấy. ("Đã xem" đúng vì màn này dựng lại từ đầu, chưa cuộn.)
    // Sửa: hiện ô -> cuộn về đầu -> thử lại tới khi ô THẬT SỰ nhận con trỏ. Bàn phím KHÔNG tự bật (chỉ khi bấm OK vào ô).
    LaunchedEffect(searchSignal) {
        if (takeSignal(searchSignal, VideoNav.searchHandled)) {
            VideoNav.searchHandled = searchSignal
            searchOwnsFocus = true; showSearch = true
            openSearchField(listState, { fieldFocused }) { fr.requestFocus() }
            if (VoiceSearch.wantVoice) { VoiceSearch.wantVoice = false; VoiceSearch.start() }
        }
    }
    // 1.9.3: kết quả nói (nút 🎤 / phím giọng nói) -> điền ô tìm và tìm luôn
    val voiceHeard by VoiceSearch.heard.collectAsState()
    LaunchedEffect(voiceHeard) {
        val h = voiceHeard ?: return@LaunchedEffect
        if (h.first > VoiceSearch.videoHandled) { VoiceSearch.videoHandled = h.first; showSearch = true; searchOwnsFocus = true; q = h.second }
    }
    // thanh trái "Trang chủ" -> đóng ô tìm, về "Tất cả", con trỏ ở thẻ đầu
    val homeSignal = rememberHomeSignal()
    LaunchedEffect(homeSignal) {
        if (takeSignal(homeSignal, VideoNav.homeHandled)) {
            VideoNav.homeHandled = homeSignal; kb?.hide(); showSearch = false; searchOwnsFocus = false; q = ""; cat = ""; focusFirst()
        }
    }
    fun videoFocus(c: Card, f: Boolean) {
        if (f) { cardFocused = true; hintId = if (c.yt != null) c.id else null } else if (hintId == c.id) hintId = null
    }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ }
        catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
    }
    val asked = mine?.filter { it.optString("status") in ACTIVE }?.associateBy { it.optString("yt_id") } ?: emptyMap()
    Box(Modifier.fillMaxSize()) {
    CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
        LazyColumn(state = listState, modifier = Modifier.padding(bottom = HINT_BAR_DP.dp),
            contentPadding = PaddingValues(start = 16.dp, end = 20.dp, top = 20.dp, bottom = BOTTOM_PAD_DP.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            // danh sách video YouTube (kết quả tìm / video của kênh): ▶ Phát + 💾 Lưu
            fun androidx.compose.foundation.lazy.LazyListScope.ytList(list: List<JSONObject>, pfx: String, first: FocusRequester?) {
                itemsIndexed(list, key = { _, it -> pfx + it.optString("yt_id") }) { idx, it ->
                    YtVideo(it, asked, if (idx == 0 && first != null) Modifier.focusRequester(first) else Modifier,
                        { a, b, c -> YtQueue.videos(list, idx, if (pfx == "y") "Kết quả tìm \"${q.trim()}\"" else "Danh sách"); playYt(a, b, c) },
                        { a, b, c, d -> YtQueue.videos(list, idx, if (pfx == "y") "Kết quả tìm \"${q.trim()}\"" else "Danh sách"); playLib(a, b, c, d) }, kind) { save(it) }
                }
            }
            item {
                if (showSearch || q.isNotBlank()) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(bottom = 6.dp)) {
                    var tfFocus by remember { mutableStateOf(false) }
                    Box(Modifier.width(560.dp).background(if (tfFocus) Color(0xFF444444) else Color(0xFF2A2A2A), RoundedCornerShape(8.dp))) {
                        BasicTextField(value = q, onValueChange = { q = it }, singleLine = true,
                            textStyle = TextStyle(color = Color.White, fontSize = 22.sp), cursorBrush = SolidColor(Color.White),
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search, showKeyboardOnFocus = false),
                            keyboardActions = KeyboardActions(onSearch = { kb?.hide(); try { if (lib.isNotEmpty() || (q.isBlank() && !all.isNullOrEmpty())) libFr.requestFocus() else if (!res.isNullOrEmpty()) firstFr.requestFocus() } catch (_: Exception) {} }),
                            modifier = Modifier.fillMaxWidth().padding(16.dp).focusRequester(fr).backTarget()
                                .onFocusChanged { tfFocus = it.isFocused; fieldFocused = it.isFocused }
                                .okShowsKeyboard(kb)
                                .tvFieldNav {
                                    try { if (lib.isNotEmpty() || (q.isBlank() && !all.isNullOrEmpty())) libFr.requestFocus() else if (!res.isNullOrEmpty()) firstFr.requestFocus() else return@tvFieldNav false; true }
                                    catch (_: Exception) { false }
                                },
                            decorationBox = { inner ->
                                if (q.isEmpty()) Text("🔍  Tìm video, bài hát, ca sĩ", color = Color.Gray, fontSize = 22.sp)
                                inner()
                            })
                    }
                    MicButton()
                    if (searching) Text("  Đang tìm…", color = Color.Gray)
                }
                if (q.isNotBlank()) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                    Text("Lưu vào: ", color = Color.Gray, fontSize = 14.sp)
                    Chip("Âm nhạc", kind == "music") { kind = "music" }
                    Chip("Karaoke", kind == "karaoke") { kind = "karaoke" }
                    Chip("Video", kind == "video") { kind = "video" }
                } else {
                    // thanh chip lọc kiểu YouTube: mục + kênh (avatar)
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                        BigChip("Tất cả", cat == "", Modifier.backTarget()) { cat = "" }
                        BigChip("Âm nhạc", cat == "am-nhac", Modifier.backTarget()) { cat = "am-nhac" }
                        BigChip("Karaoke", cat == "karaoke", Modifier.backTarget()) { cat = "karaoke" }
                        BigChip("Video", cat == "youtube-video", Modifier.backTarget()) { cat = "youtube-video" }
                        BigChip("Video nhiều tập", cat == "phim-bo", Modifier.backTarget()) { cat = "phim-bo" }
                        if (chans.isNotEmpty() && cat != "phim-bo") {
                            Box(Modifier.padding(horizontal = 8.dp).width(1.dp).height(24.dp).background(Color(0xFF444444)))
                            val (chSt, chMod) = rememberRowRestore("youtube", chans.map { "ch:" + it.first })
                            LazyRow(state = chSt, modifier = chMod, horizontalArrangement = Arrangement.spacedBy(2.dp), contentPadding = PaddingValues(vertical = 4.dp)) {
                                items(chans, key = { "ch:" + it.first }) { (name, _) ->
                                    Button(onClick = { nav.go(Screen.YtChannel(name)) }, contentPadding = PaddingValues(start = 4.dp, end = 14.dp, top = 3.dp, bottom = 3.dp),
                                        colors = ButtonDefaults.colors(containerColor = Color(0xFF2A2A2A), contentColor = Color.White),
                                        modifier = Modifier.padding(end = 6.dp).rememberFocus("youtube", "ch:$name")) {
                                        ChanAvatar(name, 28)
                                        Text(name, fontSize = 17.sp, maxLines = 1, modifier = Modifier.padding(start = 8.dp))
                                    }
                                }
                            }
                        }
                    }
                }
                msg?.let { Text(it, color = Color(0xFF7EE787), modifier = Modifier.padding(top = 6.dp)) }
            }
            if (q.isBlank() && cat == "" && cont.isNotEmpty()) item(key = "cont") {
                Column(Modifier.padding(top = 6.dp)) {
                    Text("Xem tiếp", fontSize = 24.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(bottom = 6.dp))
                    val (cSt, cMod) = rememberRowRestore("youtube", cont.map { "cont/" + it.id })
                    LazyRow(state = cSt, modifier = cMod, horizontalArrangement = Arrangement.spacedBy(18.dp), contentPadding = PaddingValues(vertical = 10.dp, horizontal = 4.dp)) {
                        itemsIndexed(cont, key = { _, c -> "cont/" + c.id }) { i, c ->
                            // video đã lưu: phát tiếp đúng chỗ (máy chủ nhớ vị trí); phim bộ gom từ video: mở trang tập
                            val open = { if (c.yt != null) { YtQueue.cards(cont, i, "Xem tiếp"); playLib(c.id, null, null, c.name) } else nav.go(Screen.Detail(c.id)) }
                            YtCard(c, "youtube", modifier = if (i == 0) Modifier.focusRequester(contFr) else Modifier, fid = "cont/" + c.id,
                                width = YT_CARD_DP.dp, big = true, onFocusChange = ::videoFocus, left = if (i == 0) rail else null,
                                onMenu = if (c.yt != null) ({ _: Card, fr: FocusRequester -> menu = MenuReq(c, open, fr) }) else null) { open() }
                        }
                    }
                }
            }
            if (lib.isNotEmpty()) item {
                Column {
                    Text("Đã lưu trên web", fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.padding(bottom = 8.dp))
                    val (libSt, libMod) = rememberRowRestore("youtube", lib.map { it.id })
                    LazyRow(state = libSt, modifier = libMod, horizontalArrangement = Arrangement.spacedBy(14.dp), contentPadding = PaddingValues(vertical = 14.dp, horizontal = 6.dp)) {
                        itemsIndexed(lib, key = { _, c -> "l" + c.id }) { i, c ->
                            YtCard(c, "youtube", modifier = if (i == 0) Modifier.focusRequester(libFr) else Modifier) {
                                YtQueue.cards(lib, i, "Đã lưu"); playLib(it.id, null, null, it.name) }
                        }
                    }
                    val p = pl
                    if (res != null && p != null) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 12.dp)) {
                        Text("☰ ${p.optString("title")} · ${p.optString("channel")} · ${p.optInt("count")} video", fontSize = 18.sp,
                            fontWeight = FontWeight.SemiBold, color = Color.White, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false).padding(end = 16.dp))
                        Pill("Mở danh sách · 💾 Lưu cả danh sách") { nav.go(Screen.YtPlaylist(p.optString("id"), p.optString("title"), "")) }
                    }
                    else if (res != null) Text("Tìm trên mạng", fontSize = 20.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.padding(top = 12.dp))
                }
            }
            res?.let { list ->
                if (list.isEmpty() && !searching) item { Text("Không tìm thấy trên mạng.", color = Color.Gray, fontSize = 18.sp) }
                ytList(list, "y", firstFr)
            }
            if (q.isBlank()) {
                val a = all
                if (a != null && a.isNotEmpty()) item {
                    Text(if (cat == "phim-bo") "${a.size} video nhiều tập" else "${maxOf(allTotal, a.size)} video đã lưu", color = Color.Gray, fontSize = 17.sp)
                }
                when {
                    a == null -> item { Text("Đang tải…", color = Color.Gray) }
                    a.isEmpty() -> item { Text(if (cat == "phim-bo") "Chưa có video nhiều tập nào." else "Chưa có video nào được tải về.", color = Color.Gray) }
                    else -> itemsIndexed(a.chunked(YT_COLS), key = { i, _ -> "a$cat-$i" }) { ri, row ->
                        // 1.9.0: lưới 3 cột, thẻ chiếm đều bề ngang, chữ lớn
                        Row(horizontalArrangement = Arrangement.spacedBy(18.dp), modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp, horizontal = 4.dp)) {
                            row.forEachIndexed { ci, c ->
                                val open = { if (cat == "phim-bo") nav.go(Screen.Detail(c.id))
                                    else { YtQueue.cards(a, ri * YT_COLS + ci, "Đã tải về"); playLib(c.id, null, null, c.name) } }
                                YtCard(c, "youtube", modifier = Modifier.weight(1f)
                                    .then(if (ri == 0 && ci == 0) Modifier.focusRequester(libFr) else Modifier),
                                    width = androidx.compose.ui.unit.Dp.Unspecified, big = true, onFocusChange = ::videoFocus, left = if (ci == 0) rail else null,
                                    onMenu = if (c.yt != null && cat != "phim-bo") ({ _: Card, fr: FocusRequester -> menu = MenuReq(c, open, fr) }) else null) { open() }
                            }
                            repeat(YT_COLS - row.size) { Box(Modifier.weight(1f)) }
                        }
                    }
                }
                if (a != null && a.isNotEmpty() && a.size < allTotal && allCat == cat) item(key = "amore$cat") {
                    LaunchedEffect(cat, a.size) {   // xuống gần cuối -> tải thêm trang sau
                        while (true) try {
                            val j = App.api.get("/api/search?yt=1&cat=$cat&order=mix&seed=$seed&limit=$YT_PAGE&offset=${a.size}")
                            val l = cards(j.optJSONArray("items"))
                            if (allCat == cat && all === a) { all = a + l; allTotal = if (l.isEmpty()) a.size else j.optInt("total", allTotal) }
                            break
                        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) { delay(3000) }
                    }
                    Text("Đang tải thêm…", color = Color.Gray, modifier = Modifier.padding(6.dp))
                }
            }
            val m = mine?.filter { it.optString("status") != "ready" }
            if (!m.isNullOrEmpty()) item { Text("Yêu cầu lưu của bạn", fontSize = 20.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.padding(top = 18.dp)) }
            when {
                m.isNullOrEmpty() -> {}
                else -> items(m, key = { "r" + it.optInt("id") }) { r ->
                    val tid = r.str("title_id")
                    val st = r.optString("status")
                    val ready = st == "ready" && tid != null
                    val sub = listOfNotNull(r.optString("kind_vi").ifEmpty { "Video" }, r.str("channel"),
                        if (st == "error") r.str("error") else null).joinToString(" · ")
                    YtRow(r.str("thumb"), r.optString("title"), sub,
                        if (ready) "▶  Phát" else (r.optString("status_vi").ifEmpty { st } +
                            (if (st == "downloading" && r.optDouble("progress", 0.0) > 0) " ${r.optDouble("progress").toInt()}%" else "")),
                        null, onPlay = { if (ready) playLib(tid!!, null, null, r.optString("title")) else reload++ }, onSave = {})
                }
            }
        }
    }
    // dải chân màn RIÊNG (nội dung kết thúc phía trên dải – gợi ý không đè chữ thẻ, mục 6)
    Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth().height(HINT_BAR_DP.dp).background(Color(0xFF141414)),
        contentAlignment = Alignment.Center) {
        if (hintId != null && menu == null) LongPressHint()
    }
    menu?.let { m -> VideoMenu(m.card, nav, onPlay = { m.open() }, onDismiss = { closeMenu() }) }
    }
}

/** Một video YouTube (kết quả tìm / video của kênh / danh sách phát): ▶ Phát (hoặc bản đã lưu) + 💾 Lưu. */
@Composable
fun YtVideo(it: JSONObject, asked: Map<String, JSONObject>, modifier: Modifier, playYt: (String, String, String?) -> Unit,
            playLib: (String, String?, Double?, String) -> Unit, kind: String = "video", save: () -> Unit) {
    val vid = it.optString("yt_id")
    val avail = it.str("available")
    val a = asked[vid]
    val live = it.optBoolean("live")
    val blocked = live || tooLong(it, kind)
    val fb = it.optString("site") == "fb" && avail == null   // video Facebook chưa lưu: chỉ lưu được, chưa phát tạm
    val series = avail != null && it.optBoolean("series")    // đã thành tập của phim bộ -> mở trang bộ
    val sub = listOfNotNull(it.str("channel")?.let { c -> if (it.optBoolean("official")) "$c ✓" else c },
        fmtLen(it.int("duration")).ifEmpty { null },
        it.int("views")?.takeIf { v -> v > 0 }?.let { v -> fmtViews(v) + " lượt xem" },
        if (it.optBoolean("live")) "Đang trực tiếp" else null,
        when { it.str("ai") != null -> "⚠ Có thể là nhạc AI"; it.optBoolean("ai_channel") -> "⚠ Kênh có nhạc AI"; else -> null })
        .joinToString(" · ")
    val saveLabel = when {
        series -> "✓ Trong phim bộ"
        avail != null -> "✓ Đã lưu"
        a != null -> a.optString("status_vi").ifEmpty { "Đã gửi" }
        it.optBoolean("requested") -> "Đã có người lưu"
        blocked -> null
        else -> "💾 Lưu"
    }
    YtRow(it.str("thumb"), it.optString("title"), sub,
        when { live -> "Không phát được"; series -> "Mở phim bộ ›"; avail != null -> "▶  Phát (đã lưu)"; fb -> "Facebook"
               blocked -> "Quá dài"; else -> "▶  Phát" }, saveLabel,
        modifier,
        onPlay = {
            when {
                series -> OpenTitle.go(avail!!)
                avail != null -> playLib(avail, null, null, it.optString("title"))
                !live && !fb -> playYt(vid, it.optString("title"), it.str("channel"))
            }
        },
        onSave = { if (avail == null && a == null && !it.optBoolean("requested") && !blocked) save() })
}

/** 227000 -> "227 N", 9100 -> "9,1 N", 1500000 -> "1,5 Tr" (kiểu YouTube tiếng Việt). */
fun fmtViews(v: Int): String {
    fun f(x: Double) = if (x >= 100 || x == Math.floor(x)) x.toLong().toString() else "%.1f".format(x).replace('.', ',').removeSuffix(",0")
    return when {
        v >= 1_000_000 -> f(v / 1_000_000.0) + " Tr"
        v >= 1_000 -> f(v / 1_000.0) + " N"
        else -> v.toString()
    }
}

/** Mục Video nhận video tới 24 giờ (phim tổng hợp nhiều mùa), Âm nhạc/Karaoke dưới 4 giờ – giống web. */
fun tooLong(it: JSONObject, kind: String) = it.optBoolean("too_long") || (it.optBoolean("long") && kind != "video")

/** Mở trang phim (video đã thành tập phim bộ) – MainActivity gán. */
object OpenTitle { var go: (String) -> Unit = {} }

/** Gửi yêu cầu lưu (tải về máy chủ) -> câu báo cho người dùng. */
suspend fun ytSave(it: JSONObject, kind: String): String {
    val body = JSONObject().put("kind", kind).put("yt_id", it.optString("yt_id")).put("title", it.optString("title"))
        .put("channel", it.optString("channel")).put("duration", it.optInt("duration")).put("live", it.optBoolean("live"))
    it.str("ai")?.let { a -> body.put("ai", a) }
    if (it.optString("site") == "fb") it.str("thumb")?.let { t -> body.put("thumb", t) }   // Facebook: ảnh lấy lúc đọc link
    val r = App.api.post("/api/yt/requests", body)
    return if (r.optBoolean("auto")) "Đang tải \"${it.optString("title")}\"" else "Đã gửi – chờ quản trị duyệt: \"${it.optString("title")}\""
}

@Composable
fun YtRow(thumb: String?, title: String, sub: String, action: String, save: String?, modifier: Modifier = Modifier,
                  onPlay: () -> Unit, onSave: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
        Button(onClick = onPlay, modifier = modifier.weight(1f), shape = ButtonDefaults.shape(RoundedCornerShape(10.dp)),
            scale = ButtonDefaults.scale(focusedScale = 1.01f),
            border = ButtonDefaults.border(focusedBorder = androidx.tv.material3.Border(androidx.compose.foundation.BorderStroke(2.dp, Color.White), shape = RoundedCornerShape(10.dp))),
            colors = ButtonDefaults.colors(containerColor = Color(0xFF1C1C1C), contentColor = Color.White,
                focusedContainerColor = Color(0xFF3A3A3A), focusedContentColor = Color.White),
            contentPadding = PaddingValues(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                Img(thumb, Modifier.width(128.dp).aspectRatio(16f / 9f))
                Column(Modifier.weight(1f).padding(horizontal = 14.dp)) {
                    Text(title, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    if (sub.isNotEmpty()) Text(sub, fontSize = 12.sp, color = Color(0xFFAAAAAA), maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Text(action, fontSize = 14.sp, modifier = Modifier.padding(end = 8.dp))
            }
        }
        if (save != null) {
            Button(onClick = onSave, modifier = Modifier.padding(start = 14.dp).width(170.dp),
                shape = ButtonDefaults.shape(RoundedCornerShape(10.dp)), scale = ButtonDefaults.scale(focusedScale = 1.03f),
                colors = ButtonDefaults.colors(containerColor = Color(0xFF1C1C1C), contentColor = Color.White,
                    focusedContainerColor = Color(0xFF3A3A3A), focusedContentColor = Color.White)) {
                Text(save, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}
