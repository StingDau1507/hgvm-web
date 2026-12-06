package vn.hgvm.tv

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.LocalBringIntoViewSpec
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Border
import androidx.tv.material3.Card
import androidx.tv.material3.CardDefaults
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

private fun enc(s: String) = java.net.URLEncoder.encode(s, "UTF-8")

/** Yêu cầu lưu đang chờ của mình (để hiện "Chờ duyệt"… thay nút Lưu). */
private suspend fun askedMap(): Map<String, JSONObject> = try {
    App.api.get("/api/yt/requests").optJSONArray("items").objs()
        .filter { it.optString("status") in setOf("pending", "approved", "downloading", "importing") }.associateBy { it.optString("yt_id") }
} catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) { emptyMap() }

@Composable
private fun SectionTitle(t: String, top: Int = 18) =
    Text(t, fontSize = 20.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.padding(top = top.dp, bottom = 2.dp))

@Composable
private fun KindChips(kind: String, set: (String) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("Lưu vào: ", color = Color.Gray, fontSize = 14.sp)
        Chip("Âm nhạc", kind == "music") { set("music") }
        Chip("Karaoke", kind == "karaoke") { set("karaoke") }
        Chip("Video", kind == "video") { set("video") }
    }
}

/** Thẻ danh sách phát: ảnh 16:9 + tên + số video. */
@Composable
private fun PlaylistCard(p: JSONObject, screen: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Column(modifier.width(240.dp)) {
        Card(onClick = onClick, modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f).rememberFocus(screen, "pl:" + p.optString("id")),
            shape = CardDefaults.shape(RoundedCornerShape(8.dp)),
            border = CardDefaults.border(focusedBorder = Border(BorderStroke(3.dp, Color.White), shape = RoundedCornerShape(8.dp))),
            scale = CardDefaults.scale(focusedScale = 1.05f)) {
            Box(Modifier.fillMaxSize()) {
                Img(p.str("thumb"), Modifier.fillMaxSize())
                Box(Modifier.align(Alignment.CenterEnd).fillMaxHeight().fillMaxWidth(0.36f).background(Color(0xB3000000)))
                Column(Modifier.align(Alignment.CenterEnd).fillMaxWidth(0.36f), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(if (p.optString("type") == "course") "🎓" else "☰", fontSize = 22.sp, color = Color.White)
                    p.int("count")?.let { Text("$it video", fontSize = 12.sp, color = Color.White) }
                    if (p.optString("type") == "course") Text("Khoá học", fontSize = 11.sp, color = Color(0xFFCCCCCC))
                }
            }
        }
        Text(p.optString("title"), fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = Color.White, lineHeight = 17.sp,
            modifier = Modifier.padding(top = 6.dp, start = 2.dp, end = 2.dp))
    }
}

private fun LazyListScope.videoList(list: List<JSONObject>, pfx: String, label: String, asked: Map<String, JSONObject>, first: FocusRequester?,
                                    playYt: (String, String, String?) -> Unit, playLib: (String, String?, Double?, String) -> Unit,
                                    kind: String, save: (JSONObject) -> Unit) {
    itemsIndexed(list, key = { _, it -> pfx + it.optString("yt_id") }) { i, it ->
        YtVideo(it, asked, if (i == 0 && first != null) Modifier.focusRequester(first) else Modifier,
            { a, b, c -> YtQueue.videos(list, i, label); playYt(a, b, c) },
            { a, b, c, d -> YtQueue.videos(list, i, label); playLib(a, b, c, d) }, kind) { save(it) }
    }
}

