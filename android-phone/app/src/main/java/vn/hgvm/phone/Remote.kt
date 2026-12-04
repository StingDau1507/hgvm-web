package vn.hgvm.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableDoubleStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Điện thoại -> TV (app HGVM TV đang mở, cùng tài khoản): danh sách TV, gửi lệnh qua tvsvc /tv/remote/… */
object TvRemote {
    data class Tv(val id: String, val name: String, val profile: String, val state: JSONObject?)
    data class CastReq(val titleId: String, val episodeId: String?, val start: Double?, val label: String)

    val devices = MutableStateFlow<List<Tv>>(emptyList())
    val cast = MutableStateFlow<CastReq?>(null)
    /** TV vừa điều khiển (mở màn điều khiển). */
    val current = MutableStateFlow<String?>(null)

    suspend fun refresh(): List<Tv> {
        val l = try {
            val a = App.api.get("/tv/remote/devices").optJSONArray("devices")
            (0 until (a?.length() ?: 0)).map { i ->
                val o = a!!.getJSONObject(i)
                Tv(o.optString("id"), o.optString("name"), o.optString("profile"), o.optJSONObject("state")?.takeIf { it.has("title_id") })
            }
        } catch (_: Exception) { return devices.value }
        devices.value = l
        return l
    }

    suspend fun send(dev: String, cmd: String, extra: JSONObject.() -> Unit = {}): String? = try {
        App.api.post("/tv/remote/send", JSONObject().put("device", dev).put("cmd", cmd).apply(extra)); null
    } catch (e: Exception) { e.message ?: "Lỗi" }

    suspend fun play(dev: String, r: CastReq): String? = send(dev, "play") {
        put("title_id", r.titleId); put("episode_id", r.episodeId); put("label", r.label); r.start?.let { put("start", it) }
    }
}

