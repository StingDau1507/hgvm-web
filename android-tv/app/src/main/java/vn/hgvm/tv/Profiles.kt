package vn.hgvm.tv

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.tv.material3.Button
import androidx.tv.material3.ClickableSurfaceDefaults
import androidx.tv.material3.Surface
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Hồ sơ đang dùng (Ba, Mẹ, Bé…). Thêm/sửa hồ sơ làm trên web; TV chỉ chọn hồ sơ. */
object Profiles {
    /** null = chưa biết; true = tài khoản nhiều hồ sơ mà TV này chưa chọn -> hiện "Ai đang xem?" */
    val needPick = MutableStateFlow<Boolean?>(null)
    val count = MutableStateFlow(1)
    val current = MutableStateFlow<String?>(null)

    suspend fun refresh() {
        try {
            val u = App.api.get("/api/auth/me").optJSONObject("user") ?: return
            count.value = u.optInt("profiles_count", 1)
            current.value = u.optString("display_name")
            App.api.userName = u.optString("display_name")
            needPick.value = u.optBoolean("need_profile")
        } catch (_: Exception) {
            if (needPick.value == null) needPick.value = false
        }
    }

    /** Sau khi đổi hồ sơ: mọi dữ liệu theo hồ sơ (xem tiếp, danh sách…) phải tải lại. */
    fun reset() {
        HomeCache.rows = null
        FocusMemory.last.clear()
        Refresh.bump()
    }
}

val AvatarColors = mapOf(
    "red" to 0xFFE11D48, "orange" to 0xFFF97316, "yellow" to 0xFFEAB308, "green" to 0xFF16A34A, "teal" to 0xFF0D9488,
    "blue" to 0xFF2563EB, "purple" to 0xFF7C3AED, "pink" to 0xFFDB2777, "gray" to 0xFF6B7280,
)

/** "Ai đang xem?" – toàn màn hình. cancel != null: mở từ Cài đặt/trang chủ (Back để quay lại). */
@Composable
fun ProfilePickScreen(nav: Nav, cancel: (() -> Unit)? = null) {
    val scope = rememberCoroutineScope()
    var items by remember { mutableStateOf<List<JSONObject>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var pinFor by remember { mutableStateOf<JSONObject?>(null) }
    val firstFr = remember { FocusRequester() }
    LaunchedEffect(Unit) {
        try {
            val a = App.api.get("/api/profiles").optJSONArray("profiles")
            items = (0 until (a?.length() ?: 0)).map { a!!.getJSONObject(it) }
        } catch (e: Exception) { err = e.message }
    }
    suspend fun switchTo(p: JSONObject, pin: String?): String? = try {
        App.api.post("/api/profiles/switch", JSONObject().put("id", p.getInt("id")).apply { if (pin != null) put("pin", pin) })
        Profiles.reset()
        Profiles.refresh()
        Profiles.needPick.value = false
        nav.home()
        null
    } catch (e: HttpError) { e.message } catch (e: Exception) { "Không đổi được hồ sơ: ${e.message}" }

    Box(Modifier.fillMaxSize().background(Bg), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(28.dp)) {
            Text("Ai đang xem?", fontSize = 40.sp, fontWeight = FontWeight.Bold, color = Color.White)
            err?.let { ErrorBox(it) { err = null } }
            val list = items
            if (list == null && err == null) Text("Đang tải…", color = Color.LightGray)
            if (list != null) {
                Row(horizontalArrangement = Arrangement.spacedBy(28.dp)) {
                    list.forEachIndexed { i, p ->
                        ProfileTile(p, if (i == list.indexOfFirst { it.optBoolean("current") }.coerceAtLeast(0)) Modifier.focusRequester(firstFr) else Modifier) {
                            if (p.optBoolean("has_pin") && !p.optBoolean("current")) pinFor = p
                            else scope.launch { switchTo(p, null)?.let { err = it } }
                        }
                    }
                }
                LaunchedEffect(list) { delay(80); try { firstFr.requestFocus() } catch (_: Exception) {} }
                Text("Thêm hoặc sửa hồ sơ (tên, hồ sơ trẻ em, mã PIN) trên web: Tài khoản → Quản lý hồ sơ.",
                    color = Color.Gray, fontSize = 14.sp)
                if (cancel != null) Button(onClick = cancel) { Text("Quay lại") }
            }
        }
    }
    pinFor?.let { p ->
        PinDialog(p.optString("name"), onDismiss = { pinFor = null }) { pin -> switchTo(p, pin) }
    }
}