/** Trang kênh YouTube (kênh của video đã tải): đã tải về · danh sách phát · toàn bộ video (mới nhất / phổ biến). */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun YtChannelScreen(name: String, nav: Nav, playYt: (String, String, String?) -> Unit, playLib: (String, String?, Double?, String) -> Unit) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var saved by remember { mutableStateOf<List<Card>>(emptyList()) }
    var savedTotal by remember { mutableIntStateOf(0) }
    val seed = remember { kotlin.random.Random.nextInt(1, Int.MAX_VALUE) }
    var asked by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var sort by rememberSaveable { mutableStateOf("new") }
    var kind by rememberSaveable { mutableStateOf("music") }
    var msg by remember { mutableStateOf<String?>(null) }
    AutoHideMsg(msg) { msg = null }
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    val firstFr = remember { FocusRequester() }
    LaunchedEffect(reload) {
        asked = askedMap()
        try {
            val j = App.api.get("/api/search?yt=1&channel=" + enc(name) + "&order=mix&seed=$seed&limit=$YT_PAGE&offset=0")
            saved = cards(j.optJSONArray("items")); savedTotal = j.optInt("total", saved.size)
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
    }
    LaunchedEffect(reload) {
        try { data = App.api.get("/api/yt/channel?channel=" + enc(name)); err = null }
        catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { if (data == null) err = e.message ?: "Lỗi" }
    }
    var focused by remember { mutableStateOf(false) }
    LaunchedEffect(saved.isNotEmpty(), data != null) {
        // lần đầu vào kênh: thẻ đầu tiên; quay lại (Back từ danh sách phát / trình phát): thẻ vừa chọn (rememberFocus)
        if (!focused && FocusMemory.last["ytch:$name"] != null) focused = true
        if (!focused && (saved.isNotEmpty() || data != null)) { delay(80); try { firstFr.requestFocus(); focused = true } catch (_: Exception) {} }
    }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
    }
    var plConfirm by remember { mutableStateOf(false) }
    var plSending by remember { mutableStateOf(false) }
    /** Lưu mọi danh sách phát của kênh: 1 lô, quản trị duyệt 1 lần. Bấm 2 lần (xác nhận). */
    fun saveAllPlaylists() = scope.launch {
        if (!plConfirm) { plConfirm = true; return@launch }
        plSending = true; msg = "Đang đọc các danh sách phát của kênh…"
        try {
            val r = App.api.post("/api/yt/channel/save-playlists", JSONObject().put("channel", name).put("kind", kind))
            msg = (if (r.optBoolean("auto")) "Đang tải ${r.optInt("n")} video" else "Đã gửi – chờ quản trị duyệt ${r.optInt("n")} video") +
                " (~${r.optDouble("gb")} GB)" + (if (r.optInt("skipped") > 0) " · bỏ qua ${r.optInt("skipped")} video đã có/đang chờ" else "") +
                (if (r.optInt("remaining") > 0) " · còn ${r.optInt("remaining")} video, bấm lại sau để lưu tiếp" else "") +
                (if (r.optInt("unread") > 0) " · ${r.optInt("unread")} danh sách đọc chưa xong, bấm lại sau ít phút" else "")
            reload++
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
        plConfirm = false; plSending = false
    }
    var vConfirm by remember { mutableStateOf(false) }
    var vSending by remember { mutableStateOf(false) }
    /** Lưu mọi video (tab Video) của kênh: 1 lô, quản trị duyệt 1 lần; > 1000 video thì bấm lại "Lưu tiếp". Bấm 2 lần (xác nhận). */
    fun saveAllVideos() = scope.launch {
        if (!vConfirm) { vConfirm = true; return@launch }
        vSending = true; msg = "Đang gửi video của kênh…"
        try {
            val r = App.api.post("/api/yt/channel/save-videos", JSONObject().put("channel", name).put("kind", kind))
            msg = (if (r.optBoolean("auto")) "Đang tải ${r.optInt("n")} video" else "Đã gửi – chờ quản trị duyệt ${r.optInt("n")} video") +
                " (~${r.optDouble("gb")} GB)" + (if (r.optInt("skipped") > 0) " · bỏ qua ${r.optInt("skipped")} video đã có/đang chờ" else "") +
                (if (r.optInt("remaining") > 0) " · còn ${r.optInt("remaining")} video, bấm \"Lưu tiếp\" sau" else "")
            reload++
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
        vConfirm = false; vSending = false
    }
    val d = data
    val info = d?.optJSONObject("info")
    val vids = d?.optJSONArray("items").objs().let { l -> if (sort == "popular") l.sortedByDescending { it.optLong("views") } else l }
    val pls = d?.optJSONArray("playlists").objs()
    // thứ tự con trỏ đầu tiên: video đã tải -> danh sách phát -> video
    val firstAt = when { saved.isNotEmpty() -> 0; pls.isNotEmpty() -> 1; else -> 2 }
    CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
        LazyColumn(contentPadding = PaddingValues(start = 48.dp, end = 48.dp, top = 20.dp, bottom = 48.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            item {
                Column {
                    info?.str("banner")?.let { b ->
                        Box(Modifier.fillMaxWidth().height(120.dp).clip(RoundedCornerShape(12.dp))) {
                            Img(b, Modifier.fillMaxSize())
                            Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color.Transparent, Color(0x99000000)))))
                        }
                    }
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 14.dp)) {
                        Img(info?.str("avatar"), Modifier.size(76.dp).clip(CircleShape))
                        Column(Modifier.padding(start = 18.dp).weight(1f)) {
                            Text(info?.str("name") ?: name, fontSize = 28.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 1,
                                overflow = TextOverflow.Ellipsis)
                            Text(listOfNotNull(info?.str("handle"), info?.int("followers")?.let { fmtViews(it) + " người đăng ký" },
                                d?.let { "${vids.size} video" }).joinToString(" · ").ifEmpty { "Đang lấy thông tin kênh…" },
                                fontSize = 14.sp, color = Color(0xFFAAAAAA))
                        }
                        KindChips(kind) { kind = it }
                    }
                    msg?.let { Text(it, color = Color(0xFF7EE787), modifier = Modifier.padding(top = 6.dp)) }
                }
            }
            if (saved.isNotEmpty()) item {
                Column {
                    SectionTitle("Đã tải về (${maxOf(savedTotal, saved.size)})", 8)
                    val (svSt, svMod) = rememberRowRestore("ytch:$name", saved.map { it.id })
                    LazyRow(state = svSt, modifier = svMod, horizontalArrangement = Arrangement.spacedBy(16.dp), contentPadding = PaddingValues(vertical = 12.dp, horizontal = 6.dp)) {
                        itemsIndexed(saved, key = { _, c -> c.id }) { i, c ->
                            YtCard(c, "ytch:$name", modifier = if (i == 0 && firstAt == 0) Modifier.focusRequester(firstFr) else Modifier) {
                                YtQueue.cards(saved, i, "Kênh $name", vids); playLib(it.id, null, null, it.name)
                            }
                        }
                        if (saved.size < savedTotal) item(key = "smore") {
                            val cur = saved
                            LaunchedEffect(cur.size) {   // tới cuối hàng -> tải thêm
                                try {
                                    val j = App.api.get("/api/search?yt=1&channel=" + enc(name) + "&order=mix&seed=$seed&limit=$YT_PAGE&offset=${cur.size}")
                                    val l = cards(j.optJSONArray("items"))
                                    if (saved === cur) { saved = cur + l; savedTotal = if (l.isEmpty()) cur.size else j.optInt("total", savedTotal) }
                                } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
                            }
                            Text("Đang tải…", color = Color.Gray, modifier = Modifier.padding(20.dp))
                        }
                    }
                }
            }
            when {
                d == null && err != null -> item { Text(err!!, color = Color(0xFFFF8A80), modifier = Modifier.padding(top = 12.dp)) }
                d == null -> item { Text("Đang lấy video và danh sách phát của kênh…", color = Color.Gray, modifier = Modifier.padding(top = 12.dp)) }
                else -> {
                    if (pls.isNotEmpty()) item {
                        Column {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                SectionTitle("Danh sách phát (${pls.size})")
                                Spacer(Modifier.width(16.dp))
                                Pill(when { plSending -> "Đang gửi…"; plConfirm -> "Bấm lần nữa để lưu tất cả"; else -> "💾 Lưu tất cả danh sách phát" }) {
                                    if (!plSending) saveAllPlaylists()
                                }
                            }
                            val (plSt, plMod) = rememberRowRestore("ytch:$name", pls.map { "pl:" + it.optString("id") })
                            LazyRow(state = plSt, modifier = plMod, horizontalArrangement = Arrangement.spacedBy(16.dp), contentPadding = PaddingValues(vertical = 12.dp, horizontal = 6.dp)) {
                                itemsIndexed(pls, key = { _, p -> "pl:" + p.optString("id") }) { i, p ->
                                    PlaylistCard(p, "ytch:$name", if (i == 0 && firstAt == 1) Modifier.focusRequester(firstFr) else Modifier) {
                                        nav.go(Screen.YtPlaylist(p.optString("id"), p.optString("title"), name))
                                    }
                                }
                            }
                        }
                    }
                    item {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            SectionTitle("Video (${vids.size})")
                            Box(Modifier.width(18.dp))
                            Row(Modifier.padding(top = 18.dp)) {
                                Chip("Mới nhất", sort == "new") { sort = "new" }
                                Chip("Phổ biến", sort == "popular") { sort = "popular" }
                            }
                            val have = vids.count { it.str("available") != null }
                            val todo = vids.count { it.str("available") == null && !it.optBoolean("requested") && !asked.containsKey(it.optString("yt_id")) &&
                                !it.optBoolean("live") && !tooLong(it, kind) && it.str("skip") == null }
                            if (todo > 0) Box(Modifier.padding(top = 18.dp, start = 12.dp)) {
                                Pill(when { vSending -> "Đang gửi…"; vConfirm -> "Bấm lần nữa để lưu ${minOf(todo, 1000)} video"
                                    else -> "💾 ${if (have > 0) "Lưu tiếp" else "Lưu tất cả"} ${minOf(todo, 1000)} video" }) { if (!vSending) saveAllVideos() }
                            }
                        }
                    }
                    if (vids.isEmpty()) item { Text("Kênh chưa có video nào.", color = Color.Gray) }
                    videoList(vids, "v$sort", "Kênh $name", asked, if (firstAt == 2) firstFr else null, playYt, playLib, kind) { save(it) }
                }
            }
        }
    }
}

