package vn.hgvm.tv

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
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
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Button
import androidx.tv.material3.Text
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** Đăng nhập khi TV ở ngoài mạng nhà: tài khoản HGVM -> đường hầm riêng tự nối. */
@Composable
fun RemoteLoginScreen(onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    var user by remember { mutableStateOf("") }
    var pass by remember { mutableStateOf("") }
    var totp by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var showTotp by remember { mutableStateOf(false) }
    var waiting by remember { mutableStateOf(false) }
    val first = remember { FocusRequester() }
    LaunchedEffect(Unit) { delay(100); try { first.requestFocus() } catch (_: Exception) {} }
    fun go() {
        if (busy || user.isBlank() || pass.isEmpty()) { msg = "Nhập tên đăng nhập và mật khẩu"; return }
        busy = true; msg = "Đang đăng nhập và nối đường hầm riêng… (tối đa 1 phút)"
        scope.launch {
            try {
                Tunnel.enroll(user, pass, totp) { code ->
                    waiting = true
                    msg = "TV này đăng nhập từ bên ngoài mạng nhà nên cần quản trị duyệt (qua Telegram hoặc trang Quản trị).\n" +
                        "Mã của TV: $code – giữ màn hình này, được duyệt là tự vào (tối đa 15 phút)."
                }
            } catch (e: Exception) {
                if (e is Tunnel.NeedTotp) showTotp = true
                msg = e.message; busy = false; waiting = false
            }
        }
    }
    Box(Modifier.fillMaxSize().background(Bg).padding(horizontal = 64.dp, vertical = 40.dp), contentAlignment = Alignment.Center) {
        Column(Modifier.width(620.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("HGVM", color = Red, fontSize = 40.sp, fontWeight = FontWeight.Black)
            Text("Xem từ xa (ngoài mạng nhà)", color = Color.White, fontSize = 28.sp, fontWeight = FontWeight.Bold)
            Text("Đăng nhập bằng tài khoản xem phim. TV sẽ tự nối đường hầm riêng về máy chủ – không cần cài thêm gì. TV mới đăng nhập từ bên ngoài cần quản trị duyệt.",
                color = Color(0xFFBBBBBB), fontSize = 16.sp)
            Field("Tên đăng nhập", user, { user = it }, Modifier.focusRequester(first))
            Field("Mật khẩu", pass, { pass = it }, password = true, onDone = if (showTotp) null else ::go)
            if (showTotp) Field("Mã xác thực 2 bước (6 số, trong app Google Authenticator)", totp, { totp = it.filter(Char::isDigit).take(6) }, number = true, onDone = ::go)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp), modifier = Modifier.padding(top = 6.dp)) {
                Button(onClick = ::go, enabled = !busy) { Text(if (waiting) "Đang chờ duyệt…" else if (busy) "Đang nối…" else "Đăng nhập") }
                Button(onClick = onBack, enabled = !busy) { Text("Quay lại") }
            }
            msg?.let { Text(it, color = if (waiting) Color(0xFFFFD54F) else if (busy) Color.LightGray else Color(0xFFFF8A80), fontSize = 15.sp) }
        }
    }
}

@Composable
private fun Field(label: String, value: String, onChange: (String) -> Unit, modifier: Modifier = Modifier,
                  password: Boolean = false, number: Boolean = false, onDone: (() -> Unit)? = null) {
    var focused by remember { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, color = Color.LightGray, fontSize = 14.sp)
        Box(Modifier.fillMaxWidth().background(if (focused) Color(0xFF444444) else Color(0xFF2A2A2A), RoundedCornerShape(8.dp))) {
            BasicTextField(value = value, onValueChange = onChange, singleLine = true,
                textStyle = TextStyle(color = Color.White, fontSize = 20.sp), cursorBrush = SolidColor(Color.White),
                visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
                keyboardOptions = KeyboardOptions(
                    keyboardType = when { password -> KeyboardType.Password; number -> KeyboardType.Number; else -> KeyboardType.Ascii },
                    imeAction = if (onDone != null) ImeAction.Done else ImeAction.Next, autoCorrectEnabled = false),
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onDone = { onDone?.invoke() }),
                modifier = modifier.fillMaxWidth().padding(14.dp).tvFieldNav().onFocusChanged { focused = it.isFocused })
        }
    }
}

/** Mở app khi đang ở chế độ xem từ xa: chờ đường hầm nối xong. */
@Composable
fun TunnelWaitScreen(s: Tunnel.State) {
    val scope = rememberCoroutineScope()
    val fr = remember { FocusRequester() }
    LaunchedEffect(s) {
        if (s is Tunnel.State.Off) Tunnel.connect()
        if (s is Tunnel.State.Failed) { try { fr.requestFocus() } catch (_: Exception) {}; delay(15_000); Tunnel.connect() }
    }
    Box(Modifier.fillMaxSize().background(Bg), contentAlignment = Alignment.Center) {
        Column(Modifier.width(640.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Text("HGVM", color = Red, fontSize = 40.sp, fontWeight = FontWeight.Black)
            when (s) {
                is Tunnel.State.Failed -> {
                    Text("Chưa nối được về máy chủ", color = Color.White, fontSize = 24.sp, fontWeight = FontWeight.Bold)
                    Text("Kiểm tra Internet của TV. Tự thử lại sau 15 giây.\n(${s.msg.take(200)})", color = Color(0xFFBBBBBB), fontSize = 15.sp)
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Button(onClick = { scope.launch { Tunnel.connect() } }, modifier = Modifier.focusRequester(fr)) { Text("Thử lại ngay") }
                        Button(onClick = { Tunnel.forget(); App.api.token = null }) { Text("Đăng nhập lại") }
                    }
                }
                else -> Text("Đang nối đường hầm riêng về máy chủ…", color = Color.LightGray, fontSize = 20.sp)
            }
        }
    }
}
