package vn.hgvm.tv

import android.view.KeyEvent
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.SoftwareKeyboardController
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Button
import androidx.tv.material3.ButtonDefaults
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow

/**
 * 1.9.3: tìm bằng giọng nói TRONG app.
 * - Phím giọng nói / tìm kiếm của điều khiển: CHỈ tới được app nếu hệ thống không giữ lại. KEYCODE_SEARCH (84) thường tới app
 *   (mặc định Android chuyển sang onSearchRequested -> tìm chung của TV); KEYCODE_VOICE_ASSIST (231) / ASSIST (219) thường bị
 *   hệ thống (Google Assistant) giữ trước khi tới app. Bắt được phím nào thì mở ô tìm của app + nghe.
 * - Nút 🎤 cạnh ô tìm: luôn dùng được (SpeechRecognizer của máy, vi-VN; không có thì màn nhận giọng nói của hệ thống).
 * - Mọi phím DOWN ghi logcat thẻ HGVMKEY (chỉ mã phím) để đo điều khiển thật.
 */
object VoiceSearch {
    val VOICE_KEYS = setOf(KeyEvent.KEYCODE_SEARCH, KeyEvent.KEYCODE_VOICE_ASSIST, KeyEvent.KEYCODE_ASSIST)
    const val LANG = "vi-VN"

    /** (số thứ tự, câu nghe được) – mỗi màn tìm chỉ nhận câu MỚI. */
    val heard = MutableStateFlow<Pair<Int, String>?>(null)
    val listening = MutableStateFlow(false)
    @Volatile var videoHandled = 0
    @Volatile var phimHandled = 0
    /** Phím giọng nói ở mục Video: màn Trang chủ Video mở ô tìm XONG rồi mới bắt đầu nghe. */
    @Volatile var wantVoice = false
    /** MainActivity gắn: bắt đầu nghe. */
    @Volatile var starter: (() -> Unit)? = null

    fun isVoiceKey(code: Int) = code in VOICE_KEYS
    fun start() { starter?.invoke() }
    fun deliver(text: String) {
        val t = text.trim()
        if (t.isNotEmpty()) heard.value = ((heard.value?.first ?: 0) + 1) to t
    }
}

/** Phím giọng nói: DOWN đầu tiên -> làm; DOWN lặp / UP -> nuốt (không để hệ thống mở tìm chung). */
fun voiceKeyAction(action: Int, keyCode: Int, repeat: Int): String = when {
    !VoiceSearch.isVoiceKey(keyCode) -> "pass"
    action == KeyEvent.ACTION_DOWN && repeat == 0 -> "voice"
    else -> "consume"
}

const val SEARCH_TRIES = 12

/**
 * Mở ô tìm ở đầu danh sách lười: cuộn về đầu (ô là mục 0 – đã cuộn xuống thì ô KHÔNG được dựng, requestFocus lỗi),
 * rồi thử lại tới khi ô thật sự nhận con trỏ.
 */
suspend fun openSearchField(list: LazyListState, focused: () -> Boolean, request: () -> Unit): Boolean {
    repeat(SEARCH_TRIES) { i ->
        if (list.firstVisibleItemIndex != 0 || list.firstVisibleItemScrollOffset != 0) list.scrollToItem(0)
        delay(if (i == 0) 60 else 120)
        try { request() } catch (_: Exception) {}
        delay(60)
        if (focused()) return true
    }
    return false
}

/** Ô tìm: bàn phím ảo KHÔNG tự bật khi nhận con trỏ; bấm OK vào ô mới bật. */
fun Modifier.okShowsKeyboard(kb: SoftwareKeyboardController?): Modifier = onPreviewKeyEvent { e ->
    if (e.type == KeyEventType.KeyUp && (e.key == Key.DirectionCenter || e.key == Key.Enter || e.key == Key.NumPadEnter)) kb?.show()
    false
}

/** Nút 🎤 cạnh ô tìm. */
@Composable
fun MicButton() {
    val on by VoiceSearch.listening.collectAsState()
    Button(onClick = { VoiceSearch.start() }, modifier = Modifier.padding(start = 10.dp),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 10.dp),
        colors = ButtonDefaults.colors(containerColor = if (on) androidx.compose.ui.graphics.Color(0xFFB00020) else androidx.compose.ui.graphics.Color(0xFF2A2A2A),
            contentColor = androidx.compose.ui.graphics.Color.White)) {
        Text(if (on) "🎤 Đang nghe…" else "🎤 Nói", fontSize = 20.sp)
    }
}
