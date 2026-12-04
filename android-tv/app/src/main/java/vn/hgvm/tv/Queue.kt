package vn.hgvm.tv

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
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
import androidx.tv.material3.Card
import androidx.tv.material3.CardDefaults
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import org.json.JSONObject

/** Một mục trong hàng "Tiếp theo": bản đã lưu (lib = mã phim) hoặc phát thẳng YouTube (yt). */
data class QItem(val lib: String?, val yt: String?, val title: String, val channel: String?, val thumb: String?)

/**
 * Hàng chờ phát của phần YouTube (kênh / danh sách phát / đã tải về / kết quả tìm). Màn hình đặt trước khi mở trình phát;
 * trình phát chỉ dùng khi mục đầu khớp đúng video được mở (mở từ chỗ khác -> bỏ qua hàng chờ cũ).
 */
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

    /** Trình phát mở video này: hàng chờ còn đúng không (mục hiện tại trùng mã phim hoặc mã YouTube). */
    fun matches(titleId: String?, ytId: String?): Boolean {
        val c = items.getOrNull(index) ?: return false
        return (titleId != null && titleId.isNotEmpty() && c.lib == titleId) || (ytId != null && c.yt == ytId)
    }
}

/** Hàng "Tiếp theo" phía dưới trình phát (▼ để mở, Back để đóng). */
@Composable
fun UpNextPanel(items: List<QItem>, current: Int, label: String, onPick: (Int) -> Unit) {
    val fr = remember { FocusRequester() }
    val start = (current + 1).coerceAtMost(items.size - 1).coerceAtLeast(0)
    val st = rememberLazyListState(initialFirstVisibleItemIndex = maxOf(0, current))
    LaunchedEffect(Unit) { delay(60); try { fr.requestFocus() } catch (_: Exception) {} }
    Box(Modifier.fillMaxSize()) {
        Column(Modifier.align(Alignment.BottomStart).fillMaxWidth()
            .background(Brush.verticalGradient(listOf(Color.Transparent, Color(0xE6000000), Color(0xF2000000))))
            .padding(top = 40.dp, bottom = 22.dp)) {
            Text("Tiếp theo · $label", fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = Color.White,
                modifier = Modifier.padding(start = 48.dp, bottom = 10.dp))
            LazyRow(state = st, contentPadding = PaddingValues(horizontal = 48.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                itemsIndexed(items) { i, q ->
                    Column(Modifier.width(220.dp)) {
                        Card(onClick = { onPick(i) }, modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f)
                            .then(if (i == start) Modifier.focusRequester(fr) else Modifier),
                            shape = CardDefaults.shape(RoundedCornerShape(8.dp)),
                            border = CardDefaults.border(
                                border = if (i == current) Border(BorderStroke(2.dp, Color(0xFFFF2D6F)), shape = RoundedCornerShape(8.dp)) else Border.None,
                                focusedBorder = Border(BorderStroke(3.dp, Color.White), shape = RoundedCornerShape(8.dp))),
                            scale = CardDefaults.scale(focusedScale = 1.06f)) {
                            Box(Modifier.fillMaxSize()) {
                                Img(q.thumb, Modifier.fillMaxSize())
                                val tag = when { i == current -> "▶ Đang phát"; q.lib != null -> "Đã lưu"; else -> null }
                                tag?.let {
                                    Text(it, Modifier.align(Alignment.TopStart)
                                        .background(if (i == current) Color(0xEEFF2D6F) else Color(0xCC000000), RoundedCornerShape(bottomEnd = 6.dp))
                                        .padding(horizontal = 6.dp, vertical = 2.dp), fontSize = 11.sp, color = Color.White, fontWeight = FontWeight.Bold)
                                }
                            }
                        }
                        Text(q.title, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = Color.White, lineHeight = 17.sp,
                            modifier = Modifier.padding(top = 6.dp))
                    }
                }
            }
        }
    }
}
