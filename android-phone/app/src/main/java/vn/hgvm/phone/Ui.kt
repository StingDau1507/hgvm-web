package vn.hgvm.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage

val Red = Color(0xFFE50914)
val Bg = Color(0xFF141414)
val Bg2 = Color(0xFF1F1F1F)
val Muted = Color(0xFFA0A0A0)

val AvatarColors = mapOf(
    "red" to 0xFFE11D48, "orange" to 0xFFF97316, "yellow" to 0xFFEAB308, "green" to 0xFF16A34A, "teal" to 0xFF0D9488,
    "blue" to 0xFF2563EB, "purple" to 0xFF7C3AED, "pink" to 0xFFDB2777, "gray" to 0xFF6B7280,
)

@Composable
fun HgvmTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = darkColorScheme(primary = Red, onPrimary = Color.White, background = Bg, surface = Bg2,
        onBackground = Color.White, onSurface = Color.White, secondary = Red, surfaceVariant = Color(0xFF2A2A2A)), content = content)
}

@Composable
fun Loading(modifier: Modifier = Modifier.fillMaxSize()) {
    Box(modifier, contentAlignment = Alignment.Center) { CircularProgressIndicator(color = Red) }
}

@Composable
fun ErrorBox(msg: String, retry: (() -> Unit)? = null) {
    Column(Modifier.fillMaxWidth().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(msg, color = Color(0xFFFF8A80), fontSize = 15.sp)
        if (retry != null) OutlinedButton(onClick = retry) { Text("Thử lại") }
    }
}

@Composable
fun RedButton(text: String, modifier: Modifier = Modifier, enabled: Boolean = true, onClick: () -> Unit) {
    Button(onClick = onClick, enabled = enabled, modifier = modifier, shape = RoundedCornerShape(8.dp),
        colors = ButtonDefaults.buttonColors(containerColor = Red, contentColor = Color.White)) {
        Text(text, fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
    }
}

@Composable
fun GreyButton(text: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Button(onClick = onClick, modifier = modifier, shape = RoundedCornerShape(8.dp),
        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF333333), contentColor = Color.White),
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp)) {
        Text(text, fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
fun Chip(text: String, on: Boolean, onClick: () -> Unit) {
    Text(text, fontSize = 13.sp, color = if (on) Color.Black else Color.White,
        modifier = Modifier.clip(RoundedCornerShape(16.dp)).background(if (on) Color.White else Color(0xFF2E2E2E))
            .clickable(onClick = onClick).padding(horizontal = 12.dp, vertical = 6.dp))
}

@Composable
fun Avatar(name: String, color: String?, size: Int = 32, kid: Boolean = false) {
    Box(Modifier.size(size.dp).clip(RoundedCornerShape((size / 6).dp)).background(Color(AvatarColors[color] ?: 0xFFE11D48)),
        contentAlignment = Alignment.Center) {
        Text(name.trim().take(1).uppercase(), color = Color.White, fontWeight = FontWeight.Black, fontSize = (size * 0.45).sp)
        if (kid && size >= 60) Text("Trẻ em", fontSize = 10.sp, color = Color.White, fontWeight = FontWeight.Bold,
            modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 4.dp).background(Color(0x88000000), RoundedCornerShape(4.dp))
                .padding(horizontal = 4.dp))
    }
}

/** Thẻ poster dọc (2:3) – có nhãn và thanh xem dở. */
@Composable
fun PosterCard(c: Card, modifier: Modifier = Modifier.width(112.dp), onClick: () -> Unit) {
    if (c.yt != null || c.wide) return YtCard(c, if (modifier == Modifier.width(112.dp)) Modifier.width(200.dp) else modifier, onClick)
    Column(modifier.clickable(onClick = onClick)) {
        Box(Modifier.fillMaxWidth().aspectRatio(2f / 3f).clip(RoundedCornerShape(6.dp)).background(Bg2)) {
            AsyncImage(model = App.api.url(c.poster), contentDescription = c.name, contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize())
            if (c.poster == null) Text(c.name, color = Color.White, fontSize = 12.sp, modifier = Modifier.align(Alignment.Center).padding(6.dp))
            c.badge?.let {
                Text(it, fontSize = 10.sp, fontWeight = FontWeight.Bold, color = Color.White,
                    modifier = Modifier.align(Alignment.TopStart).padding(4.dp)
                        .background(if (c.external) Color(0xCC333333) else Red, RoundedCornerShape(3.dp)).padding(horizontal = 4.dp, vertical = 1.dp))
            }
            val p = c.progress
            if (p != null && p in 1..99) Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(3.dp).background(Color(0x66FFFFFF))) {
                Box(Modifier.fillMaxWidth(p / 100f).height(3.dp).background(Red))
            }
        }
        Text(c.name, color = Color(0xFFDDDDDD), fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 4.dp))
        c.resume?.label?.let { Text(it, color = Muted, fontSize = 11.sp, maxLines = 1) }
    }
}

