package vn.hgvm.phone

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.IconButton
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

// ---------------- Hàng chờ phát (giống app TV) ----------------

/** Một mục trong "Tiếp theo": bản đã lưu (lib = mã phim) hoặc phát thẳng YouTube (yt). */
data class QItem(val lib: String?, val yt: String?, val title: String, val channel: String?, val thumb: String?)

/** Hàng chờ của phần YouTube. Màn hình đặt trước khi mở trình phát; trình phát chỉ dùng khi mục hiện tại khớp video được mở. */
object YtQueue {
    var items: List<QItem> = emptyList(); private set
    var index = 0
    var label = ""; private set

    fun set(list: List<QItem>, i: Int, lbl: String) {
        items = list.take(300); index = i.coerceIn(0, maxOf(0, items.size - 1)); label = lbl
    }

    fun clear() { items = emptyList(); index = 0; label = "" }
    fun videos(list: List<JSONObject>, i: Int, lbl: String) = set(list.map { fromVideo(it) }, i, lbl)
    fun cards(list: List<Card>, i: Int, lbl: String, more: List<JSONObject> = emptyList()) {
        val have = list.mapNotNull { it.yt }.toSet()
        set(list.map { fromCard(it) } + more.filter { it.optString("yt_id") !in have }.map { fromVideo(it) }, i, lbl)
    }

    fun fromVideo(it: JSONObject) = QItem(it.str("available"), it.str("yt_id"), it.optString("title"), it.str("channel"), it.str("thumb"))
    fun fromCard(c: Card) = QItem(c.id, c.yt, c.name, null, c.thumb ?: c.backdrop)
    fun matches(titleId: String?, ytId: String?): Boolean {
        val c = items.getOrNull(index) ?: return false
        return (!titleId.isNullOrEmpty() && c.lib == titleId) || (ytId != null && c.yt == ytId)
    }
}

// ---------------- tiện ích ----------------

private fun enc(s: String) = java.net.URLEncoder.encode(s, "UTF-8")

/** Video đã tải về theo trang (máy chủ trả tổng thật). qs: "&cat=…" hoặc "&channel=…". */
const val YT_PAGE = 300
/** order=mix: video mình yêu cầu lên đầu, còn lại xáo ngẫu nhiên theo seed (mỗi lần mở màn một seed mới). */
suspend fun ytPage(qs: String, off: Int, seed: Int): Pair<JSONObject, List<Card>> {
    val j = App.api.get("/api/search?yt=1$qs&order=mix&seed=$seed&limit=$YT_PAGE&offset=$off")
    return j to cards(j.optJSONArray("items"))
}
private val ACTIVE = setOf("pending", "approved", "downloading", "importing")
private val Green = Color(0xFF7EE787)

fun fmtLen(s: Int?): String = when {
    s == null || s <= 0 -> ""
    s >= 3600 -> "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60)
    else -> "%d:%02d".format(s / 60, s % 60)
}

/** 227000 -> "227 N", 1500000 -> "1,5 Tr" (kiểu YouTube tiếng Việt). */
fun fmtViews(v: Int): String {
    fun f(x: Double) = if (x >= 100 || x == Math.floor(x)) x.toLong().toString() else "%.1f".format(x).replace('.', ',').removeSuffix(",0")
    return when {
        v >= 1_000_000 -> f(v / 1_000_000.0) + " Tr"
        v >= 1_000 -> f(v / 1_000.0) + " N"
        else -> v.toString()
    }
}

private suspend fun askedMap(): Map<String, JSONObject> = try {
    App.api.get("/api/yt/requests").optJSONArray("items").objs().filter { it.optString("status") in ACTIVE }.associateBy { it.optString("yt_id") }
} catch (e: CancellationException) { throw e } catch (_: Exception) { emptyMap() }

/** Mục Video nhận video tới 24 giờ (phim tổng hợp nhiều mùa), Âm nhạc/Karaoke dưới 4 giờ – giống web. */
fun tooLong(it: JSONObject, kind: String) = it.optBoolean("too_long") || (it.optBoolean("long") && kind != "video")

/** Gửi yêu cầu lưu (tải về máy chủ) -> câu báo cho người dùng. */
suspend fun ytSave(it: JSONObject, kind: String): String {
    val body = JSONObject().put("kind", kind).put("yt_id", it.optString("yt_id")).put("title", it.optString("title"))
        .put("channel", it.optString("channel")).put("duration", it.optInt("duration")).put("live", it.optBoolean("live"))
    it.str("ai")?.let { a -> body.put("ai", a) }
    if (it.optString("site") == "fb") it.str("thumb")?.let { t -> body.put("thumb", t) }   // Facebook: ảnh lấy lúc đọc link
    val r = App.api.post("/api/yt/requests", body)
    return if (r.optBoolean("auto")) "Đang tải \"${it.optString("title")}\"" else "Đã gửi – chờ quản trị duyệt: \"${it.optString("title")}\""
}

/** Cách mở video từ các màn YouTube. */
class YtPlay(val yt: (vid: String, title: String, channel: String?) -> Unit, val lib: (id: String, title: String) -> Unit)

@Composable
private fun Section(t: String, top: Int = 18) =
    Text(t, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(start = 14.dp, end = 14.dp, top = top.dp, bottom = 6.dp))