/** Hộp chọn TV khi bấm "Phát trên TV" (gắn ở khung chính). */
@Composable
fun CastHost(openRemote: () -> Unit, pairTv: () -> Unit) {
    val req by TvRemote.cast.collectAsState()
    val r = req ?: return
    val tvs by TvRemote.devices.collectAsState()
    var err by remember(r) { mutableStateOf<String?>(null) }
    var busy by remember(r) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(r) { TvRemote.refresh() }
    fun go(t: TvRemote.Tv) {
        busy = true
        scope.launch {
            err = TvRemote.play(t.id, r)
            busy = false
            if (err == null) { TvRemote.current.value = t.id; TvRemote.cast.value = null; openRemote() }
        }
    }
    AlertDialog(onDismissRequest = { TvRemote.cast.value = null },
        title = { Text("Phát trên TV") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(r.label, color = Muted, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (tvs.isEmpty()) Text("Không thấy TV nào. Mở app HGVM Phim trên TV (cùng tài khoản) rồi thử lại.\n" +
                    "TV chưa ghép thì bấm \"Ghép TV mới\".", fontSize = 14.sp)
                tvs.forEach { t ->
                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(Color(0xFF2A2A2A)).clickable(enabled = !busy) { go(t) }
                        .padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("📺", fontSize = 20.sp)
                        Column(Modifier.padding(start = 10.dp).weight(1f)) {
                            Text(t.name, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
                            Text(t.state?.optString("label")?.let { "Đang phát: $it" } ?: "Đang mở · hồ sơ ${t.profile}", color = Muted, fontSize = 12.sp,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                    }
                }
                if (busy) Text("Đang gửi…", color = Muted, fontSize = 13.sp)
                err?.let { Text(it, color = Color(0xFFFF8A80), fontSize = 13.sp) }
            }
        },
        confirmButton = { TextButton(onClick = { scope.launch { TvRemote.refresh() } }) { Text("Tìm lại") } },
        dismissButton = { TextButton(onClick = { TvRemote.cast.value = null; pairTv() }) { Text("Ghép TV mới") } })
}

/** Thanh nhỏ ở đáy khi có TV đang phát – bấm để mở điều khiển. */
@Composable
fun NowOnTvBar(open: (String) -> Unit) {
    val tvs by TvRemote.devices.collectAsState()
    LaunchedEffect(Unit) { while (true) { if (App.I.foreground > 0) TvRemote.refresh(); delay(8000) } } // app ở nền: thôi hỏi (đỡ pin)
    val t = tvs.firstOrNull { it.state != null } ?: return
    val s = t.state!!
    Row(Modifier.fillMaxWidth().background(Color(0xFF2A1416)).clickable { TvRemote.current.value = t.id; open(t.id) }
        .padding(horizontal = 14.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("📺", fontSize = 18.sp)
        Column(Modifier.weight(1f).padding(start = 10.dp)) {
            Text(s.optString("label"), color = Color.White, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text("Đang phát trên ${t.name} · bấm để điều khiển", color = Muted, fontSize = 11.sp, maxLines = 1)
        }
        Text(if (s.optBoolean("playing")) "❚❚" else "▶\uFE0E", color = Color.White, fontSize = 20.sp,
            modifier = Modifier.clickable { App.I.scope.launch { TvRemote.send(t.id, "toggle"); delay(400); TvRemote.refresh() } }.padding(6.dp))
    }
}

@Composable
private fun RoundBtn(t: String, size: Int = 56, big: Boolean = false, onClick: () -> Unit) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(if (big) Red else Color(0xFF2E2E2E)).clickable(onClick = onClick),
        contentAlignment = Alignment.Center) {
        Text(t, color = Color.White, fontSize = if (big) 28.sp else 15.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center)
    }
}

/** Màn điều khiển TV. */
@Composable
fun RemoteScreen(devId: String, back: () -> Unit) {
    val tvs by TvRemote.devices.collectAsState()
    val t = tvs.firstOrNull { it.id == devId }
    val scope = rememberCoroutineScope()
    var err by remember { mutableStateOf<String?>(null) }
    // vị trí nội suy giữa 2 lần hỏi (TV báo mỗi ~5 s)
    var basePos by remember { mutableDoubleStateOf(0.0) }
    var baseAt by remember { mutableLongStateOf(0L) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var drag by remember { mutableStateOf<Float?>(null) }
    var gone by remember { mutableStateOf(0) }
    LaunchedEffect(devId) {
        while (true) {
            if (App.I.foreground > 0) {
                val l = TvRemote.refresh()
                gone = if (l.none { it.id == devId }) gone + 1 else 0
            }
            delay(1500)
        }
    }
    LaunchedEffect(t?.state?.toString()) {
        t?.state?.let { basePos = it.optDouble("pos", 0.0); baseAt = System.currentTimeMillis() }
    }
    LaunchedEffect(Unit) { while (true) { now = System.currentTimeMillis(); delay(500) } }
    fun cmd(c: String, extra: JSONObject.() -> Unit = {}) {
        scope.launch {
            err = TvRemote.send(devId, c, extra)
            if (c == "seek" || c == "seek_by") baseAt = 0 // chờ TV báo vị trí mới
            delay(350); TvRemote.refresh()
        }
    }
    Column(Modifier.fillMaxSize().statusBarsPadding().verticalScroll(rememberScrollState())) {
        TitleBar(t?.name ?: "TV", back)
        if (t == null) {
            Text(if (gone > 2) "TV không còn mở app HGVM Phim (hoặc đã tắt)." else "Đang tìm TV…", color = Muted,
                modifier = Modifier.padding(24.dp))
            return@Column
        }
        val s = t.state
        val tid = s?.optString("title_id")
        var poster by remember { mutableStateOf<String?>(null) }
        LaunchedEffect(tid) {
            poster = if (tid.isNullOrEmpty()) null else try { App.api.get("/api/titles/$tid").let { it.optString("poster").ifEmpty { null } } } catch (_: Exception) { null }
        }
        Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Box(Modifier.width(170.dp).aspectRatio(2f / 3f).clip(RoundedCornerShape(8.dp)).background(Bg2)) {
                AsyncImage(model = App.api.url(poster), contentDescription = null,
                    contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
                if (s == null) Text("📺", fontSize = 48.sp, modifier = Modifier.align(Alignment.Center))
            }
            VSpace(14)
            Text(s?.optString("label") ?: "TV đang ở màn hình chính", color = Color.White, fontSize = 18.sp, fontWeight = FontWeight.Bold,
                textAlign = TextAlign.Center)
            Text("Hồ sơ trên TV: ${t.profile}", color = Muted, fontSize = 12.sp)
            if (s != null) {
                val dur = s.optDouble("dur", 0.0)
                val playing = s.optBoolean("playing")
                val pos = (basePos + if (playing && baseAt > 0) (now - baseAt) / 1000.0 else 0.0).coerceIn(0.0, if (dur > 0) dur else Double.MAX_VALUE)
                VSpace(10)
                if (dur > 0) {
                    Slider(value = drag ?: (pos / dur).toFloat(), onValueChange = { drag = it },
                        onValueChangeFinished = { drag?.let { f -> cmd("seek") { put("pos", f * dur) } }; drag = null },
                        colors = SliderDefaults.colors(thumbColor = Red, activeTrackColor = Red))
                    Row(Modifier.fillMaxWidth()) {
                        Text(fmtTime(drag?.let { it * dur } ?: pos), color = Muted, fontSize = 12.sp, modifier = Modifier.weight(1f))
                        Text(fmtTime(dur), color = Muted, fontSize = 12.sp)
                    }
                }
                VSpace(14)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly, verticalAlignment = Alignment.CenterVertically) {
                    RoundBtn("−30") { cmd("seek_by") { put("pos", -30) } }
                    RoundBtn("−10") { cmd("seek_by") { put("pos", -10) } }
                    RoundBtn(if (playing) "❚❚" else "▶\uFE0E", 76, big = true) { cmd("toggle") }
                    RoundBtn("+10") { cmd("seek_by") { put("pos", 10) } }
                    RoundBtn("+30") { cmd("seek_by") { put("pos", 30) } }
                }
                VSpace(18)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val w = Modifier.weight(1f)
                    if (s.optBoolean("subs")) RedButton("Phụ đề", w) { cmd("subs") } else GreyButton("Phụ đề", w) { cmd("subs") }
                    if (!s.optString("episode_id").let { it.isEmpty() || it == "null" }) GreyButton("Tập tiếp", w) { cmd("next") }
                    GreyButton("Dừng", w) { cmd("stop") }
                }
            }
            VSpace(22)
            Text("Âm lượng TV", color = Muted, fontSize = 12.sp)
            VSpace(6)
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                RoundBtn("🔉") { cmd("vol_down") }
                RoundBtn("🔇") { cmd("mute") }
                RoundBtn("🔊") { cmd("vol_up") }
            }
            err?.let { Text(it, color = Color(0xFFFF8A80), fontSize = 13.sp, modifier = Modifier.padding(top = 12.dp)) }
            VSpace(24)
        }
    }
}

