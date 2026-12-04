package vn.hgvm.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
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
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage

private val Pink = Color(0xFFFF2D6F)

/** Bảng "Video khác" trong trình phát (giống app TV / YouTube): hàng ảnh 16:9 kéo ngang, chạm để phát. Chạm vùng trống để đóng. */
@Composable
fun UpNextPanel(items: List<QItem>, current: Int, label: String, onPick: (Int) -> Unit, onClose: () -> Unit) {
    val st = rememberLazyListState(initialFirstVisibleItemIndex = maxOf(0, current))
    Box(Modifier.fillMaxSize().clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) { onClose() }) {
        Column(Modifier.align(Alignment.BottomStart).fillMaxWidth()
            .background(Brush.verticalGradient(listOf(Color.Transparent, Color(0xE6000000), Color(0xF5000000))))
            .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) {}
            .padding(top = 36.dp, bottom = 18.dp)) {
            Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 8.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("Video khác", fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = Color.White)
                Text("  ·  $label  ·  ${items.size} video", fontSize = 13.sp, color = Color(0xFFBBBBBB), maxLines = 1,
                    overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                Text("✕", fontSize = 22.sp, color = Color.White, modifier = Modifier.clip(RoundedCornerShape(50))
                    .clickable { onClose() }.padding(horizontal = 14.dp, vertical = 6.dp))
            }
            LazyRow(state = st, contentPadding = PaddingValues(horizontal = 20.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                itemsIndexed(items) { i, q ->
                    Column(Modifier.width(230.dp).clip(RoundedCornerShape(8.dp)).clickable { onPick(i) }) {
                        Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(8.dp)).background(Color(0xFF222222))
                            .then(if (i == current) Modifier.border(2.dp, Pink, RoundedCornerShape(8.dp)) else Modifier)) {
                            AsyncImage(model = App.api.url(q.thumb), contentDescription = q.title, contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize())
                            val tag = when { i == current -> "▶ Đang phát"; q.lib != null -> "Đã lưu"; else -> null }
                            tag?.let {
                                Text(it, Modifier.align(Alignment.TopStart)
                                    .background(if (i == current) Color(0xEEFF2D6F) else Color(0xCC000000), RoundedCornerShape(bottomEnd = 6.dp))
                                    .padding(horizontal = 6.dp, vertical = 2.dp), fontSize = 11.sp, color = Color.White, fontWeight = FontWeight.Bold)
                            }
                        }
                        Text(q.title, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, color = Color.White, lineHeight = 17.sp,
                            modifier = Modifier.padding(top = 6.dp, start = 2.dp, end = 2.dp))
                        q.channel?.takeIf { it.isNotEmpty() }?.let {
                            Text(it, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = Color(0xFFAAAAAA),
                                modifier = Modifier.padding(horizontal = 2.dp))
                        }
                    }
                }
            }
        }
    }
}