@Composable
private fun KindChips(kind: String, set: (String) -> Unit) {
    Row(Modifier.padding(horizontal = 14.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Text("Lưu vào:", color = Muted, fontSize = 13.sp)
        Chip("Âm nhạc", kind == "music") { set("music") }
        Chip("Karaoke", kind == "karaoke") { set("karaoke") }
        Chip("Video", kind == "video") { set("video") }
    }
}

/** Thẻ video YouTube đã lưu: ảnh 16:9 + tên. */
@Composable
fun YtCard(c: Card, modifier: Modifier = Modifier.width(200.dp), onClick: () -> Unit) {
    Column(modifier.clickable(onClick = onClick)) {
        Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(6.dp)).background(Bg2)) {
            AsyncImage(model = App.api.url(c.thumb ?: c.backdrop ?: c.poster), contentDescription = c.name, contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize())
            (if (c.kind == "tv" && (c.episodes ?: 0) > 0) "${c.episodes} tập" else fmtLen(c.duration).ifEmpty { null })?.let {
                Text(it, fontSize = 10.sp, fontWeight = FontWeight.Bold, color = Color.White,
                    modifier = Modifier.align(Alignment.BottomEnd).padding(4.dp).background(Color(0xCC000000), RoundedCornerShape(3.dp)).padding(horizontal = 4.dp, vertical = 1.dp))
            }
            val p = c.progress
            if (p != null && p in 1..99) Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(3.dp).background(Color(0x66FFFFFF))) {
                Box(Modifier.fillMaxWidth(p / 100f).height(3.dp).background(Red))
            }
        }
        Text(c.name, color = Color(0xFFDDDDDD), fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, lineHeight = 18.sp,
            modifier = Modifier.padding(top = 4.dp))
    }
}

// ---------------- thẻ kiểu YouTube (ảnh lớn 16:9, avatar kênh, tiêu đề 2 dòng, kênh · thời gian) ----------------

private val ChanColors = listOf(0xFFE53935, 0xFF8E24AA, 0xFF3949AB, 0xFF039BE5, 0xFF00897B, 0xFF7CB342, 0xFFF4511E, 0xFF6D4C41, 0xFFD81B60, 0xFF5E35B1)

/** Avatar kênh: chữ cái đầu trên nền màu cố định theo tên kênh (giống YouTube khi kênh không có ảnh). */
@Composable
fun ChanAvatar(name: String?, size: Int = 36, onClick: (() -> Unit)? = null) {
    val n = name?.trim().orEmpty()
    Box(Modifier.size(size.dp).clip(CircleShape).background(if (n.isEmpty()) Color(0xFF3A3A3A) else Color(ChanColors[(n.hashCode() and 0x7fffffff) % ChanColors.size]))
        .then(if (onClick != null && n.isNotEmpty()) Modifier.clickable(onClick = onClick) else Modifier), contentAlignment = Alignment.Center) {
        Text(n.take(1).uppercase().ifEmpty { "▶" }, color = Color.White, fontWeight = FontWeight.Bold, fontSize = (size * 0.42).sp)
    }
}

/** "3 ngày trước" như YouTube. */
fun ago(ts: Long?): String? {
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

/** Số cột lưới video theo bề ngang màn (điện thoại dọc 1 cột, mở gập/ngang 2–3 cột). */
@Composable
fun ytCols(): Int = (LocalConfiguration.current.screenWidthDp / 360).coerceIn(1, 4)

@Composable
fun YtFeedItem(thumb: String?, badge: String?, tag: String?, progress: Int?, title: String, meta: String, channel: String?, full: Boolean,
               modifier: Modifier = Modifier, onClick: () -> Unit, onChannel: (() -> Unit)? = null, trailing: (@Composable () -> Unit)? = null) {
    Column(modifier.clickable(onClick = onClick).padding(bottom = 14.dp)) {
        Box((if (full) Modifier.fillMaxWidth() else Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))).aspectRatio(16f / 9f).background(Bg2)) {
            AsyncImage(model = App.api.url(thumb), contentDescription = title, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            badge?.let {
                Text(it, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.align(Alignment.BottomEnd)
                    .padding(6.dp).background(Color(0xCC000000), RoundedCornerShape(4.dp)).padding(horizontal = 5.dp, vertical = 1.dp))
            }
            tag?.let {
                Text(it, fontSize = 11.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.align(Alignment.TopStart)
                    .padding(6.dp).background(Color(0xCC000000), RoundedCornerShape(4.dp)).padding(horizontal = 5.dp, vertical = 1.dp))
            }
            if (progress != null && progress in 1..99) Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(3.dp).background(Color(0x66FFFFFF))) {
                Box(Modifier.fillMaxWidth(progress / 100f).height(3.dp).background(Color(0xFFFF0033)))
            }
        }
        Row(Modifier.fillMaxWidth().padding(start = if (full) 12.dp else 2.dp, end = if (full) 4.dp else 0.dp, top = 10.dp)) {
            ChanAvatar(channel, 40, onChannel)
            Column(Modifier.weight(1f).padding(start = 12.dp, end = 4.dp)) {
                Text(title, color = Color.White, fontSize = 17.sp, fontWeight = FontWeight.Medium, maxLines = 2, overflow = TextOverflow.Ellipsis, lineHeight = 22.sp)
                if (meta.isNotEmpty()) Text(meta, color = Muted, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, lineHeight = 18.sp,
                    modifier = Modifier.padding(top = 2.dp))
            }
            trailing?.invoke()
        }
    }
}

