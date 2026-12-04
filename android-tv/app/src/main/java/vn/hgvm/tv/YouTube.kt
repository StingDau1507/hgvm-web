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
import kotlinx.coroutines.launch
import org.json.JSONObject

const val YT_PAGE = 300   // video đã tải về: mỗi lần lấy ngần này (máy chủ trả tổng thật)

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
    var mine by remember { mutableStateOf<List<JSONObject>?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val fr = remember { FocusRequester() }
    val firstFr = remember { FocusRequester() }
    val libFr = remember { FocusRequester() }
    val fm = androidx.compose.ui.platform.LocalFocusManager.current
    val kb = androidx.compose.ui.platform.LocalSoftwareKeyboardController.current
    LaunchedEffect(reload) { try { mine = App.api.get("/api/yt/requests").optJSONArray("items").objs() } catch (_: Exception) {} }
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
    // mở lần đầu: con trỏ vào ô tìm; quay lại (từ trang kênh, trình phát…): về thẻ / kênh vừa chọn (rememberFocus "youtube")
    LaunchedEffect(Unit) { if (FocusMemory.last["youtube"] == null) { delay(50); try { fr.requestFocus() } catch (_: Exception) {} } }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ }
        catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
    }
    val asked = mine?.filter { it.optString("status") in ACTIVE }?.associateBy { it.optString("yt_id") } ?: emptyMap()
    CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
        LazyColumn(contentPadding = PaddingValues(start = 48.dp, end = 48.dp, top = 24.dp, bottom = 48.dp),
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
                Row(verticalAlignment = Alignment.CenterVertically) {
                    YtLogo(24.dp)
                    Text("YouTube", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(start = 10.dp, end = 20.dp))
                    var tfFocus by remember { mutableStateOf(false) }
                    Box(Modifier.width(520.dp).background(if (tfFocus) Color(0xFF444444) else Color(0xFF2A2A2A), RoundedCornerShape(8.dp))) {
                        BasicTextField(value = q, onValueChange = { q = it }, singleLine = true,
                            textStyle = TextStyle(color = Color.White, fontSize = 18.sp), cursorBrush = SolidColor(Color.White),
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search, showKeyboardOnFocus = true),
                            keyboardActions = KeyboardActions(onSearch = { kb?.hide(); try { if (lib.isNotEmpty() || (q.isBlank() && !all.isNullOrEmpty())) libFr.requestFocus() else if (!res.isNullOrEmpty()) firstFr.requestFocus() } catch (_: Exception) {} }),
                            modifier = Modifier.fillMaxWidth().padding(12.dp).focusRequester(fr).onFocusChanged { tfFocus = it.isFocused }
                                .tvFieldNav {
                                    try { if (lib.isNotEmpty() || (q.isBlank() && !all.isNullOrEmpty())) libFr.requestFocus() else if (!res.isNullOrEmpty()) firstFr.requestFocus() else return@tvFieldNav false; true }
                                    catch (_: Exception) { false }
                                },
                            decorationBox = { inner ->
                                if (q.isEmpty()) Text("Tên bài hát, ca sĩ, video hoặc link YouTube/Facebook…", color = Color.Gray, fontSize = 18.sp)
                                inner()
                            })
                    }
                    if (searching) Text("  Đang tìm…", color = Color.Gray)
                }
                if (q.isNotBlank()) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                    Text("Lưu vào: ", color = Color.Gray, fontSize = 14.sp)
                    Chip("Âm nhạc", kind == "music") { kind = "music" }
                    Chip("Karaoke", kind == "karaoke") { kind = "karaoke" }
                    Chip("Video", kind == "video") { kind = "video" }
                } else {
                    // thanh chip lọc kiểu YouTube: mục + kênh (avatar)
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 14.dp)) {
                        Chip("Tất cả", cat == "") { cat = "" }
                        Chip("Âm nhạc", cat == "am-nhac") { cat = "am-nhac" }
                        Chip("Karaoke", cat == "karaoke") { cat = "karaoke" }
                        Chip("Video", cat == "youtube-video") { cat = "youtube-video" }
                        Chip("Phim bộ", cat == "phim-bo") { cat = "phim-bo" }
                        if (chans.isNotEmpty() && cat != "phim-bo") {
                            Box(Modifier.padding(horizontal = 8.dp).width(1.dp).height(24.dp).background(Color(0xFF444444)))
                            val (chSt, chMod) = rememberRowRestore("youtube", chans.map { "ch:" + it.first })
                            LazyRow(state = chSt, modifier = chMod, horizontalArrangement = Arrangement.spacedBy(2.dp), contentPadding = PaddingValues(vertical = 4.dp)) {
                                items(chans, key = { "ch:" + it.first }) { (name, _) ->
                                    Button(onClick = { nav.go(Screen.YtChannel(name)) }, contentPadding = PaddingValues(start = 4.dp, end = 14.dp, top = 3.dp, bottom = 3.dp),
                                        colors = ButtonDefaults.colors(containerColor = Color(0xFF2A2A2A), contentColor = Color.White),
                                        modifier = Modifier.padding(end = 6.dp).rememberFocus("youtube", "ch:$name")) {
                                        ChanAvatar(name, 22)
                                        Text(name, fontSize = 13.sp, maxLines = 1, modifier = Modifier.padding(start = 6.dp))
                                    }
                                }
                            }
                        }
                    }
                }
                msg?.let { Text(it, color = Color(0xFF7EE787), modifier = Modifier.padding(top = 6.dp)) }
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
                    else if (res != null) Text("Trên YouTube", fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.padding(top = 12.dp))
                }
            }
            res?.let { list ->
                if (list.isEmpty() && !searching) item { Text("Không tìm thấy trên YouTube.", color = Color.Gray) }
                ytList(list, "y", firstFr)
            }
            if (q.isBlank()) {
                val a = all
                if (a != null && a.isNotEmpty()) item {
                    Text(if (cat == "phim-bo") "${a.size} phim bộ" else "${maxOf(allTotal, a.size)} video đã lưu", color = Color.Gray, fontSize = 13.sp)
                }
                when {
                    a == null -> item { Text("Đang tải…", color = Color.Gray) }
                    a.isEmpty() -> item { Text(if (cat == "phim-bo") "Chưa có phim bộ nào." else "Chưa có video nào được tải về.", color = Color.Gray) }
                    else -> itemsIndexed(a.chunked(4), key = { i, _ -> "a$cat-$i" }) { ri, row ->
                        // lưới 4 cột kiểu YouTube trên TV
                        Row(horizontalArrangement = Arrangement.spacedBy(20.dp), modifier = Modifier.padding(vertical = 6.dp, horizontal = 6.dp)) {
                            row.forEachIndexed { ci, c ->
                                YtCard(c, "youtube", modifier = Modifier.width(200.dp)
                                    .then(if (ri == 0 && ci == 0) Modifier.focusRequester(libFr) else Modifier), width = 200.dp) {
                                    if (cat == "phim-bo") nav.go(Screen.Detail(it.id))
                                    else { YtQueue.cards(a, ri * 4 + ci, "Đã tải về"); playLib(it.id, null, null, it.name) } }
                            }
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