/** Ghép TV mới: nhập mã đang hiện trên TV (màn "Ghép với tài khoản"). Chỉ làm được trong mạng nhà. */
@Composable
fun PairTvScreen(back: () -> Unit) {
    var code by remember { mutableStateOf("") }
    var found by remember { mutableStateOf<JSONObject?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    var done by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val conn by Conn.state.collectAsState()
    val home = (conn as? Conn.State.Ready)?.home == true
    Column(Modifier.fillMaxSize().statusBarsPadding().imePadding().verticalScroll(rememberScrollState())) {
        TitleBar("Ghép TV mới", back)
        Column(Modifier.padding(horizontal = 18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("1. Cài và mở app HGVM Phim trên TV.\n2. TV hiện một mã (ví dụ ABCD-1234).\n3. Nhập mã đó vào đây – TV sẽ vào thẳng tài khoản của bạn.",
                color = Color(0xFFDDDDDD), fontSize = 14.sp, lineHeight = 21.sp)
            if (!home) Text("Điện thoại đang ở ngoài mạng nhà. Ghép TV chỉ làm được khi điện thoại nối Wi-Fi nhà.",
                color = Color(0xFFFFB74D), fontSize = 13.sp)
            if (done) {
                Text("✓ Đã ghép ${found?.optString("name") ?: "TV"}. TV sẽ vào trang chủ sau vài giây.", color = Color(0xFF81C784), fontSize = 15.sp)
                RedButton("Xong", Modifier.fillMaxWidth()) { back() }
                return@Column
            }
            OutlinedTextField(code, { code = it.uppercase().take(12); found = null; msg = null }, singleLine = true,
                label = { Text("Mã trên TV") }, modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters))
            val f = found
            if (f == null) RedButton(if (busy) "Đang tìm…" else "Tiếp tục", Modifier.fillMaxWidth(), enabled = !busy && code.length >= 4) {
                busy = true
                scope.launch {
                    try { found = App.api.get("/tv/pair/lookup?code=" + java.net.URLEncoder.encode(code, "UTF-8")); msg = null }
                    catch (e: Exception) { msg = e.message }
                    busy = false
                }
            } else {
                Text("Ghép TV \"${f.optString("name")}\" (${f.optString("model")}) vào tài khoản này?", color = Color.White, fontSize = 15.sp)
                RedButton(if (busy) "Đang ghép…" else "Ghép TV", Modifier.fillMaxWidth(), enabled = !busy) {
                    busy = true
                    scope.launch {
                        try { App.api.post("/tv/pair/approve", JSONObject().put("code", code)); done = true; msg = null }
                        catch (e: Exception) { msg = e.message }
                        busy = false
                    }
                }
                GreyButton("Không phải TV này", Modifier.fillMaxWidth()) { found = null; code = "" }
            }
            msg?.let { Text(it, color = Color(0xFFFF8A80), fontSize = 13.sp) }
        }
    }
}