/** Video đã lưu (thẻ thư viện) theo kiểu YouTube. Phim bộ: "N tập", meta "Phim bộ". */
@Composable
fun YtFeedCard(c: Card, full: Boolean, modifier: Modifier = Modifier, onChannel: ((String) -> Unit)? = null, later: Boolean = true, onClick: () -> Unit) {
    val series = c.kind == "tv"
    YtFeedItem(c.thumb ?: c.backdrop ?: c.poster, if (series && (c.episodes ?: 0) > 0) "${c.episodes} tập" else fmtLen(c.duration).ifEmpty { null },
        null, c.progress, c.name,
        if (series) listOfNotNull("Phim bộ", c.year?.toString()).joinToString(" · ") else listOfNotNull(c.channel, ago(c.added)).joinToString(" · "),
        if (series) c.name else c.channel, full, modifier, onClick, c.channel?.let { ch -> onChannel?.let { { it(ch) } } },
        if (later && c.yt != null) ({ LaterButton(c) }) else null)   // Y2: nút "Xem sau" (chỉ video đã lưu, không phải phim bộ)
}

/** Lưới thẻ kiểu YouTube: 1 cột ảnh tràn viền trên điện thoại dọc, nhiều cột khi màn rộng. */
fun LazyListScope.ytFeed(list: List<Card>, cols: Int, pfx: String, onChannel: ((String) -> Unit)?, open: (Int, Card) -> Unit) {
    if (cols <= 1) itemsIndexed(list, key = { i, c -> "$pfx$i:${c.id}" }) { i, c -> YtFeedCard(c, true, onChannel = onChannel) { open(i, c) } }
    else itemsIndexed(list.chunked(cols), key = { i, _ -> "$pfx$i" }) { ri, row ->
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            row.forEachIndexed { ci, c -> YtFeedCard(c, false, Modifier.weight(1f), onChannel) { open(ri * cols + ci, c) } }
            repeat(cols - row.size) { Box(Modifier.weight(1f)) }
        }
    }
}

/** Một dòng video: ảnh + tên + phụ đề, chạm để phát; nút phải để Lưu (nếu có). */
@Composable
fun YtRow(thumb: String?, title: String, sub: String, action: String?, save: String?, onPlay: () -> Unit, onSave: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = onPlay).padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.width(132.dp).aspectRatio(16f / 9f).clip(RoundedCornerShape(6.dp)).background(Bg2)) {
            AsyncImage(model = App.api.url(thumb), contentDescription = title, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            action?.let {
                Text(it, fontSize = 10.sp, color = Color.White, fontWeight = FontWeight.Bold, modifier = Modifier.align(Alignment.BottomStart)
                    .background(Color(0xCC000000), RoundedCornerShape(topEnd = 4.dp)).padding(horizontal = 5.dp, vertical = 1.dp))
            }
        }
        Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
            Text(title, color = Color.White, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis, lineHeight = 18.sp)
            if (sub.isNotEmpty()) Text(sub, color = Muted, fontSize = 11.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        if (save != null) Text(save, fontSize = 12.sp, color = Color.White, maxLines = 2, textAlign = androidx.compose.ui.text.style.TextAlign.Center,
            modifier = Modifier.width(76.dp).clip(RoundedCornerShape(6.dp)).background(Color(0xFF2E2E2E)).clickable(onClick = onSave)
                .padding(horizontal = 6.dp, vertical = 8.dp))
    }
}

/** Video YouTube (kết quả tìm / video kênh / danh sách phát): chạm = phát (bản đã lưu nếu có), nút 💾 Lưu. */
@Composable
fun YtVideo(it: JSONObject, asked: Map<String, JSONObject>, kind: String, full: Boolean = true, modifier: Modifier = Modifier,
            onChannel: ((String) -> Unit)? = null, play: () -> Unit, save: () -> Unit) {
    val avail = it.str("available")
    val a = asked[it.optString("yt_id")]
    val blocked = it.optBoolean("live") || tooLong(it, kind)
    val fb = it.optString("site") == "fb" && avail == null   // video Facebook chưa lưu: chỉ lưu được, chưa phát tạm
    val sub = listOfNotNull(it.str("channel")?.let { c -> if (it.optBoolean("official")) "$c ✓" else c },
        it.int("views")?.takeIf { v -> v > 0 }?.let { v -> fmtViews(v) + " lượt xem" },
        if (it.optBoolean("live")) "Đang trực tiếp" else null,
        when { it.str("ai") != null -> "⚠ Có thể là nhạc AI"; it.optBoolean("ai_channel") -> "⚠ Kênh có nhạc AI"; else -> null })
        .joinToString(" · ")
    val saveLabel = when {
        avail != null -> if (it.optBoolean("series")) "✓ Trong phim bộ" else "✓ Đã lưu"
        a != null -> a.optString("status_vi").ifEmpty { "Đã gửi" }
        it.optBoolean("requested") -> "Có người lưu"
        blocked -> null
        else -> "💾 Lưu"
    }
    val canSave = avail == null && a == null && !it.optBoolean("requested") && !blocked
    YtFeedItem(it.str("thumb"), if (it.optBoolean("live")) "TRỰC TIẾP" else fmtLen(it.int("duration")).ifEmpty { null },
        if (it.optBoolean("live")) "Không phát được" else if (blocked) "Quá dài" else if (avail != null) "Đã lưu" else if (fb) "Facebook" else null,
        null, it.optString("title"), sub, it.str("channel"), full, modifier, onClick = { if (!it.optBoolean("live") && !fb) play() },
        onChannel = it.str("channel")?.let { ch -> onChannel?.let { { it(ch) } } }) {
        if (saveLabel != null) Text(saveLabel, fontSize = 12.sp, color = if (canSave) Color.White else Muted, maxLines = 2,
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
            modifier = Modifier.padding(start = 4.dp, end = 8.dp).width(72.dp).clip(RoundedCornerShape(16.dp))
                .background(if (canSave) Color(0xFF2E2E2E) else Color.Transparent).clickable(enabled = canSave, onClick = save)
                .padding(horizontal = 6.dp, vertical = 7.dp))
    }
}

