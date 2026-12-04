package vn.hgvm.tv

import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.LocalBringIntoViewSpec
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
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
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.layout.ContentScale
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

/** Mở thẻ: phim trong thư viện -> trang phim; phim chưa có (x-...) -> trang Khám phá để yêu cầu. */
fun openCard(nav: Nav, c: Card) = nav.go(Screen.Detail(c.id))

private fun requestBody(kind: String, tmdbId: Int?, title: String, year: Int?, poster: String?) = JSONObject().apply {
    put("kind", kind); put("title", title)
    if (tmdbId != null) put("tmdb_id", tmdbId)
    if (year != null) put("year", year)
    if (poster != null) put("poster_url", poster)
}

// ================= Khám phá (phim chưa có trong thư viện) =================
@Composable
fun ExploreScreen(nav: Nav) {
    var kind by rememberSaveable { mutableStateOf<String?>(null) }
    var sort by rememberSaveable { mutableStateOf("popular") }
    var src by rememberSaveable { mutableStateOf(true) }
    val q = buildString {
        append("sort=$sort")
        kind?.let { append("&kind=$it") }
        if (src) append("&source=1")
    }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.padding(start = 48.dp, top = 24.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("Khám phá", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(end = 24.dp))
            listOf(null to "Tất cả", "movie" to "Phim lẻ", "tv" to "Phim bộ").forEach { (k, l) -> Chip(l, kind == k) { kind = k } }
            Spacer(Modifier.width(18.dp))
            Chip(if (src) "✓ Có nguồn (tải nhanh)" else "Có nguồn (tải nhanh)", src) { src = !src }
        }
        Row(Modifier.padding(start = 48.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            listOf("popular" to "Phổ biến", "rating" to "Đánh giá cao", "new" to "Mới ra", "votes" to "Nhiều lượt xem").forEach { (k, l) ->
                Chip(l, sort == k) { sort = k }
            }
        }
        Text("Phim chưa có trong thư viện. Chọn phim rồi bấm \"Yêu cầu\" – phim có nguồn thường tải về trong vài giờ.",
            color = Color.Gray, fontSize = 13.sp, modifier = Modifier.padding(start = 48.dp, bottom = 8.dp))
        androidx.compose.runtime.key(q) { PagedGrid("/api/explore?$q", "explore", nav) }
    }
}

