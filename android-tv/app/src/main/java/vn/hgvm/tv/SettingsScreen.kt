package vn.hgvm.tv

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Button
import androidx.tv.material3.Text
import kotlinx.coroutines.launch

@Composable
fun SettingsScreen(nav: Nav) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var server by remember { mutableStateOf(App.api.base) }
    var msg by remember { mutableStateOf<String?>(null) }
    val out = remember { AudioOut.current(ctx) }
    val prefs = remember { ctx.getSharedPreferences("av", Context.MODE_PRIVATE) }
    var offset by remember { mutableLongStateOf(prefs.getLong("offset_$out", 0L)) }
    val firstFr = remember { FocusRequester() }
    LaunchedEffect(Unit) { try { firstFr.requestFocus() } catch (_: Exception) {} }
    var me by remember { mutableStateOf(App.api.userName ?: "") }
    LaunchedEffect(Unit) {
        try { val u = App.api.get("/api/auth/me").optJSONObject("user"); if (u != null) me = u.optString("display_name") } catch (_: Exception) {}
    }
    Column(Modifier.verticalScroll(rememberScrollState()).padding(start = 48.dp, top = 28.dp, end = 48.dp, bottom = 48.dp).width(760.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
        Text("Cài đặt", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Color.White)
        msg?.let { Text(it, color = Color(0xFF7EE787)) }
        Section("Ứng dụng & cập nhật") {
            Text("Phiên bản đang dùng: ${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE})", color = Color.White)
            Button(onClick = {
                scope.launch {
                    msg = "Đang kiểm tra…"
                    msg = if (Updater.check(force = true) == null) "Đang dùng bản mới nhất (${BuildConfig.VERSION_NAME})" else null
                }
            }, modifier = Modifier.focusRequester(firstFr)) { Text("Kiểm tra cập nhật") }
        }
        Section("Tài khoản") {
            Text("Đang đăng nhập: $me", color = Color.White)
            Button(onClick = { nav.go(Screen.Profiles) }) { Text("Đổi hồ sơ (Ai đang xem?)") }
            Button(onClick = {
                scope.launch {
                    try { App.api.post("/tv/logout") } catch (_: Exception) {}
                    App.api.token = null; nav.home()
                }
            }) { Text("Đăng xuất TV này") }
        }
        Section("Bù trễ tiếng (loa hiện tại: ${AudioOut.label(out)})") {
            Text("Chỉ chỉnh khi tiếng nghe lệch so với hình. Tăng nếu tiếng nghe CHẬM hơn hình (hay gặp với loa Bluetooth).",
                color = Color.Gray, fontSize = 13.sp)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                Button(onClick = { offset = (offset - 20).coerceAtLeast(-500); prefs.edit().putLong("offset_$out", offset).apply() }) { Text("−20 ms") }
                Text("${if (offset > 0) "+" else ""}$offset ms", color = Color.White, fontSize = 20.sp)
                Button(onClick = { offset = (offset + 20).coerceAtMost(1000); prefs.edit().putLong("offset_$out", offset).apply() }) { Text("+20 ms") }
                Button(onClick = { offset = 0; prefs.edit().putLong("offset_$out", 0).apply() }) { Text("Về 0") }
            }
        }
        if (Tunnel.configured) Section("Xem từ xa (đường hầm riêng)") {
            var st by remember { mutableStateOf(Tunnel.status()) }
            LaunchedEffect(Unit) { while (true) { st = Tunnel.status(); kotlinx.coroutines.delay(3000) } }
            Text(st.lines().joinToString("\n") { l ->
                l.replace("mgmt=true", "điều phối: đã nối").replace("mgmt=false", "điều phối: mất kết nối")
                    .replace("signal=true", "").replace("signal=false", "").replace("relay=false", "· nối thẳng").replace("relay=true", "· qua relay")
            }, color = Color.White, fontSize = 14.sp)
            Button(onClick = { Tunnel.forget(); App.api.token = null }) { Text("Ngắt và gỡ đường hầm (đăng nhập lại)") }
        }
        if (!Tunnel.configured) Section("Máy chủ") {
            Box(Modifier.fillMaxWidth().background(Color(0xFF2A2A2A), RoundedCornerShape(8.dp))) {
                BasicTextField(value = server, onValueChange = { server = it }, singleLine = true,
                    textStyle = TextStyle(color = Color.White, fontSize = 18.sp), cursorBrush = SolidColor(Color.White),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                    modifier = Modifier.fillMaxWidth().padding(12.dp).tvFieldNav())
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = { App.api.base = server; msg = "Đã lưu máy chủ: ${App.api.base}"; HomeCache.rows = null }) { Text("Lưu") }
                Button(onClick = {
                    App.api.resetServer(); HomeCache.rows = null
                    scope.launch { server = Homes.refresh(); msg = "Tự chọn máy chủ trong nhà: $server (.244 trước, .243 dự phòng)" }
                }) { Text("Mặc định") }
            }
        }
    }
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().background(Color(0xFF1C1C1C), RoundedCornerShape(10.dp)).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(title, color = Color.LightGray, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
        content()
    }
}
