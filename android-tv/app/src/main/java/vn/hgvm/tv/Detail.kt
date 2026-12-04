package vn.hgvm.tv

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.gestures.BringIntoViewSpec
import androidx.compose.foundation.gestures.LocalBringIntoViewSpec
import androidx.compose.runtime.CompositionLocalProvider
import kotlin.math.abs
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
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
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Border
import androidx.tv.material3.Button
import androidx.tv.material3.ButtonDefaults
import androidx.tv.material3.Card
import androidx.tv.material3.CardDefaults
import androidx.tv.material3.Text
import kotlinx.coroutines.launch
import org.json.JSONObject

data class Ep(val id: String, val season: Int, val episode: Int, val name: String, val overview: String?, val still: String?,
              val duration: Double?, val position: Double?, val finished: Boolean, val isNew: Boolean)

data class Season(val number: Int, val name: String, val episodes: List<Ep>)

private fun parseSeasons(j: JSONObject): List<Season> = j.optJSONArray("seasons").objs().map { s ->
    Season(s.optInt("number"), s.optString("name"), s.optJSONArray("episodes").objs().map { e ->
        val p = e.optJSONObject("progress")
        Ep(e.optString("id"), e.optInt("season"), e.optInt("episode"), e.optString("name"), e.str("overview"), e.str("still"),
            e.dbl("duration"), p?.dbl("position"), p?.optBoolean("finished") == true, e.optBoolean("new"))
    })
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun DetailScreen(id: String, nav: Nav, play: (String, String?, Double?, String) -> Unit) {
    var d by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var inList by remember { mutableStateOf(false) }
    val refresh by Refresh.v.collectAsState()
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(refresh, reload) {
        try {
            val j = App.api.get("/api/titles/$id"); d = j; inList = j.optBoolean("in_watchlist"); err = null
        } catch (e: Exception) { if (d == null) err = e.message }
    }
    val j = d
    if (j == null) { if (err != null) ErrorBox(err!!) { err = null; reload++ } else Loading(); return }
    val name = j.optString("name")
    val isTv = j.optString("kind") == "tv"
    val seasons = remember(j) { if (isTv) parseSeasons(j) else emptyList() }
    var seasonIdx by rememberSaveable { mutableIntStateOf(-1) }
    val upNext = j.optJSONObject("up_next")
    if (seasonIdx < 0 && seasons.isNotEmpty()) {
        val upId = upNext?.str("episode_id")
        seasonIdx = seasons.indexOfFirst { s -> s.episodes.any { it.id == upId } }.coerceAtLeast(0)
    }
    val playFr = remember { FocusRequester() }
    val listState = rememberLazyListState()
    // về nút Xem thì cuộn hẳn lên đầu để thấy tên phim
    val toTop = Modifier.onFocusChanged { if (it.isFocused) scope.launch { listState.animateScrollToItem(0) } }
    LaunchedEffect(id) { if (FocusMemory.last["detail:$id"] == null) try { playFr.requestFocus() } catch (_: Exception) {} }

    Box(Modifier.fillMaxSize()) {
        Img(j.str("backdrop_hd") ?: j.str("backdrop"), Modifier.fillMaxSize())
        Box(Modifier.fillMaxSize().background(Brush.horizontalGradient(0f to Bg, 0.55f to Color(0xDD141414), 1f to Color(0x55141414))))
        Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0.5f to Color.Transparent, 1f to Bg)))
        CompositionLocalProvider(LocalBringIntoViewSpec provides MinimalScroll) {
        LazyColumn(state = listState, contentPadding = PaddingValues(top = 40.dp, bottom = 48.dp)) {
            item {
                Column(Modifier.padding(start = 48.dp, end = 48.dp).width(640.dp)) {
                    val logo = j.str("logo")
                    if (logo != null) Img(logo, Modifier.height(90.dp).width(360.dp), androidx.compose.ui.layout.ContentScale.Fit, Alignment.CenterStart)
                    else Text(name, fontSize = if (name.length > 60) 26.sp else 34.sp, fontWeight = FontWeight.Bold, color = Color.White,
                        lineHeight = if (name.length > 60) 32.sp else 40.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    if (logo != null) Text(name, fontSize = 18.sp, color = Color.White, modifier = Modifier.padding(top = 4.dp))
                    Spacer(Modifier.height(8.dp))
                    MetaLine(listOf(j.int("year")?.toString(), j.dbl("rating")?.let { "★ %.1f".format(it) },
                        j.int("runtime")?.takeIf { it > 0 }?.let { "${it / 60}g ${it % 60}p".removePrefix("0g ") },
                        j.str("quality"), j.str("content_rating"),
                        if (isTv) "${seasons.sumOf { it.episodes.size }} tập" else null))
                    Text(j.optJSONArray("genres").strs().joinToString(" · "), color = Color(0xFFAAAAAA), fontSize = 14.sp,
                        modifier = Modifier.padding(top = 4.dp))
                    j.str("overview")?.let {
                        Text(it, color = Color(0xFFDDDDDD), fontSize = 15.sp, maxLines = 5, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.padding(top = 12.dp), lineHeight = 21.sp)
                    }
                    val cast = j.optJSONArray("cast").objs().take(5).map { it.optString("name") }.filter { it.isNotBlank() }
                    if (cast.isNotEmpty()) Text("Diễn viên: " + cast.joinToString(", "), color = Color(0xFF999999), fontSize = 13.sp,
                        modifier = Modifier.padding(top = 8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis)
                    val dirs = j.optJSONArray("directors").objs().map { it.optString("name") }.ifEmpty { j.optJSONArray("directors").strs() }
                    if (dirs.isNotEmpty()) Text("Đạo diễn: " + dirs.take(2).joinToString(", "), color = Color(0xFF999999), fontSize = 13.sp)
                    Spacer(Modifier.height(18.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        if (isTv) {
                            if (upNext != null) {
                                val pos = upNext.optDouble("position", 0.0)
                                Button(onClick = { play(id, upNext.str("episode_id"), pos, name) },
                                    modifier = Modifier.focusRequester(playFr).rememberFocus("detail:$id", "play").then(toTop)) {
                                    Text(if (pos > 0) "▶  Xem tiếp ${upNext.optString("label")}" else "▶  Xem ${upNext.optString("label")}")
                                }
                            }
                        } else {
                            val p = j.optJSONObject("progress")
                            val pos = if (p != null && !p.optBoolean("finished")) p.optDouble("position", 0.0) else 0.0
                            Button(onClick = { play(id, null, pos, name) },
                                modifier = Modifier.focusRequester(playFr).rememberFocus("detail:$id", "play").then(toTop)) {
                                val media = j.optJSONObject("category")?.optString("slug") in setOf("am-nhac", "karaoke", "youtube-video")
                                Text(if (pos > 0) "▶  Xem tiếp từ ${fmtTime(pos)}" else if (media) "▶  Phát" else "▶  Xem phim")
                            }
                            if (pos > 0) Button(onClick = { play(id, null, 0.0, name) }, modifier = Modifier.rememberFocus("detail:$id", "restart")) {
                                Text("Xem từ đầu")
                            }
                        }
                        Button(onClick = {
                            scope.launch {
                                try {
                                    inList = if (inList) { App.api.delete("/api/watchlist/$id"); false }
                                    else { App.api.post("/api/watchlist/$id"); true }
                                } catch (_: Exception) {}
                            }
                        }, modifier = Modifier.rememberFocus("detail:$id", "list"),
                            colors = ButtonDefaults.colors(containerColor = Color(0x44FFFFFF))) {
                            Text(if (inList) "✓  Trong danh sách" else "+  Danh sách của tôi")
                        }
                    }
                }
            }
            if (isTv && seasons.isNotEmpty()) {
                if (seasons.size > 1) item {
                    LazyRow(contentPadding = PaddingValues(horizontal = 48.dp), horizontalArrangement = Arrangement.spacedBy(8.dp),
                        modifier = Modifier.padding(top = 24.dp)) {
                        items(seasons.size) { i -> Chip(seasons[i].name, i == seasonIdx) { seasonIdx = i } }
                    }
                }
                item {
                    val s = seasons[seasonIdx.coerceIn(0, seasons.size - 1)]
                    Text(s.name + " · ${s.episodes.size} tập", fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = Color.White,
                        modifier = Modifier.padding(start = 48.dp, top = 20.dp, bottom = 8.dp))
                    LazyRow(contentPadding = PaddingValues(horizontal = 48.dp), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                        items(s.episodes, key = { it.id }) { e ->
                            EpisodeCard(e, "detail:$id") {
                                val pos = if (e.finished) 0.0 else e.position ?: 0.0
                                play(id, e.id, pos, name)
                            }
                        }
                    }
                }
            }
            val sim = cards(j.optJSONArray("similar"))
            if (sim.isNotEmpty()) item {
                Spacer(Modifier.height(24.dp))
                CardRow("Có thể bạn thích", sim, false, "detail:$id", onFocus = {}) { nav.go(Screen.Detail(it.id)) }
            }
        }
        }
    }
}

/** Cuộn vừa đủ để thấy mục được chọn (thay cho kiểu "pivot" mặc định của TV làm mất phần đầu trang). */
@OptIn(ExperimentalFoundationApi::class)
val MinimalScroll = object : BringIntoViewSpec {
    override fun calculateScrollDistance(offset: Float, size: Float, containerSize: Float): Float {
        // chừa lề ~12% để thấy cả chữ dưới thẻ (tên tập, thời lượng) và một phần thẻ kế tiếp
        val m = (containerSize * 0.12f).coerceAtMost(((containerSize - size) / 2f).coerceAtLeast(0f))
        val trailing = offset + size
        return when {
            offset >= m && trailing <= containerSize - m -> 0f
            offset < m && trailing > containerSize - m -> 0f
            offset < m -> offset - m
            else -> trailing - containerSize + m
        }
    }
}

@Composable
fun EpisodeCard(e: Ep, screen: String, onClick: () -> Unit) {
    Column(Modifier.width(250.dp)) {
        Card(onClick = onClick, modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f).rememberFocus(screen, e.id),
            shape = CardDefaults.shape(RoundedCornerShape(8.dp)), scale = CardDefaults.scale(focusedScale = 1.06f),
            border = CardDefaults.border(focusedBorder = Border(BorderStroke(3.dp, Color.White), shape = RoundedCornerShape(8.dp)))) {
            Box(Modifier.fillMaxSize()) {
                Img(e.still, Modifier.fillMaxSize())
                if (e.still == null) Text("Tập ${e.episode}", Modifier.align(Alignment.Center), fontSize = 22.sp, color = Color.Gray)
                if (e.isNew) Text("Mới", Modifier.align(Alignment.TopStart).background(Red, RoundedCornerShape(bottomEnd = 6.dp))
                    .padding(horizontal = 6.dp, vertical = 2.dp), fontSize = 11.sp, color = Color.White)
                if (e.finished) Text("✓ Đã xem", Modifier.align(Alignment.TopEnd).padding(4.dp)
                    .background(Color(0xAA000000), RoundedCornerShape(4.dp)).padding(horizontal = 4.dp), fontSize = 11.sp, color = Color.White)
                val dur = e.duration
                val pos = e.position
                if (!e.finished && pos != null && dur != null && dur > 0) {
                    Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(4.dp).background(Color(0x66FFFFFF)))
                    Box(Modifier.align(Alignment.BottomStart).fillMaxWidth((pos / dur).toFloat().coerceIn(0.02f, 1f)).height(4.dp).background(Red))
                }
            }
        }
        Text("${e.episode}. ${e.name}", fontSize = 13.sp, color = Color.White, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 6.dp))
        e.duration?.let { Text("${(it / 60).toInt()} phút", fontSize = 12.sp, color = Color.Gray) }
    }
}
