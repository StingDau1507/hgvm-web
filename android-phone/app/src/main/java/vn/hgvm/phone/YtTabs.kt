package vn.hgvm.phone

import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

// ---------------- Y1–Y2 (0.9.22): thanh dưới mục Video = Trang chủ / Kênh / Thư viện / Tôi ----------------
// Máy chủ KHÔNG đổi: Kênh = danh sách kênh của /api/search?yt=1; Thư viện = /api/home (Xem tiếp), /api/watchlist (Xem sau),
// /api/history (Đã xem) – chỉ lấy thẻ video (isYt), mục Phim không bị ảnh hưởng.

/** Chip to (chữ 16 sp, vùng chạm cao ~42 dp) cho mục Video. */
@Composable
fun BigChip(text: String, on: Boolean, onClick: () -> Unit) {
    Text(text, fontSize = 16.sp, fontWeight = FontWeight.Medium, color = if (on) Color.Black else Color.White, maxLines = 1,
        modifier = Modifier.clip(RoundedCornerShape(20.dp)).background(if (on) Color.White else Color(0xFF2E2E2E))
            .clickable(onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp))
}

/** Tiêu đề lớn của tab (Kênh, Thư viện). */
@Composable
private fun TabTitle(t: String) =
    Text(t, fontSize = 24.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 8.dp))

/** Mở thẻ video: video đã lưu -> phát (máy chủ phát tiếp đúng chỗ, có hàng chờ); phim bộ gom từ video -> trang tập. */
fun openYtCard(list: List<Card>, i: Int, c: Card, label: String, go: (Screen) -> Unit, p: YtPlay) {
    if (c.yt != null) { YtQueue.cards(list, i, label); p.lib(c.id, c.name) } else go(Screen.Detail(c.id))
}

/** Bộ đếm "màn hình hiện lại" (quay về từ trình phát) để làm mới tiến độ. */
@Composable
fun resumeGen(): Int {
    var gen by remember { mutableIntStateOf(0) }
    val life = LocalLifecycleOwner.current
    DisposableEffect(life) {
        val obs = LifecycleEventObserver { _, ev -> if (ev == Lifecycle.Event.ON_RESUME) gen++ }
        life.lifecycle.addObserver(obs); onDispose { life.lifecycle.removeObserver(obs) }
    }
    return gen
}

// ---------------- Xem sau (dùng danh sách /api/watchlist của tài khoản, chỉ thẻ video) ----------------

object YtLater {
    /** Mã các video đang trong Xem sau (để nút trên thẻ hiện đúng ✓). */
    val ids = MutableStateFlow<Set<String>>(emptySet())

    suspend fun load(): List<Card> {
        val l = laterVideos(cards(App.api.get("/api/watchlist").optJSONArray("items")))
        ids.value = l.map { it.id }.toSet()
        return l
    }

    suspend fun toggle(c: Card) {
        val on = c.id in ids.value
        try {
            if (on) App.api.delete("/api/watchlist/${c.id}") else App.api.post("/api/watchlist/${c.id}")
            ids.value = if (on) ids.value - c.id else ids.value + c.id
            toast(if (on) "Đã bỏ khỏi Xem sau" else "Đã thêm vào Xem sau")
        } catch (e: CancellationException) { throw e } catch (e: Exception) { toast(e.message ?: "Lỗi") }
    }

    private fun toast(s: String) = Toast.makeText(App.I, s, Toast.LENGTH_SHORT).show()
}

/** Xem sau: chỉ video (thẻ Phim trong cùng danh sách thuộc mục Phim). */
fun laterVideos(all: List<Card>): List<Card> = all.filter { it.isYt }

/** Đã xem: lịch sử (/api/history, mới nhất trước) – chỉ video, mỗi video một lần, tiến độ theo lần xem gần nhất. */
fun watchedVideos(items: List<JSONObject>): List<Card> = items.mapNotNull { j ->
    card(j)?.let { c ->
        val pos = j.optDouble("position", 0.0); val dur = j.optDouble("duration", 0.0)
        c.copy(progress = if (j.optBoolean("finished")) 100 else if (dur > 0) (100 * pos / dur).toInt().coerceIn(0, 100) else c.progress)
    }
}.filter { it.isYt }.distinctBy { it.id }

/** Nút "Xem sau" trên thẻ video (chạm: thêm / bỏ). */
@Composable
fun LaterButton(c: Card) {
    val ids by YtLater.ids.collectAsState()
    val on = c.id in ids
    val scope = rememberCoroutineScope()
    Text(if (on) "✓ Xem sau" else "+ Xem sau", fontSize = 13.sp, color = if (on) Color(0xFF7EE787) else Color.White, maxLines = 2,
        textAlign = TextAlign.Center,
        modifier = Modifier.padding(start = 4.dp, end = 8.dp).width(76.dp).clip(RoundedCornerShape(18.dp)).background(Color(0xFF2E2E2E))
            .clickable { scope.launch { YtLater.toggle(c) } }.padding(horizontal = 6.dp, vertical = 9.dp))
}

// ---------------- tab Kênh ----------------

