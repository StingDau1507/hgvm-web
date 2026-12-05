package vn.hgvm.phone

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.flow.MutableStateFlow

/**
 * Mục lớn của app (GĐ G – app hợp nhất, 0.9.21). Mở app: vào thẳng mục dùng lần trước; chưa chọn lần nào -> màn "Bạn muốn xem gì?".
 * THÊM MỤC MỚI = thêm một dòng ở đây + màn hình gốc (root) + nút dưới (tabs) trong MainShell.
 */
enum class Section(val key: String, val label: String) {
    Phim("phim", "Phim"),
    YouTube("youtube", "YouTube");

    companion object {
        fun of(key: String?): Section? = entries.firstOrNull { it.key == key }
    }
}

/** Mục đang dùng + nhớ lựa chọn (SharedPreferences "ui", khoá "section"; đăng xuất không xoá). */
object SectionState {
    private const val PREFS = "ui"
    private const val KEY = "section"
    private fun prefs() = App.I.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /** null = chưa chọn lần nào -> hiện màn chọn mục. */
    val current = MutableStateFlow<Section?>(null)
    private var loaded = false

    fun load(): Section? {
        if (!loaded) { current.value = Section.of(prefs().getString(KEY, null)); loaded = true }
        return current.value
    }

    fun switchTo(s: Section) {
        prefs().edit().putString(KEY, s.key).apply()
        loaded = true
        current.value = s
    }
}

/** Màn "Bạn muốn xem gì?" – chỉ hiện khi chưa có mục đã nhớ. */
@Composable
fun SectionChooser() {
    Column(Modifier.fillMaxSize().background(Bg).statusBarsPadding().padding(24.dp), verticalArrangement = Arrangement.Center) {
        Text("HGVM", color = Red, fontSize = 32.sp, fontWeight = FontWeight.Black)
        Text("Bạn muốn xem gì?", color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 8.dp, bottom = 24.dp))
        Section.entries.forEach { s ->
            Box(Modifier.fillMaxWidth().padding(vertical = 8.dp).height(96.dp).clip(RoundedCornerShape(14.dp)).background(Bg2)
                .clickable { SectionState.switchTo(s) }.padding(horizontal = 20.dp), contentAlignment = Alignment.CenterStart) {
                SectionLabel(s, 26)
            }
        }
        Text("Đổi mục bất cứ lúc nào bằng nút trên đầu màn hình.", color = Muted, fontSize = 13.sp, modifier = Modifier.padding(top = 16.dp))
    }
}

@Composable
fun SectionLabel(s: Section, size: Int = 14) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        if (s == Section.YouTube) YtLogo((size - 1).dp)
        Text(s.label, color = Color.White, fontSize = size.sp, maxLines = 1, softWrap = false,
            fontWeight = if (size > 16) FontWeight.Bold else FontWeight.Normal,
            modifier = Modifier.padding(start = if (s == Section.YouTube) 4.dp else 0.dp))
    }
}

/** Nút đổi mục trên đầu màn hình: liệt kê các mục KHÁC mục đang ở. */
@Composable
fun SectionSwitch(current: Section) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Section.entries.filter { it != current }.forEach { s ->
            Box(Modifier.clickable { SectionState.switchTo(s) }.padding(horizontal = 6.dp, vertical = 8.dp)) { SectionLabel(s) }
        }
    }
}
