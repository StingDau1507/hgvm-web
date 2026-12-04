package vn.hgvm.tv

import android.graphics.Bitmap
import android.os.Build
import android.provider.Settings
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Text
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import kotlinx.coroutines.delay
import org.json.JSONObject

fun qr(text: String, size: Int = 360): Bitmap {
    val m = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, size, size, mapOf(EncodeHintType.MARGIN to 1))
    val px = IntArray(size * size) { i -> if (m[i % size, i / size]) 0xFF000000.toInt() else 0xFFFFFFFF.toInt() }
    return Bitmap.createBitmap(px, size, size, Bitmap.Config.ARGB_8888)
}

/** Ghép TV: hiện mã + QR, người dùng xác nhận trên điện thoại (trang /tv của dịch vụ TV), TV hỏi lại mỗi 3 s. */
@Composable
fun PairScreen() {
    val ctx = LocalContext.current
    var code by remember { mutableStateOf<JSONObject?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    var attempt by remember { mutableIntStateOf(0) }
    var remote by remember { mutableStateOf(false) }
    if (remote) { RemoteLoginScreen(onBack = { remote = false; attempt++ }); return }
    LaunchedEffect(attempt) {
        code = null
        val name = Settings.Global.getString(ctx.contentResolver, "device_name") ?: "${Build.MANUFACTURER} ${Build.MODEL}"
        val c = try {
            App.api.post("/tv/pair/start", JSONObject().put("name", name).put("model", "${Build.MANUFACTURER} ${Build.MODEL}")
                .put("app_version", BuildConfig.VERSION_NAME))
        } catch (e: Exception) {
            msg = "Không kết nối được máy chủ ${App.api.base}\n(${e.message}). Tự thử lại sau 10 giây…"
            delay(10_000); attempt++; return@LaunchedEffect
        }
        code = c; msg = null
        val interval = c.optLong("interval", 3) * 1000
        val until = System.currentTimeMillis() + c.optLong("expires_in", 600) * 1000
        while (System.currentTimeMillis() < until) {
            delay(interval)
            val r = try { App.api.post("/tv/pair/poll", JSONObject().put("device_code", c.optString("device_code"))) } catch (_: Exception) { continue }
            when (r.optString("status")) {
                "ok" -> {
                    App.api.userName = r.optJSONObject("user")?.optString("display_name")
                    App.api.token = r.optString("token")
                    return@LaunchedEffect
                }
                "denied" -> { msg = "Yêu cầu đã bị từ chối. Tạo mã mới…"; delay(3000); break }
                "expired" -> break
            }
        }
        attempt++
    }
    Box(Modifier.fillMaxSize().background(Bg).padding(horizontal = 64.dp, vertical = 40.dp), contentAlignment = Alignment.Center) {
        val c = code
        if (c == null) {
            Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(18.dp)) {
                Text(msg ?: "Đang lấy mã đăng nhập…", color = Color.LightGray, fontSize = 18.sp)
                if (msg != null) RemoteButton { remote = true }
            }
            return@Box
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(56.dp)) {
            Column(Modifier.width(560.dp)) {
                Text("HGVM", color = Red, fontSize = 40.sp, fontWeight = FontWeight.Black)
                Spacer(Modifier.height(12.dp))
                Text("Đăng nhập TV này", color = Color.White, fontSize = 28.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.height(16.dp))
                Text("1. Trên điện thoại (cùng Wi-Fi nhà), quét mã QR bên cạnh", color = Color(0xFFDDDDDD), fontSize = 18.sp)
                Text("    hoặc mở  ${c.optString("short_url").removePrefix("http://")}", color = Color(0xFFDDDDDD), fontSize = 18.sp)
                Text("2. Nhập mã:", color = Color(0xFFDDDDDD), fontSize = 18.sp, modifier = Modifier.padding(top = 8.dp))
                Text(c.optString("user_code"), color = Color.White, fontSize = 56.sp, fontWeight = FontWeight.Bold,
                    fontFamily = FontFamily.Monospace, modifier = Modifier.padding(vertical = 8.dp))
                Text("3. Đăng nhập bằng tài khoản xem phim và bấm \"Cho phép\"", color = Color(0xFFDDDDDD), fontSize = 18.sp)
                Spacer(Modifier.height(18.dp))
                Text(msg ?: "Mã có hiệu lực 10 phút · TV tự vào trang chủ khi xong", color = Color.Gray, fontSize = 14.sp)
                Spacer(Modifier.height(18.dp))
                RemoteButton { remote = true }
            }
            val bmp = remember(c) { qr(c.optString("verify_url")).asImageBitmap() }
            Box(Modifier.background(Color.White, RoundedCornerShape(12.dp)).padding(12.dp)) {
                Image(bmp, contentDescription = null, modifier = Modifier.size(300.dp))
            }
        }
    }
}

@Composable
private fun RemoteButton(onClick: () -> Unit) {
    androidx.tv.material3.Button(onClick = onClick) { Text("TV đang ở ngoài mạng nhà? Đăng nhập bằng tài khoản") }
}