/** Lọc + sắp kênh: "n" = nhiều video trước (bằng nhau theo tên), "az" = tên A–Z (tiếng Việt). */
fun channelList(all: List<Pair<String, Int>>, q: String, sort: String): List<Pair<String, Int>> {
    val t = q.trim().lowercase()
    val f = all.filter { it.first.isNotBlank() && (t.isEmpty() || it.first.lowercase().contains(t)) }
    val col = java.text.Collator.getInstance(java.util.Locale.forLanguageTag("vi"))
    return if (sort == "az") f.sortedWith(compareBy(col) { it.first })
    else f.sortedWith(compareByDescending<Pair<String, Int>> { it.second }.thenBy(col) { it.first })
}

@Composable
fun YtChannelsScreen(go: (Screen) -> Unit) {
    var chans by remember { mutableStateOf<List<Pair<String, Int>>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var q by rememberSaveable { mutableStateOf("") }
    var sort by rememberSaveable { mutableStateOf("n") }
    LaunchedEffect(reload) {
        try {
            chans = App.api.get("/api/search?yt=1&limit=1").optJSONArray("channels").objs().map { it.optString("name") to it.optInt("n") }
            err = null
        } catch (e: CancellationException) { throw e } catch (e: Exception) { if (chans == null) err = e.message ?: "Lỗi" }
    }
    val list = channelList(chans.orEmpty(), q, sort)
    Column(Modifier.statusBarsPadding()) {
        TabTitle("Kênh")
        OutlinedTextField(q, { q = it }, placeholder = { Text("Tìm kênh", fontSize = 17.sp) }, singleLine = true,
            shape = RoundedCornerShape(26.dp), textStyle = TextStyle(fontSize = 17.sp, color = Color.White),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp))
        Row(Modifier.padding(horizontal = 12.dp, vertical = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            BigChip("Nhiều video", sort == "n") { sort = "n" }
            BigChip("Tên A–Z", sort == "az") { sort = "az" }
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 90.dp)) {
            val c = chans
            when {
                c == null && err != null -> item { ErrorBox(err!!) { err = null; reload++ } }
                c == null -> item { Loading(Modifier.fillMaxWidth().height(80.dp)) }
                list.isEmpty() -> item {
                    Text(if (c.isEmpty()) "Chưa có kênh nào (chưa có video nào được tải về)." else "Không có kênh nào khớp \"${q.trim()}\".",
                        color = Muted, fontSize = 17.sp, modifier = Modifier.padding(16.dp))
                }
                else -> items(list, key = { "ch:" + it.first }) { (name, n) ->
                    Row(Modifier.fillMaxWidth().clickable { go(Screen.YtChannel(name)) }.padding(horizontal = 16.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        ChanAvatar(name, 52)
                        Column(Modifier.weight(1f).padding(start = 14.dp)) {
                            Text(name, color = Color.White, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text("$n video đã lưu", color = Muted, fontSize = 14.sp)
                        }
                        Text("›", color = Muted, fontSize = 28.sp, modifier = Modifier.padding(start = 8.dp))
                    }
                }
            }
        }
    }
}

// ---------------- tab Thư viện ----------------

/** Ba phần của Thư viện: khoá, nhãn. */
val LIB_TABS = listOf("cont" to "Xem tiếp", "later" to "Xem sau", "seen" to "Đã xem")

@Composable
fun YtLibraryScreen(go: (Screen) -> Unit, p: YtPlay) {
    var tab by rememberSaveable { mutableStateOf("cont") }
    var cont by remember { mutableStateOf<List<Card>?>(null) }
    var later by remember { mutableStateOf<List<Card>?>(null) }
    var seen by remember { mutableStateOf<List<Card>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var retry by remember { mutableIntStateOf(0) }
    val gen = resumeGen()
    LaunchedEffect(gen, retry) {   // mỗi lần quay lại (từ trình phát) đọc lại để đúng tiến độ
        try {
            cont = continueVideos(rows(App.api.get("/api/home")))
            later = YtLater.load()
            seen = watchedVideos(App.api.get("/api/history").optJSONArray("items").objs())
            err = null
        } catch (e: CancellationException) { throw e } catch (e: Exception) { err = e.message ?: "Lỗi" }
    }
    val laterIds by YtLater.ids.collectAsState()
    val label = LIB_TABS.first { it.first == tab }.second
    val list = when (tab) { "cont" -> cont; "later" -> later?.filter { it.id in laterIds }; else -> seen }
    val cols = ytCols()
    Column(Modifier.statusBarsPadding()) {
        TabTitle("Thư viện")
        Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            LIB_TABS.forEach { (k, l) -> BigChip(l, tab == k) { tab = k } }
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(top = 8.dp, bottom = 90.dp)) {
            when {
                list == null && err != null -> item { ErrorBox(err!!) { err = null; retry++ } }
                list == null -> item { Loading(Modifier.fillMaxWidth().height(80.dp)) }
                list.isEmpty() -> item {
                    Text(when (tab) {
                        "cont" -> "Chưa có video nào đang xem dở."
                        "later" -> "Chưa có video nào. Chạm \"+ Xem sau\" dưới video ở Trang chủ để thêm."
                        else -> "Chưa xem video nào."
                    }, color = Muted, fontSize = 17.sp, modifier = Modifier.padding(16.dp))
                }
                else -> ytFeed(list, cols, "lib$tab-", { go(Screen.YtChannel(it)) }) { i, c -> openYtCard(list, i, c, label, go, p) }
            }
        }
    }
}