private fun LazyListScope.videoList(list: List<JSONObject>, pfx: String, label: String, asked: Map<String, JSONObject>, p: YtPlay,
                                    kind: String, cols: Int = 1, onChannel: ((String) -> Unit)? = null, save: (JSONObject) -> Unit) {
    fun open(i: Int, it: JSONObject) {
        YtQueue.videos(list, i, label)
        val av = it.str("available")
        if (av != null && it.optBoolean("series")) Deep.open.value = av   // video đã thành tập phim bộ -> mở trang bộ phim
        else if (av != null) p.lib(av, it.optString("title")) else p.yt(it.optString("yt_id"), it.optString("title"), it.str("channel"))
    }
    if (cols <= 1) itemsIndexed(list, key = { _, it -> pfx + it.optString("yt_id") }) { i, it ->
        YtVideo(it, asked, kind, onChannel = onChannel, play = { open(i, it) }) { save(it) }
    } else itemsIndexed(list.chunked(cols), key = { i, _ -> "$pfx#$i" }) { ri, row ->
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            row.forEachIndexed { ci, it -> YtVideo(it, asked, kind, false, Modifier.weight(1f), onChannel, play = { open(ri * cols + ci, it) }) { save(it) } }
            repeat(cols - row.size) { Box(Modifier.weight(1f)) }
        }
    }
}