@Composable
private fun ProfileTile(p: JSONObject, modifier: Modifier, onClick: () -> Unit) {
    var focused by remember { mutableStateOf(false) }
    val color = Color(AvatarColors[p.optString("avatar")] ?: 0xFFE11D48)
    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Surface(onClick = onClick, modifier = modifier.size(150.dp).onFocusChanged { focused = it.isFocused },
            shape = ClickableSurfaceDefaults.shape(RoundedCornerShape(14.dp)),
            colors = ClickableSurfaceDefaults.colors(containerColor = color, focusedContainerColor = color),
            border = ClickableSurfaceDefaults.border(focusedBorder = androidx.tv.material3.Border(
                androidx.compose.foundation.BorderStroke(4.dp, Color.White), shape = RoundedCornerShape(14.dp))),
            scale = ClickableSurfaceDefaults.scale(focusedScale = 1.08f)) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(p.optString("name").trim().take(1).uppercase(), fontSize = 64.sp, fontWeight = FontWeight.Black, color = Color.White)
                if (p.optBoolean("is_kid")) Text("Trẻ em", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = Color.White,
                    modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 8.dp)
                        .background(Color(0x88000000), RoundedCornerShape(6.dp)).padding(horizontal = 8.dp, vertical = 2.dp))
            }
        }
        Text(p.optString("name") + if (p.optBoolean("has_pin")) " 🔒" else "", fontSize = 20.sp,
            color = if (focused) Color.White else Color.LightGray, fontWeight = if (focused) FontWeight.Bold else FontWeight.Normal)
    }
}

/** Nhập PIN 4 số: phím số trên điều khiển, hoặc ◀ ▶ chọn số + OK. */
@Composable
private fun PinDialog(name: String, onDismiss: () -> Unit, submit: suspend (String) -> String?) {
    val scope = rememberCoroutineScope()
    var pin by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val fr = remember { FocusRequester() }
    fun add(d: Char) {
        if (busy || pin.length >= 4) return
        pin += d
        if (pin.length == 4) {
            busy = true
            val p = pin
            scope.launch {
                val e = submit(p)
                busy = false
                if (e != null) { msg = e; pin = "" }
            }
        }
    }
    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Box(Modifier.fillMaxSize().background(Color(0xCC000000)).onPreviewKeyEvent { e ->
            if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
            val digit = when (e.key) {
                Key.Zero, Key.NumPad0 -> '0'; Key.One, Key.NumPad1 -> '1'; Key.Two, Key.NumPad2 -> '2'; Key.Three, Key.NumPad3 -> '3'
                Key.Four, Key.NumPad4 -> '4'; Key.Five, Key.NumPad5 -> '5'; Key.Six, Key.NumPad6 -> '6'; Key.Seven, Key.NumPad7 -> '7'
                Key.Eight, Key.NumPad8 -> '8'; Key.Nine, Key.NumPad9 -> '9'; else -> null
            }
            if (digit != null) { add(digit); true } else if (e.key == Key.Backspace || e.key == Key.Delete) { pin = pin.dropLast(1); true } else false
        }, contentAlignment = Alignment.Center) {
            Column(Modifier.background(Color(0xFF222222), RoundedCornerShape(14.dp)).padding(32.dp),
                horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(18.dp)) {
                Text("Mã PIN của hồ sơ $name", fontSize = 24.sp, fontWeight = FontWeight.Bold, color = Color.White)
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    repeat(4) { i ->
                        Box(Modifier.size(46.dp).border(2.dp, if (i == pin.length) Color.White else Color.Gray, RoundedCornerShape(8.dp)),
                            contentAlignment = Alignment.Center) { Text(if (i < pin.length) "●" else "", fontSize = 22.sp, color = Color.White) }
                    }
                }
                msg?.let { Text(it, color = Color(0xFFFF8A80)) }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    "1234567890".forEachIndexed { i, d ->
                        Button(onClick = { add(d) }, modifier = if (i == 0) Modifier.focusRequester(fr) else Modifier) { Text("$d", fontSize = 18.sp) }
                    }
                    Button(onClick = { pin = pin.dropLast(1) }) { Text("⌫", fontSize = 18.sp) }
                }
                Text("Bấm phím số trên điều khiển, hoặc chọn số rồi bấm OK. Back để huỷ.", color = Color.Gray, fontSize = 14.sp)
            }
        }
        LaunchedEffect(Unit) { delay(100); try { fr.requestFocus() } catch (_: Exception) {} }
    }
}