@Composable
fun CardRow(title: String, items: List<Card>, onMore: (() -> Unit)? = null, open: (Card) -> Unit) {
    Column(Modifier.padding(top = 14.dp)) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.weight(1f))
            if (onMore != null) Text("Xem tất cả ›", fontSize = 13.sp, color = Muted, modifier = Modifier.clickable(onClick = onMore).padding(4.dp))
        }
        LazyRow(contentPadding = PaddingValues(horizontal = 14.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(items, key = { it.id }) { c -> PosterCard(c) { open(c) } }
        }
    }
}

/** Lưới poster có phân trang (path có sẵn query hoặc không). */
@Composable
fun PagedGrid(path: String, open: (Card) -> Unit, keep: (Card) -> Boolean = { true }, header: (@Composable () -> Unit)? = null) {
    val items = remember(path) { mutableStateListOf<Card>() }
    var page by remember(path) { mutableIntStateOf(0) }
    var total by remember(path) { mutableIntStateOf(Int.MAX_VALUE) }
    var seen by remember(path) { mutableIntStateOf(0) }   // số thẻ máy chủ đã trả (trước khi lọc keep) – so với "total" của máy chủ
    var loading by remember(path) { mutableStateOf(false) }
    var err by remember(path) { mutableStateOf<String?>(null) }
    val gen by App.I.routeGen.collectAsState()
    val state = rememberLazyGridState()
    suspend fun more() {
        if (loading || items.size >= total) return
        loading = true
        try {
            val sep = if ('?' in path) "&" else "?"
            val before = items.size
            var tries = 0
            // keep lọc bớt (mục Phim bỏ thẻ YouTube): trang toàn thẻ bị lọc thì tải tiếp ngay (tối đa 5 trang/lần), không đứng im
            do {
                val j = App.api.get("$path${sep}page=${page + 1}&size=48")
                val raw = cards(j.optJSONArray("items"))
                page++; seen += raw.size
                items.addAll(raw.filter { n -> keep(n) && items.none { it.id == n.id } })
                val end = raw.isEmpty() || seen >= j.optInt("total", Int.MAX_VALUE)
                if (end) total = items.size                    // hết dữ liệu -> dừng tải thêm
            } while (total == Int.MAX_VALUE && items.size == before && ++tries < 5)
            err = null
        } catch (e: Exception) { err = e.message }
        loading = false
    }
    LaunchedEffect(path, gen) { if (items.isEmpty()) more() }
    val nearEnd by remember { derivedStateOf { (state.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0) >= items.size - 9 } }
    LaunchedEffect(nearEnd, items.size) { if (nearEnd && items.isNotEmpty()) more() }
    val allWide = items.isNotEmpty() && items.all { it.yt != null || it.wide }   // video / phim bộ YouTube: lưới thẻ ngang
    LazyVerticalGrid(GridCells.Adaptive(if (allWide) 168.dp else 104.dp), state = state, contentPadding = PaddingValues(12.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
        modifier = Modifier.fillMaxSize()) {
        if (header != null) item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) { header() }
        items(items, key = { it.id }) { c -> PosterCard(c, Modifier.fillMaxWidth()) { open(c) } }
        if (loading) item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) { Loading(Modifier.fillMaxWidth().height(80.dp)) }
        err?.let { e -> item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) { ErrorBox(e) { err = null; total = Int.MAX_VALUE } } }
        if (!loading && err == null && items.isEmpty() && total != Int.MAX_VALUE)
            item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) {
                Text("Chưa có phim nào", color = Muted, modifier = Modifier.padding(24.dp))
            }
    }
}

@Composable
fun Dot(modifier: Modifier = Modifier) = Box(modifier.size(8.dp).clip(CircleShape).background(Red))

@Composable
fun VSpace(h: Int) = Spacer(Modifier.height(h.dp))


/** Biểu tượng YouTube (nút phát trắng trên nền đỏ bo góc) – vẽ tay, không cần ảnh. */
@Composable
fun YtLogo(height: androidx.compose.ui.unit.Dp = 14.dp) {
    androidx.compose.foundation.Canvas(Modifier.size(width = height * 1.42f, height = height)) {
        drawRoundRect(Color(0xFFFF0033), cornerRadius = androidx.compose.ui.geometry.CornerRadius(size.height * 0.28f))
        val p = androidx.compose.ui.graphics.Path().apply {
            moveTo(size.width * 0.40f, size.height * 0.28f); lineTo(size.width * 0.40f, size.height * 0.72f)
            lineTo(size.width * 0.66f, size.height * 0.50f); close()
        }
        drawPath(p, Color.White)
    }
}