// ---------------- màn YouTube ----------------

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun YouTubeScreen(back: (() -> Unit)?, go: (Screen) -> Unit, p: YtPlay) {   // back = null: YouTube là mục gốc (0.9.21)
    var q by rememberSaveable { mutableStateOf("") }
    var kind by rememberSaveable { mutableStateOf("music") }
    var cat by rememberSaveable { mutableStateOf("") }               // "" | am-nhac | karaoke | youtube-video
    var res by remember { mutableStateOf<List<JSONObject>?>(null) }
    var pl by remember { mutableStateOf<JSONObject?>(null) }
    var lib by remember { mutableStateOf<List<Card>>(emptyList()) }
    var all by remember { mutableStateOf<List<Card>?>(null) }
    var allTotal by remember { mutableIntStateOf(0) }
    var allCat by remember { mutableStateOf<String?>(null) }   // mục của danh sách đang hiện (tránh nối nhầm khi đổi mục)
    val seed = remember { kotlin.random.Random.nextInt(1, Int.MAX_VALUE) }
    var chans by remember { mutableStateOf<List<Pair<String, Int>>>(emptyList()) }
    var searching by remember { mutableStateOf(false) }
    var mine by remember { mutableStateOf<List<JSONObject>?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    var showAllReq by rememberSaveable { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val kb = LocalSoftwareKeyboardController.current
    LaunchedEffect(reload) { try { mine = App.api.get("/api/yt/requests").optJSONArray("items").objs() } catch (_: Exception) {} }
    // "Xem tiếp" của mục Video (0.9.21): thẻ video trong hàng Xem tiếp của /api/home (mục Phim đã lọc bỏ chúng);
    // làm mới mỗi lần quay lại màn hình (từ trình phát) để đúng tiến độ
    var cont by remember { mutableStateOf<List<Card>>(emptyList()) }
    var contGen by remember { mutableIntStateOf(0) }
    val life = androidx.lifecycle.compose.LocalLifecycleOwner.current
    androidx.compose.runtime.DisposableEffect(life) {
        val obs = androidx.lifecycle.LifecycleEventObserver { _, ev -> if (ev == androidx.lifecycle.Lifecycle.Event.ON_RESUME) contGen++ }
        life.lifecycle.addObserver(obs); onDispose { life.lifecycle.removeObserver(obs) }
    }
    LaunchedEffect(contGen) {
        try { cont = continueVideos(rows(App.api.get("/api/home"))) }
        catch (e: CancellationException) { throw e } catch (_: Exception) {}
        try { YtLater.load() } catch (e: CancellationException) { throw e } catch (_: Exception) {}   // Y2: dấu ✓ trên nút Xem sau
    }
    LaunchedEffect(cat, reload) {
        try {
            if (cat == "phim-bo") {   // phim bộ gom từ video YouTube/Facebook: danh mục riêng, mở trang phim bộ
                val l = cards(App.api.get("/api/titles?category=phim-bo-online&size=96").optJSONArray("items"))
                all = l; allTotal = l.size; allCat = cat
            } else {
                val (j, l) = ytPage("&cat=$cat", 0, seed)
                chans = j.optJSONArray("channels").objs().map { it.optString("name") to it.optInt("n") }
                all = l; allTotal = j.optInt("total", l.size); allCat = cat
            }
        } catch (e: CancellationException) { throw e } catch (_: Exception) { if (all == null) all = emptyList() }
    }
    LaunchedEffect(q) {
        if (q.isBlank()) { res = null; lib = emptyList(); pl = null; return@LaunchedEffect }
        delay(700)
        searching = true; msg = null
        val t = q.trim()
        val isLink = Regex("youtu\\.?be|facebook\\.com|fb\\.watch|^[\\w-]{11}$").containsMatchIn(t)
        lib = if (isLink) emptyList() else try { cards(App.api.get("/api/search?yt=1&q=" + enc(t)).optJSONArray("items")).take(12) }
            catch (e: CancellationException) { throw e } catch (_: Exception) { emptyList() }
        pl = null
        res = try {
            val j = App.api.get("/api/yt/search?q=" + enc(t))
            pl = j.optJSONObject("playlist")
            j.optJSONArray("items").objs()
        } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message; emptyList() }
        searching = false
    }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message }
    }
    val asked = mine?.filter { it.optString("status") in ACTIVE }?.associateBy { it.optString("yt_id") } ?: emptyMap()
    val cols = ytCols()
    var searchOpen by rememberSaveable { mutableStateOf(false) }
    val searchFocus = remember { FocusRequester() }
    LaunchedEffect(searchOpen) { if (searchOpen) { delay(80); try { searchFocus.requestFocus(); kb?.show() } catch (_: Exception) {} } }
    val toChannel: (String) -> Unit = { go(Screen.YtChannel(it)) }
    Column(Modifier.statusBarsPadding()) {
        // thanh trên kiểu YouTube: ← [logo] YouTube ............ 🔍
        Row(Modifier.fillMaxWidth().height(52.dp).padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            if (searchOpen || back != null) IconButton(onClick = { if (searchOpen) { searchOpen = false; q = "" } else back?.invoke() }) {
                Icon(Icons.Filled.ArrowBack, "Quay lại", tint = Color.White)
            } else Spacer(Modifier.width(10.dp))
            if (searchOpen || q.isNotBlank()) {
                OutlinedTextField(q, { q = it }, placeholder = { Text("Tìm video, hoặc dán đường link video", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    singleLine = true, shape = RoundedCornerShape(24.dp), textStyle = androidx.compose.ui.text.TextStyle(fontSize = 17.sp, color = Color.White),
                    trailingIcon = { if (searching) Text("…", color = Muted, modifier = Modifier.padding(end = 12.dp))
                        else if (q.isNotEmpty()) IconButton(onClick = { q = "" }) { Icon(Icons.Filled.Close, "Xoá", tint = Muted) } },
                    keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Search),
                    keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSearch = { kb?.hide() }),
                    modifier = Modifier.weight(1f).padding(end = 8.dp).height(54.dp).focusRequester(searchFocus))
            } else {
                Text("Video", fontSize = 24.sp, fontWeight = FontWeight.Bold, color = Color.White, letterSpacing = (-0.5).sp,
                    modifier = Modifier.padding(start = 6.dp).weight(1f))
                if (back == null) SectionSwitch(Section.YouTube)   // đổi mục: về Phim
            }
        }
        // Y1: ô tìm to luôn hiện (chạm -> ô nhập, bàn phím bật sẵn)
        if (!searchOpen && q.isBlank()) Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).height(52.dp)
            .clip(RoundedCornerShape(26.dp)).background(Color(0xFF2A2A2A)).clickable { searchOpen = true }.padding(horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Filled.Search, null, tint = Muted, modifier = Modifier.size(26.dp))
            Text("Tìm video, hoặc dán đường link", color = Muted, fontSize = 17.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(start = 12.dp))
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 90.dp)) {
            if (q.isNotBlank()) {
                item {
                    Box(Modifier.padding(vertical = 4.dp)) { KindChips(kind) { kind = it } }
                    msg?.let { Text(it, color = Green, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp)) }
                }
                if (lib.isNotEmpty()) {
                    item { Section("Đã lưu", 10) }
                    item {
                        LazyRow(contentPadding = PaddingValues(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            itemsIndexed(lib, key = { _, c -> "l" + c.id }) { i, c -> YtCard(c, Modifier.width(200.dp)) { YtQueue.cards(lib, i, "Đã lưu"); p.lib(c.id, c.name) } }
                        }
                    }
                }
                val plv = pl
                if (res != null && plv != null) item {
                    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp).clip(RoundedCornerShape(10.dp)).background(Bg2)
                        .clickable { go(Screen.YtPlaylist(plv.optString("id"), plv.optString("title"), "")) }.padding(12.dp)) {
                        Text("☰ ${plv.optString("title")}", color = Color.White, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Text("${plv.optString("channel")} · ${plv.optInt("count")} video · Mở danh sách / 💾 Lưu cả danh sách ›", color = Muted, fontSize = 12.sp)
                    }
                } else if (res != null) item { Section("Tìm trên mạng", 10) }
                res?.let { list ->
                    if (list.isEmpty() && !searching) item { Text("Không tìm thấy trên mạng.", color = Muted, modifier = Modifier.padding(14.dp)) }
                    videoList(list, "y", "Kết quả tìm \"${q.trim()}\"", asked, p, kind, cols, toChannel) { save(it) }
                }
                if (res == null) item { Text("Đang tìm…", color = Muted, modifier = Modifier.padding(14.dp)) }
            } else {
                // thanh chip lọc dính trên cùng khi cuộn (như YouTube): mục + các kênh
                stickyHeader(key = "chips") {
                    Row(Modifier.fillMaxWidth().background(Bg).horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        BigChip("Tất cả", cat == "") { cat = "" }
                        BigChip("Âm nhạc", cat == "am-nhac") { cat = "am-nhac" }
                        BigChip("Karaoke", cat == "karaoke") { cat = "karaoke" }
                        BigChip("Video", cat == "youtube-video") { cat = "youtube-video" }
                        BigChip("Phim bộ", cat == "phim-bo") { cat = "phim-bo" }
                        if (chans.isNotEmpty() && cat != "phim-bo") {
                            Box(Modifier.width(1.dp).height(22.dp).background(Color(0xFF3A3A3A)))
                            chans.take(30).forEach { (name, _) ->
                                Row(Modifier.clip(RoundedCornerShape(16.dp)).background(Color(0xFF2E2E2E)).clickable { toChannel(name) }
                                    .padding(start = 6.dp, end = 14.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                                    ChanAvatar(name, 28)
                                    Text(name, fontSize = 16.sp, color = Color.White, maxLines = 1, modifier = Modifier.padding(start = 6.dp))
                                }
                            }
                        }
                    }
                }
                item { msg?.let { Text(it, color = Green, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp)) } }
                if (cat == "" && cont.isNotEmpty()) item(key = "cont") {
                    YtCardRow("Xem tiếp", cont, null) { c, i ->
                        if (c.yt != null) { YtQueue.cards(cont, i, "Xem tiếp"); p.lib(c.id, c.name) }   // máy chủ phát tiếp đúng vị trí đã xem
                        else go(Screen.Detail(c.id))                                                 // phim bộ gom từ video: mở trang tập
                    }
                }
                val m0 = mine?.filter { it.optString("status") != "ready" }
                val m = if (showAllReq) m0 else m0?.take(3)
                if (!m.isNullOrEmpty()) {
                    item {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Section("Yêu cầu lưu của bạn (${m0!!.size})", 6)
                            if (m0.size > 3) Text(if (showAllReq) "Thu gọn" else "Xem tất cả ›", color = Muted, fontSize = 13.sp,
                                modifier = Modifier.padding(top = 6.dp).clickable { showAllReq = !showAllReq }.padding(6.dp))
                        }
                    }
                    items(m, key = { "r" + it.optInt("id") }) { r ->
                        val st = r.optString("status")
                        val sub = listOfNotNull(r.optString("kind_vi").ifEmpty { "Video" }, r.str("channel"),
                            if (st == "error") r.str("error") else null).joinToString(" · ")
                        val stv = r.optString("status_vi").ifEmpty { st } +
                            (if (st == "downloading" && r.optDouble("progress", 0.0) > 0) " ${r.optDouble("progress").toInt()}%" else "")
                        YtRow(r.str("thumb"), r.optString("title"), sub, stv, null, onPlay = { reload++ }, onSave = {})
                    }
                    item { Box(Modifier.fillMaxWidth().padding(vertical = 8.dp).height(1.dp).background(Color(0xFF2A2A2A))) }
                }
                val a = all
                if (a != null && a.isNotEmpty()) item {
                    Text((if (cat == "phim-bo") "${a.size} phim bộ" else "${maxOf(allTotal, a.size)} video đã lưu"),
                        color = Muted, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 4.dp))
                }
                when {
                    a == null -> item { Loading(Modifier.fillMaxWidth().height(80.dp)) }
                    a.isEmpty() -> item { Text(if (cat == "phim-bo") "Chưa có phim bộ nào (quản trị gom video thành phim bộ trên web)." else "Chưa có video nào được tải về. Chạm ô Tìm ở trên để tìm trên mạng.",
                        color = Muted, modifier = Modifier.padding(14.dp)) }
                    cat == "phim-bo" -> ytFeed(a, cols, "ser", null) { _, c -> go(Screen.Detail(c.id)) }
                    else -> {
                        ytFeed(a, cols, "a$cat-", toChannel) { i, c -> YtQueue.cards(a, i, "Đã tải về"); p.lib(c.id, c.name) }
                        if (a.size < allTotal && allCat == cat) item(key = "amore$cat") {
                            // cuộn tới cuối -> tải thêm trang sau
                            LaunchedEffect(cat, a.size) {
                                while (true) try {
                                    val (j, l) = ytPage("&cat=$cat", a.size, seed)
                                    if (allCat == cat && all === a) { all = a + l; allTotal = if (l.isEmpty()) a.size else j.optInt("total", allTotal) }
                                    break
                                } catch (e: CancellationException) { throw e } catch (_: Exception) { delay(3000) }   // mất mạng: thử lại
                            }
                            Loading(Modifier.fillMaxWidth().height(80.dp))
                        }
                    }
                }
            }
        }
    }
}