/** Video trong một danh sách phát của kênh. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun YtPlaylistScreen(id: String, title: String, channel: String, playYt: (String, String, String?) -> Unit,
                     playLib: (String, String?, Double?, String) -> Unit) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var asked by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var kind by rememberSaveable { mutableStateOf("music") }
    var msg by remember { mutableStateOf<String?>(null) }
    AutoHideMsg(msg) { msg = null }
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    val firstFr = remember { FocusRequester() }
    LaunchedEffect(reload) { asked = askedMap() }
    LaunchedEffect(reload) {
        try { data = App.api.get("/api/yt/playlist?id=" + enc(id) + "&channel=" + enc(channel)); err = null }
        catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { if (data == null) err = e.message ?: "Lỗi" }
    }
    var focused by remember { mutableStateOf(false) }
    LaunchedEffect(data != null) { if (data != null && !focused) { delay(80); try { firstFr.requestFocus(); focused = true } catch (_: Exception) {} } }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
    }
    val list = data?.optJSONArray("items").objs()
    // lưu cả danh sách: bấm 1 lần hiện số video cần tải, bấm lần 2 mới gửi (tránh bấm nhầm)
    val todo = list.filter { it.str("available") == null && !it.optBoolean("requested") && !asked.containsKey(it.optString("yt_id"))
        && !it.optBoolean("live") && !tooLong(it, kind) }
    var confirm by remember { mutableStateOf(false) }
    var sending by remember { mutableStateOf(false) }
    fun saveAll() = scope.launch {
        if (!confirm) { confirm = true; return@launch }
        sending = true
        try {
            val r = App.api.post("/api/yt/playlist/save", JSONObject().put("id", id).put("channel", channel).put("kind", kind)
                .put("title", data?.str("title") ?: title))
            msg = (if (r.optBoolean("auto")) "Đang tải ${r.optInt("n")} video" else "Đã gửi – chờ quản trị duyệt ${r.optInt("n")} video") +
                " (~${r.optDouble("gb")} GB)" + (if (r.optInt("remaining") > 0) " · còn ${r.optInt("remaining")} video, bấm Lưu tiếp sau" else "") +
                (if (r.optInt("series") > 0) " · mục Video: lưu thành phim bộ (xem ở thẻ Phim bộ)" + (if (r.optInt("gaps") > 0) ", ${r.optInt("gaps")} tập bị chặn/xoá chờ link thay thế" else "") else "")
            reload++
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message }
        confirm = false; sending = false
    }
    CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
        LazyColumn(contentPadding = PaddingValues(start = 48.dp, end = 48.dp, top = 24.dp, bottom = 48.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            item {
                Column {
                    Text(data?.str("title") ?: title, fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 2,
                        overflow = TextOverflow.Ellipsis)
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
                        Text("Danh sách phát · ${channel.ifEmpty { data?.str("channel") ?: "" }}" + (data?.let { " · ${list.size} video" } ?: ""), color = Color(0xFFAAAAAA), fontSize = 14.sp,
                            modifier = Modifier.weight(1f))
                        KindChips(kind) { kind = it }
                    }
                    // tiến độ: đã có / đang chờ tải (lưu nhiều đợt: mỗi đợt tối đa 1.000 video, lần sau "Lưu tiếp")
                    val have = list.count { it.str("available") != null }
                    val queued = list.count { it.str("available") == null && (it.optBoolean("requested") || asked.containsKey(it.optString("yt_id"))) }
                    val started = have + queued > 0
                    if (data != null && started)
                        Text("Đã có $have/${list.size}" + (if (queued > 0) " · đang chờ tải $queued" else ""), color = Color(0xFF7EE787),
                            fontSize = 14.sp, modifier = Modifier.padding(top = 6.dp))
                    val batch = todo.take(1000)
                    if (data != null && batch.isNotEmpty()) {
                        val mins = batch.sumOf { it.optInt("duration") } / 60
                        androidx.tv.material3.Button(onClick = { if (!sending) saveAll() }, modifier = Modifier.padding(top = 10.dp),
                            colors = androidx.tv.material3.ButtonDefaults.colors(containerColor = if (confirm) Color(0xFFB3261E) else Color(0xFF2A2A2A),
                                contentColor = Color.White, focusedContainerColor = if (confirm) Color(0xFFE53935) else Color.White,
                                focusedContentColor = if (confirm) Color.White else Color.Black)) {
                            Text(when {
                                sending -> "Đang gửi…"
                                confirm -> "Bấm lần nữa để lưu ${batch.size} video (~${"%.1f".format(mins * 12 / 1000.0)} GB)"
                                started -> "💾 Lưu tiếp ${batch.size} video" + (if (todo.size > batch.size) " · ${todo.size - batch.size} video để đợt sau" else " còn lại")
                                else -> "💾 Lưu cả danh sách (${batch.size} video)" + (if (todo.size > batch.size) " · ${todo.size - batch.size} video để đợt sau" else "")
                            }, fontSize = 15.sp)
                        }
                    }
                    msg?.let { Text(it, color = Color(0xFF7EE787), modifier = Modifier.padding(top = 6.dp)) }
                }
            }
            when {
                data == null && err != null -> item { Text(err!!, color = Color(0xFFFF8A80)) }
                data == null -> item { Text("Đang lấy danh sách phát…", color = Color.Gray) }
                list.isEmpty() -> item { Text("Danh sách phát trống.", color = Color.Gray) }
                else -> videoList(list, "p", "Danh sách phát: " + (data?.str("title") ?: title), asked, firstFr, playYt, playLib, kind) { save(it) }
            }
        }
    }
}