// ================= Trang phim chưa có =================
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ExternalDetailScreen(id: String, nav: Nav) {
    // id = x-{kind}-{tmdb_id}
    val parts = id.split("-")
    val kind = parts.getOrNull(1) ?: "movie"
    val tmdbId = parts.getOrNull(2)?.toIntOrNull() ?: 0
    var d by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(reload) {
        try {
            val j = App.api.get("/api/explore/$kind/$tmdbId")
            val own = j.str("title_id")
            if (own != null) { nav.back(); nav.go(Screen.Detail(own)); return@LaunchedEffect } // đã có trong thư viện
            d = j; err = null
        } catch (e: Exception) { if (d == null) err = e.message }
    }
    val j = d
    if (j == null) { if (err != null) ErrorBox(err!!) { err = null; reload++ } else Loading(); return }
    val name = j.optString("name")
    val req = j.optJSONObject("request")
    val mine = req?.optJSONObject("mine")
    val others = req?.optInt("others") ?: 0
    val dl = j.optJSONObject("download")
    val source = j.optBoolean("source")
    val btnFr = remember { FocusRequester() }
    // focus lại nút chính khi trạng thái đổi (sau khi gửi yêu cầu nút "Yêu cầu" biến mất -> focus rơi sang "Quay lại")
    LaunchedEffect(mine != null || dl != null) { delay(50); try { btnFr.requestFocus() } catch (_: Exception) {} }

    Box(Modifier.fillMaxSize()) {
        Img(j.str("backdrop_hd"), Modifier.fillMaxSize())
        Box(Modifier.fillMaxSize().background(Brush.horizontalGradient(0f to Bg, 0.55f to Color(0xDD141414), 1f to Color(0x55141414))))
        Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0.5f to Color.Transparent, 1f to Bg)))
        CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
            LazyColumn(contentPadding = PaddingValues(top = 40.dp, bottom = 48.dp)) {
                item {
                    Column(Modifier.padding(start = 48.dp, end = 48.dp).width(680.dp)) {
                        Text("CHƯA CÓ TRONG THƯ VIỆN", color = Color(0xFFFFB74D), fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        val logo = j.str("logo")
                        if (logo != null) Img(logo, Modifier.padding(top = 6.dp).height(90.dp).width(360.dp), ContentScale.Fit, Alignment.CenterStart)
                        else Text(name, fontSize = 34.sp, fontWeight = FontWeight.Bold, color = Color.White)
                        if (logo != null) Text(name, fontSize = 18.sp, color = Color.White, modifier = Modifier.padding(top = 4.dp))
                        j.str("name_en")?.takeIf { it != name }?.let { Text(it, color = Color(0xFFAAAAAA), fontSize = 14.sp) }
                        Spacer(Modifier.height(8.dp))
                        MetaLine(listOf(j.int("year")?.toString(), j.dbl("rating")?.let { "★ %.1f".format(it) },
                            j.int("runtime")?.takeIf { it > 0 }?.let { "${it / 60}g ${it % 60}p".removePrefix("0g ") },
                            j.str("content_rating"), j.int("seasons_count")?.let { "$it phần" },
                            if (kind == "tv") "Phim bộ" else "Phim lẻ"))
                        Text(j.optJSONArray("genres").strs().joinToString(" · "), color = Color(0xFFAAAAAA), fontSize = 14.sp,
                            modifier = Modifier.padding(top = 4.dp))
                        j.str("overview")?.let {
                            Text(it, color = Color(0xFFDDDDDD), fontSize = 15.sp, maxLines = 5, overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.padding(top = 12.dp), lineHeight = 21.sp)
                        }
                        val cast = j.optJSONArray("cast").objs().take(5).map { it.optString("name") }.filter { it.isNotBlank() }
                        if (cast.isNotEmpty()) Text("Diễn viên: " + cast.joinToString(", "), color = Color(0xFF999999), fontSize = 13.sp,
                            modifier = Modifier.padding(top = 8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Spacer(Modifier.height(14.dp))
                        // trạng thái
                        val status = when {
                            dl != null -> "Đang tải về máy chủ… ${dl.optInt("pct")}% (${dl.optInt("files_done")}/${dl.optInt("files_total")} file)"
                            mine != null -> "Bạn đã yêu cầu phim này · " + (if (mine.optString("status") == "approved") "đã duyệt, đang tìm" else "chờ duyệt") +
                                (if (others > 0) " · $others người khác cũng muốn xem" else "")
                            req?.optBoolean("rejected") == true -> "Yêu cầu trước của bạn đã bị từ chối"
                            others > 0 -> "$others người khác đã yêu cầu phim này"
                            source -> "Đã có nguồn – yêu cầu là tự tải về (thường vài giờ)"
                            else -> "Chưa có nguồn – quản trị sẽ tìm sau khi bạn yêu cầu"
                        }
                        Text(status, color = if (mine != null || dl != null) Color(0xFF7EE787) else Color(0xFFDDDDDD), fontSize = 15.sp)
                        if (j.optBoolean("quota_paused")) Text("Nguồn tải đang tạm hết lượt hôm nay, sẽ tải tiếp sau.", color = Color.Gray, fontSize = 13.sp)
                        Spacer(Modifier.height(14.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            if (mine == null && dl == null) {
                                Button(onClick = {
                                    if (busy) return@Button
                                    busy = true
                                    scope.launch {
                                        try {
                                            App.api.post("/api/requests", requestBody(kind, tmdbId, name, j.int("year"), j.str("poster")))
                                            msg = "Đã gửi yêu cầu. Khi phim có, nó sẽ hiện trong thư viện và mục Yêu cầu phim."
                                            reload++
                                        } catch (e: Exception) { msg = e.message }
                                        busy = false
                                    }
                                }, modifier = Modifier.focusRequester(btnFr)) { Text("＋  Yêu cầu phim này") }
                            } else {
                                Button(onClick = { nav.go(Screen.Requests()) }, modifier = Modifier.focusRequester(btnFr)) { Text("Xem yêu cầu của tôi") }
                            }
                            Button(onClick = { nav.back() }, colors = ButtonDefaults.colors(containerColor = Color(0x44FFFFFF))) { Text("Quay lại") }
                        }
                        msg?.let { Text(it, color = Color(0xFF7EE787), modifier = Modifier.padding(top = 10.dp)) }
                    }
                }
                val sim = cards(j.optJSONArray("similar"))
                if (sim.isNotEmpty()) item {
                    Spacer(Modifier.height(24.dp))
                    CardRow("Phim tương tự chưa có", sim, false, "x:$id", onFocus = {}) { openCard(nav, it) }
                }
            }
        }
    }
}

// ================= Yêu cầu phim =================
private val REQ_STATUS = mapOf("pending" to "Chờ duyệt", "approved" to "Đã duyệt, đang tìm", "rejected" to "Từ chối", "available" to "Đã có")

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun RequestsScreen(nav: Nav, initial: String = "") {
    var q by rememberSaveable { mutableStateOf(initial) }
    val firstFr = remember { FocusRequester() }
    var autoFocused by rememberSaveable { mutableStateOf(false) }
    var kind by rememberSaveable { mutableStateOf("movie") }
    var res by remember { mutableStateOf<List<JSONObject>?>(null) }
    var searching by remember { mutableStateOf(false) }
    var mine by remember { mutableStateOf<List<JSONObject>?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val fr = remember { FocusRequester() }
    val fm = androidx.compose.ui.platform.LocalFocusManager.current
    val kb = androidx.compose.ui.platform.LocalSoftwareKeyboardController.current
    LaunchedEffect(reload) { try { mine = App.api.get("/api/requests").optJSONArray("items").objs() } catch (_: Exception) {} }
    LaunchedEffect(q, kind) {
        if (q.isBlank()) { res = null; return@LaunchedEffect }
        delay(450)
        searching = true
        res = try {
            App.api.get("/api/requests/search?kind=$kind&q=" + java.net.URLEncoder.encode(q, "UTF-8")).optJSONArray("items").objs()
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (e: Exception) { msg = e.message; emptyList() }
        searching = false
    }
    // vào từ Tìm kiếm (đã có tên phim): focus kết quả đầu tiên thay vì mở bàn phím
    LaunchedEffect(Unit) { if (initial.isEmpty()) { delay(50); try { fr.requestFocus() } catch (_: Exception) {} } }
    LaunchedEffect(res) {
        if (initial.isNotEmpty() && !autoFocused && res != null) {
            delay(100); try { firstFr.requestFocus(); autoFocused = true } catch (_: Exception) {}
        }
    }
    fun ask(body: JSONObject) = scope.launch {
        try { App.api.post("/api/requests", body); msg = "Đã gửi yêu cầu \"${body.optString("title")}\""; reload++ }
        catch (e: Exception) { msg = e.message }
    }
    CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
        LazyColumn(contentPadding = PaddingValues(start = 48.dp, end = 48.dp, top = 24.dp, bottom = 48.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            item {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Yêu cầu phim", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.padding(end = 24.dp))
                    Chip("Phim lẻ", kind == "movie") { kind = "movie" }
                    Chip("Phim bộ", kind == "tv") { kind = "tv" }
                    var tfFocus by remember { mutableStateOf(false) }
                    Box(Modifier.padding(start = 12.dp).width(460.dp)
                        .background(if (tfFocus) Color(0xFF444444) else Color(0xFF2A2A2A), RoundedCornerShape(8.dp))) {
                        BasicTextField(value = q, onValueChange = { q = it }, singleLine = true,
                            textStyle = TextStyle(color = Color.White, fontSize = 18.sp), cursorBrush = SolidColor(Color.White),
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search, showKeyboardOnFocus = true),
                            keyboardActions = KeyboardActions(onSearch = { kb?.hide(); fm.moveFocus(androidx.compose.ui.focus.FocusDirection.Down) }),
                            modifier = Modifier.fillMaxWidth().padding(12.dp).focusRequester(fr).onFocusChanged { tfFocus = it.isFocused }
                                .tvFieldNav { if (res != null && q.isNotBlank()) try { firstFr.requestFocus(); true } catch (_: Exception) { false } else false },
                            decorationBox = { inner ->
                                if (q.isEmpty()) Text("Tên phim muốn xem…", color = Color.Gray, fontSize = 18.sp)
                                inner()
                            })
                    }
                    if (searching) Text("  Đang tìm…", color = Color.Gray)
                }
                Text("Tìm phim chưa có trong thư viện và gửi yêu cầu cho quản trị. Xem thêm gợi ý ở mục Khám phá.",
                    color = Color.Gray, fontSize = 13.sp, modifier = Modifier.padding(top = 6.dp))
                msg?.let { Text(it, color = Color(0xFF7EE787), modifier = Modifier.padding(top = 6.dp)) }
            }
            res?.let { list ->
                if (list.isEmpty() && !searching) item { Text("Không tìm thấy \"$q\" trên TMDB.", color = Color.Gray) }
                itemsIndexed(list, key = { _, it -> "s" + it.optInt("tmdb_id") }) { idx, it ->
                    val avail = it.str("available")
                    val pending = mine?.any { r -> r.optInt("tmdb_id") == it.optInt("tmdb_id") && r.optString("status") in setOf("pending", "approved") } == true
                    ReqRow(it.str("poster_url"), it.optString("title"), it.int("year"), it.str("overview"),
                        when { avail != null -> "▶  Đã có – Xem"; pending -> "✓ Đã yêu cầu"; else -> "＋  Yêu cầu" },
                        if (idx == 0) Modifier.focusRequester(firstFr) else Modifier) {
                        when {
                            avail != null -> nav.go(Screen.Detail(avail))
                            pending -> {}
                            else -> ask(requestBody(kind, it.int("tmdb_id"), it.optString("title"), it.int("year"), it.str("poster_url")))
                        }
                    }
                }
            }
            // TMDB không có / không đúng phim: vẫn cho gửi theo tên (gõ sai chính tả, phim Việt, show truyền hình...)
            if (q.isNotBlank() && res != null && !searching) item {
                val empty = res.isNullOrEmpty()
                val askedName = mine?.any { r -> r.optString("title").equals(q.trim(), true) && r.optString("status") in setOf("pending", "approved") } == true
                ReqRow(null, "Gửi yêu cầu theo tên \"${q.trim()}\"", null,
                    if (empty) "Không có trên TMDB – quản trị sẽ tự tìm theo tên này" else "Không thấy đúng phim ở trên? Gửi tên để quản trị tìm",
                    if (askedName) "✓ Đã yêu cầu" else "＋  Gửi", if (empty) Modifier.focusRequester(firstFr) else Modifier) {
                    if (!askedName) ask(requestBody(kind, null, q.trim(), null, null))
                }
            }
            item { Text("Yêu cầu của tôi", fontSize = 20.sp, fontWeight = FontWeight.SemiBold, color = Color.White, modifier = Modifier.padding(top = 18.dp)) }
            val m = mine
            when {
                m == null -> item { Text("Đang tải…", color = Color.Gray) }
                m.isEmpty() -> item { Text("Chưa có yêu cầu nào.", color = Color.Gray) }
                else -> items(m, key = { "r" + it.optInt("id") }) { r ->
                    val tid = r.str("title_id")
                    val st = r.optString("status")
                    ReqRow(r.str("poster_url"), r.optString("title"), r.int("year"), null,
                        if (st == "available" && tid != null) "▶  Xem ngay" else (REQ_STATUS[st] ?: st)) {
                        if (st == "available" && tid != null) nav.go(Screen.Detail(tid))
                        else r.int("tmdb_id")?.let { t -> nav.go(Screen.Detail("x-${r.optString("kind")}-$t")) }
                    }
                }
            }
        }
    }
}

@Composable
private fun ReqRow(poster: String?, title: String, year: Int?, overview: String?, action: String,
                   modifier: Modifier = Modifier, onClick: () -> Unit) {
    Button(onClick = onClick, modifier = modifier.fillMaxWidth(), shape = ButtonDefaults.shape(RoundedCornerShape(10.dp)),
        colors = ButtonDefaults.colors(containerColor = Color(0xFF1C1C1C), contentColor = Color.White,
            focusedContainerColor = Color(0xFF3A3A3A), focusedContentColor = Color.White),
        contentPadding = PaddingValues(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            Img(poster, Modifier.width(48.dp).height(72.dp))
            Column(Modifier.weight(1f).padding(horizontal = 14.dp)) {
                Text(title + (year?.let { " ($it)" } ?: ""), fontSize = 16.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                overview?.let { Text(it, fontSize = 12.sp, color = Color(0xFFAAAAAA), maxLines = 2, overflow = TextOverflow.Ellipsis) }
            }
            Text(action, fontSize = 14.sp, modifier = Modifier.padding(end = 8.dp))
        }
    }
}
