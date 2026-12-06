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
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.ui.input.key.onInterceptKeyBeforeSoftKeyboard
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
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

/** Từ đầu câu nói bị bỏ trước khi tìm ("phim Mai" -> "Mai"; "tìm karaoke Hà Anh Tuấn" -> "karaoke Hà Anh Tuấn"). */
val VOICE_LEAD = listOf("tìm kiếm", "tìm giúp", "tìm cho tôi", "tìm", "cho tôi xem", "cho xem", "mở", "xem", "phát", "bật", "phim")

fun cleanVoice(t: String): String {
    var s = t.trim()
    var changed = true
    while (changed) {
        changed = false
        for (w in VOICE_LEAD) {
            if (s.length > w.length && s.lowercase().startsWith("$w ")) { s = s.substring(w.length).trim(); changed = true; break }
        }
    }
    return s
}

/**
 * 1.9.4: ô tìm 2 trạng thái – lý do: trên XGIMI bộ gõ TỰ bật khi ô NHẬP nhận con trỏ (showKeyboardOnFocus=false không đủ, 1.9.3
 * mInputShown=true ở cả 7 ca) và ◀/▶ chỉ dời con trỏ chữ.
 *  - Thường: ô "giả" (Box focusable, chỉ hiện chữ) – D-pad đi qua bình thường, KHÔNG có bộ gõ;
 *  - Bấm OK: chuyển sang ô nhập thật + bật bàn phím; Tìm/▼/Back/mất con trỏ -> về ô thường.
 */
/** 1.9.5: mỗi IME_POLL_MS xem bàn phím còn hiện không (Gboard TV giữ ▲/◀; Back của nó chỉ tắt bàn phím). */
const val IME_POLL_MS = 250L
const val FIELD_BORDER_DP = 3
const val IME_CHECKS_PLAIN = 4

fun imeVisible(v: android.view.View): Boolean? =
    androidx.core.view.ViewCompat.getRootWindowInsets(v)?.isVisible(androidx.core.view.WindowInsetsCompat.Type.ime())

/** Bàn phím đã hiện rồi ẩn (người dùng tắt nó) -> thôi nhập. Chưa từng thấy hiện -> chưa kết luận. */
fun imeClosedWhileEditing(seen: Boolean, visible: Boolean?): Boolean = seen && visible == false

fun hideIme(v: android.view.View) {
    try {
        (v.context.getSystemService(android.content.Context.INPUT_METHOD_SERVICE) as android.view.inputmethod.InputMethodManager)
            .hideSoftInputFromWindow(v.windowToken, 0)
    } catch (_: Exception) {}
}

@OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)
@Composable
fun TvSearchField(value: String, onValue: (String) -> Unit, placeholder: String, fr: androidx.compose.ui.focus.FocusRequester,
                  width: androidx.compose.ui.unit.Dp, fontSize: androidx.compose.ui.unit.TextUnit, modifier: Modifier = Modifier,
                  onFocus: (Boolean) -> Unit = {}, onSubmit: () -> Boolean, onDown: () -> Boolean) {
    var editing by remember { mutableStateOf(false) }
    var back by remember { mutableStateOf(false) }          // rời ô nhập mà chưa có chỗ khác nhận con trỏ -> về ô thường
    var focused by remember { mutableStateOf(false) }
    var editHad by remember { mutableStateOf(false) }
    val kb = androidx.compose.ui.platform.LocalSoftwareKeyboardController.current
    val editFr = remember { androidx.compose.ui.focus.FocusRequester() }
    val view = androidx.compose.ui.platform.LocalView.current
    fun leave(returnFocus: Boolean) { kb?.hide(); hideIme(view); back = returnFocus; editHad = false; editing = false }
    androidx.activity.compose.BackHandler(enabled = editing) { leave(true) }
    LaunchedEffect(editing) {
        if (editing) {
            delay(30); try { editFr.requestFocus() } catch (_: Exception) {}; delay(60); kb?.show()
            // 1.9.5: bàn phím bị tắt (Back của Gboard, nút ẩn) -> về ô thường luôn, một Back là thoát hẳn
            var seen = false
            while (editing) {
                delay(IME_POLL_MS)
                val vis = imeVisible(view)
                if (vis == true) seen = true
                if (imeClosedWhileEditing(seen, vis)) { leave(true); break }
            }
        } else {
            if (back) { back = false; delay(30); try { fr.requestFocus() } catch (_: Exception) {} }
            // 1.9.5: ô đã về thường mà bàn phím vẫn hiện -> ẩn
            repeat(IME_CHECKS_PLAIN) { delay(IME_POLL_MS); if (imeVisible(view) == true) hideIme(view) }
        }
    }
    val pad = Modifier.padding(16.dp)
    val shape = androidx.compose.foundation.shape.RoundedCornerShape(8.dp)
    androidx.compose.foundation.layout.Box(Modifier.width(width).background(
        if (focused) androidx.compose.ui.graphics.Color(0xFF444444) else androidx.compose.ui.graphics.Color(0xFF2A2A2A), shape)
        // 1.9.5: viền con trỏ rõ như thẻ (trước chỉ đổi nền – trên TV gần như không thấy)
        .border(FIELD_BORDER_DP.dp, if (focused) androidx.compose.ui.graphics.Color.White else androidx.compose.ui.graphics.Color.Transparent, shape)) {
        if (!editing) {
            androidx.compose.foundation.layout.Box(modifier.fillMaxWidth().focusRequester(fr)
                .onFocusChanged { focused = it.isFocused; onFocus(it.isFocused) }
                .onPreviewKeyEvent { e ->
                    val ok = e.key == Key.DirectionCenter || e.key == Key.Enter || e.key == Key.NumPadEnter
                    when {
                        ok && e.type == KeyEventType.KeyDown -> true
                        ok && e.type == KeyEventType.KeyUp -> { editing = true; true }
                        e.type == KeyEventType.KeyDown && e.key == Key.DirectionDown -> onDown()
                        else -> false
                    }
                }
                .focusable().then(pad)) {
                Text(value.ifEmpty { placeholder }, fontSize = fontSize, maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    color = if (value.isEmpty()) androidx.compose.ui.graphics.Color.Gray else androidx.compose.ui.graphics.Color.White)
            }
        } else {
            androidx.compose.foundation.text.BasicTextField(value = value, onValueChange = onValue, singleLine = true,
                textStyle = androidx.compose.ui.text.TextStyle(color = androidx.compose.ui.graphics.Color.White, fontSize = fontSize),
                cursorBrush = androidx.compose.ui.graphics.SolidColor(androidx.compose.ui.graphics.Color.White),
                keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(imeAction = androidx.compose.ui.text.input.ImeAction.Search),
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onSearch = { leave(false); if (!onSubmit()) back = true }),
                modifier = Modifier.fillMaxWidth().focusRequester(editFr)
                    // 1.9.5: Back tới app TRƯỚC bộ gõ -> tắt bàn phím VÀ thôi nhập trong một lần bấm
                    .onInterceptKeyBeforeSoftKeyboard { e ->
                        if (e.key == Key.Back) { if (e.type == KeyEventType.KeyUp) leave(true); true } else false
                    }
                    .onFocusChanged {
                        focused = it.isFocused; onFocus(it.isFocused)
                        if (it.isFocused) editHad = true else if (editHad) leave(false)   // con trỏ đi nơi khác -> thôi nhập
                    }
                    .onPreviewKeyEvent { e ->
                        if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
                        when (e.key) {
                            Key.DirectionDown -> { leave(false); if (!onDown()) back = true; true }
                            Key.DirectionUp -> { leave(true); true }
                            else -> false
                        }
                    }.then(pad),
                decorationBox = { inner ->
                    if (value.isEmpty()) Text(placeholder, color = androidx.compose.ui.graphics.Color.Gray, fontSize = fontSize)
                    inner()
                })
        }
    }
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