// ---------------- trang kênh ----------------

@Composable
fun YtChannelScreen(name: String, back: () -> Unit, go: (Screen) -> Unit, p: YtPlay) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var saved by remember { mutableStateOf<List<Card>>(emptyList()) }
    var savedTotal by remember { mutableIntStateOf(0) }
    val seed = remember { kotlin.random.Random.nextInt(1, Int.MAX_VALUE) }
    var asked by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var sort by rememberSaveable { mutableStateOf("new") }
    var kind by rememberSaveable { mutableStateOf("music") }
    var msg by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(reload) {
        asked = askedMap()
        try { val (j, l) = ytPage("&channel=" + enc(name), 0, seed); saved = l; savedTotal = j.optInt("total", l.size) }
        catch (e: CancellationException) { throw e } catch (_: Exception) {}
    }
    LaunchedEffect(reload) {
        try { data = App.api.get("/api/yt/channel?channel=" + enc(name)); err = null }
        catch (e: CancellationException) { throw e } catch (e: Exception) { if (data == null) err = e.message ?: "Lỗi" }
    }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message }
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
        } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message }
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
        } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message }
        vConfirm = false; vSending = false
    }
    val d = data
    val info = d?.optJSONObject("info")
    val vids = d?.optJSONArray("items").objs().let { l -> if (sort == "popular") l.sortedByDescending { it.optLong("views") } else l }
    val pls = d?.optJSONArray("playlists").objs()
    val cols = ytCols()
    Column(Modifier.statusBarsPadding()) {
        TitleBar(info?.str("name") ?: name, back)
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 90.dp)) {
            item {
                info?.str("banner")?.let { b ->
                    Box(Modifier.fillMaxWidth().padding(horizontal = 14.dp).aspectRatio(4.5f).clip(RoundedCornerShape(10.dp))) {
                        AsyncImage(model = App.api.url(b), contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
                    }
                }
                Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                    AsyncImage(model = App.api.url(info?.str("avatar")), contentDescription = null, contentScale = ContentScale.Crop,
                        modifier = Modifier.size(56.dp).clip(CircleShape).background(Bg2))
                    Column(Modifier.padding(start = 12.dp).weight(1f)) {
                        Text(info?.str("name") ?: name, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Color.White, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(listOfNotNull(info?.str("handle"), info?.int("followers")?.let { fmtViews(it) + " người đăng ký" },
                            d?.let { "${vids.size} video" }).joinToString(" · ").ifEmpty { "Đang lấy thông tin kênh…" }, fontSize = 12.sp, color = Muted)
                    }
                }
                KindChips(kind) { kind = it }
                msg?.let { Text(it, color = Green, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp)) }
            }
            if (saved.isNotEmpty()) {
                item { Section("Đã tải về (${maxOf(savedTotal, saved.size)})", 12) }
                item {
                    LazyRow(contentPadding = PaddingValues(horizontal = 14.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        itemsIndexed(saved, key = { _, c -> c.id }) { i, c ->
                            YtCard(c, Modifier.width(180.dp)) { YtQueue.cards(saved, i, "Kênh $name", vids); p.lib(c.id, c.name) }
                        }
                        if (saved.size < savedTotal) item(key = "smore") {
                            val cur = saved
                            LaunchedEffect(cur.size) {   // kéo tới cuối hàng -> tải thêm
                                try {
                                    val (j, l) = ytPage("&channel=" + enc(name), cur.size, seed)
                                    if (saved === cur) { saved = cur + l; savedTotal = if (l.isEmpty()) cur.size else j.optInt("total", savedTotal) }
                                } catch (e: CancellationException) { throw e } catch (_: Exception) {}
                            }
                            Box(Modifier.width(120.dp).height(100.dp), contentAlignment = Alignment.Center) { Text("Đang tải…", color = Muted, fontSize = 12.sp) }
                        }
                    }
                }
            }
            when {
                d == null && err != null -> item { ErrorBox(err!!) { err = null; reload++ } }
                d == null -> item { Text("Đang lấy video và danh sách phát của kênh…", color = Muted, modifier = Modifier.padding(14.dp)) }
                else -> {
                    if (pls.isNotEmpty()) {
                        item {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Section("Danh sách phát (${pls.size})")
                                Text(when { plSending -> "Đang gửi…"; plConfirm -> "Bấm lần nữa để lưu tất cả"; else -> "💾 Lưu tất cả" },
                                    color = if (plConfirm) Color(0xFFFFB74D) else Color.White, fontSize = 13.sp,
                                    modifier = Modifier.padding(top = 18.dp, start = 8.dp).clip(RoundedCornerShape(50)).background(Bg2)
                                        .clickable(enabled = !plSending) { saveAllPlaylists() }.padding(horizontal = 12.dp, vertical = 6.dp))
                            }
                        }
                        item {
                            LazyRow(contentPadding = PaddingValues(horizontal = 14.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                items(pls, key = { "pl:" + it.optString("id") }) { pp -> PlaylistCard(pp) { go(Screen.YtPlaylist(pp.optString("id"), pp.optString("title"), name)) } }
                            }
                        }
                    }
                    item {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Section("Video (${vids.size})")
                            Row(Modifier.padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                Chip("Mới nhất", sort == "new") { sort = "new" }
                                Chip("Phổ biến", sort == "popular") { sort = "popular" }
                            }
                        }
                    }
                    item {
                        val have = vids.count { it.str("available") != null }
                        val waiting = vids.count { it.str("available") == null && (it.optBoolean("requested") || asked.containsKey(it.optString("yt_id"))) }
                        val todo = vids.count { it.str("available") == null && !it.optBoolean("requested") && !asked.containsKey(it.optString("yt_id")) &&
                            !it.optBoolean("live") && !tooLong(it, kind) && it.str("skip") == null }
                        val started = have + waiting > 0
                        Row(Modifier.padding(horizontal = 14.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                            if (started) Text("Đã có $have/${vids.size}" + (if (waiting > 0) " · chờ tải $waiting" else ""), color = Muted, fontSize = 12.sp,
                                modifier = Modifier.padding(end = 8.dp))
                            if (todo > 0) Text(when { vSending -> "Đang gửi…"; vConfirm -> "Bấm lần nữa để lưu ${minOf(todo, 1000)} video"
                                    else -> "💾 ${if (started) "Lưu tiếp" else "Lưu tất cả"} ${minOf(todo, 1000)} video" },
                                color = if (vConfirm) Color(0xFFFFB74D) else Color.White, fontSize = 13.sp,
                                modifier = Modifier.clip(RoundedCornerShape(50)).background(Bg2)
                                    .clickable(enabled = !vSending) { saveAllVideos() }.padding(horizontal = 12.dp, vertical = 6.dp))
                        }
                    }
                    if (vids.isEmpty()) item { Text("Kênh chưa có video nào.", color = Muted, modifier = Modifier.padding(14.dp)) }
                    videoList(vids, "v$sort", "Kênh $name", asked, p, kind, cols) { save(it) }
                }
            }
        }
    }
}

@Composable
private fun PlaylistCard(pp: JSONObject, onClick: () -> Unit) {
    Column(Modifier.width(180.dp).clickable(onClick = onClick)) {
        Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(6.dp)).background(Bg2)) {
            AsyncImage(model = App.api.url(pp.str("thumb")), contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            Box(Modifier.align(Alignment.CenterEnd).fillMaxHeight().fillMaxWidth(0.38f).background(Color(0xB3000000)))
            Column(Modifier.align(Alignment.CenterEnd).fillMaxWidth(0.38f), horizontalAlignment = Alignment.CenterHorizontally) {
                Text(if (pp.optString("type") == "course") "🎓" else "☰", fontSize = 18.sp, color = Color.White)
                pp.int("count")?.let { Text("$it video", fontSize = 11.sp, color = Color.White) }
            }
        }
        Text(pp.optString("title"), fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = Color(0xFFDDDDDD), lineHeight = 15.sp,
            modifier = Modifier.padding(top = 4.dp))
    }
}

// ---------------- danh sách phát ----------------

@Composable
fun YtPlaylistScreen(id: String, title: String, channel: String, back: () -> Unit, p: YtPlay) {
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var asked by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var kind by rememberSaveable { mutableStateOf("music") }
    var msg by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var confirm by remember { mutableStateOf(false) }
    var sending by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(reload) { asked = askedMap() }
    LaunchedEffect(reload) {
        try { data = App.api.get("/api/yt/playlist?id=" + enc(id) + "&channel=" + enc(channel)); err = null }
        catch (e: CancellationException) { throw e } catch (e: Exception) { if (data == null) err = e.message ?: "Lỗi" }
    }
    fun save(it: JSONObject) = scope.launch {
        try { msg = ytSave(it, kind); reload++ } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message }
    }
    val list = data?.optJSONArray("items").objs()
    val todo = list.filter { it.str("available") == null && !it.optBoolean("requested") && !asked.containsKey(it.optString("yt_id"))
        && !it.optBoolean("live") && !tooLong(it, kind) }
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
        } catch (e: CancellationException) { throw e } catch (e: Exception) { msg = e.message }
        confirm = false; sending = false
    }
    val name = data?.str("title") ?: title
    val cols = ytCols()
    Column(Modifier.statusBarsPadding()) {
        TitleBar(name, back)
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 90.dp)) {
            item {
                Text("Danh sách phát · ${channel.ifEmpty { data?.str("channel") ?: "" }}" + (data?.let { " · ${list.size} video" } ?: ""),
                    color = Muted, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 14.dp))
                val have = list.count { it.str("available") != null }
                val queued = list.count { it.str("available") == null && (it.optBoolean("requested") || asked.containsKey(it.optString("yt_id"))) }
                val started = have + queued > 0
                if (data != null && started) Text("Đã có $have/${list.size}" + (if (queued > 0) " · đang chờ tải $queued" else ""),
                    color = Green, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 4.dp))
                Box(Modifier.padding(vertical = 6.dp)) { KindChips(kind) { kind = it } }
                val batch = todo.take(1000)
                if (data != null && batch.isNotEmpty()) {
                    val mins = batch.sumOf { it.optInt("duration") } / 60
                    val t = when {
                        sending -> "Đang gửi…"
                        confirm -> "Chạm lần nữa để lưu ${batch.size} video (~${"%.1f".format(mins * 12 / 1000.0)} GB)"
                        started -> "💾 Lưu tiếp ${batch.size} video" + (if (todo.size > batch.size) " · ${todo.size - batch.size} để đợt sau" else " còn lại")
                        else -> "💾 Lưu cả danh sách (${batch.size} video)" + (if (todo.size > batch.size) " · ${todo.size - batch.size} để đợt sau" else "")
                    }
                    if (confirm) RedButton(t, Modifier.fillMaxWidth().padding(horizontal = 14.dp)) { if (!sending) saveAll() }
                    else GreyButton(t, Modifier.fillMaxWidth().padding(horizontal = 14.dp)) { if (!sending) saveAll() }
                }
                msg?.let { Text(it, color = Green, fontSize = 13.sp, modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp)) }
                if (list.isNotEmpty()) Box(Modifier.padding(horizontal = 14.dp, vertical = 8.dp)) {
                    RedButton("▶  Phát tất cả", Modifier.fillMaxWidth()) {
                        val i = list.indexOfFirst { !it.optBoolean("live") && !it.optBoolean("too_long") }.coerceAtLeast(0)
                        val v = list[i]
                        YtQueue.videos(list, i, "Danh sách phát: $name")
                        val av = v.str("available")
                        if (av != null) p.lib(av, v.optString("title")) else p.yt(v.optString("yt_id"), v.optString("title"), v.str("channel"))
                    }
                }
            }
            when {
                data == null && err != null -> item { ErrorBox(err!!) { err = null; reload++ } }
                data == null -> item { Text("Đang lấy danh sách phát…", color = Muted, modifier = Modifier.padding(14.dp)) }
                list.isEmpty() -> item { Text("Danh sách phát trống.", color = Muted, modifier = Modifier.padding(14.dp)) }
                else -> videoList(list, "p", "Danh sách phát: $name", asked, p, kind, cols) { save(it) }
            }
        }
    }
}

/** Thẻ của hàng "Xem tiếp" trong mục Video: chỉ thẻ video (YouTube/Facebook, phim bộ gom từ video). */
fun continueVideos(rows: List<Row>): List<Card> = rows.firstOrNull { it.key == "continue" }?.items.orEmpty().filter { it.isYt }

/** Hàng thẻ video 16:9. */
@Composable
fun YtCardRow(title: String, items: List<Card>, onMore: (() -> Unit)?, play: (Card, Int) -> Unit) {
    Column(Modifier.padding(top = 14.dp)) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.weight(1f))
            if (onMore != null) Text("Xem tất cả ›", fontSize = 15.sp, color = Muted, modifier = Modifier.clickable(onClick = onMore).padding(4.dp))
        }
        LazyRow(contentPadding = PaddingValues(horizontal = 14.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            itemsIndexed(items, key = { _, c -> c.id }) { i, c -> YtCard(c, Modifier.width(200.dp)) { play(c, i) } }
        }
    }
}

