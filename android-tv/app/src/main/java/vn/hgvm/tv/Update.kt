package vn.hgvm.tv

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.net.Uri
import android.provider.Settings
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.tv.material3.Button
import androidx.tv.material3.Text
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/** Tự cập nhật: hỏi /tv/app, có bản mới thì tải APK, kiểm sha256, mở trình cài của Android (bấm "Cài đặt" 1 lần). */
object Updater {
    val available = MutableStateFlow<JSONObject?>(null)
    val error = MutableStateFlow<String?>(null)
    /** true sau khi bấm "Để sau"; kiểm tra lại bằng tay (Cài đặt / nút Cập nhật ở trang chủ) thì hiện lại hộp thoại. */
    val dismissed = MutableStateFlow(false)

    /** Cài bằng PackageInstaller (có báo lỗi rõ ràng, khác với mở file APK bằng ACTION_VIEW). */
    fun install(ctx: Context, f: File) {
        val pi = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(ctx.packageName)
        if (Build.VERSION.SDK_INT >= 31) params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        val id = pi.createSession(params)
        pi.openSession(id).use { s ->
            s.openWrite("base.apk", 0, f.length()).use { out -> f.inputStream().use { it.copyTo(out) }; s.fsync(out) }
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            val pIntent = PendingIntent.getBroadcast(ctx, id, Intent(ctx, InstallReceiver::class.java), flags)
            s.commit(pIntent.intentSender)
        }
    }
    private var checked = false

    suspend fun check(force: Boolean = false): JSONObject? {
        if (checked && !force) return available.value
        checked = true
        if (force) dismissed.value = false
        val j = try { App.api.get("/tv/app") } catch (_: Exception) { return null }
        val v = if (j.optInt("version_code") > BuildConfig.VERSION_CODE) j else null
        available.value = v
        return v
    }

    suspend fun download(info: JSONObject, progress: (Int) -> Unit): File = withContext(Dispatchers.IO) {
        val dir = File(App.I.cacheDir, "update").apply { mkdirs() }
        val f = File(dir, "hgvm-tv.apk")
        val req = Request.Builder().url(App.api.url(info.optString("apk_url"))!!).build()
        App.api.http.newCall(req).execute().use { r ->
            if (!r.isSuccessful) throw HttpError(r.code, "Tải bản mới lỗi HTTP ${r.code}")
            val body = r.body!!
            val total = body.contentLength()
            val md = MessageDigest.getInstance("SHA-256")
            f.outputStream().use { out ->
                val buf = ByteArray(64 * 1024)
                var n = 0L
                body.byteStream().use { inp ->
                    while (true) {
                        val k = inp.read(buf); if (k < 0) break
                        out.write(buf, 0, k); md.update(buf, 0, k); n += k
                        if (total > 0) progress((n * 100 / total).toInt())
                    }
                }
            }
            val hex = md.digest().joinToString("") { "%02x".format(it) }
            if (info.optString("sha256").isNotEmpty() && hex != info.optString("sha256")) throw Exception("File tải về bị hỏng, thử lại")
        }
        f
    }
}

@Composable
fun UpdateDialog() {
    val ctx = LocalContext.current
    val info by Updater.available.collectAsState()
    val dismissed by Updater.dismissed.collectAsState()
    var status by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val err by Updater.error.collectAsState()
    LaunchedEffect(err) { err?.let { status = "Cài không thành công: $it"; Updater.error.value = null } }
    val scope = rememberCoroutineScope()
    LaunchedEffect(Unit) { Updater.check() }
    val i = info ?: return
    if (dismissed) return
    val fr = remember { FocusRequester() }
    // Dialog = cửa sổ riêng, giữ con trỏ trong hộp thoại (không lọt xuống thẻ phim phía sau)
    Dialog(onDismissRequest = { Updater.dismissed.value = true }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
    Box(Modifier.fillMaxSize().background(Color(0xCC000000)), contentAlignment = Alignment.Center) {
        Column(Modifier.width(560.dp).background(Color(0xFF222222), RoundedCornerShape(12.dp)).padding(28.dp)) {
            Text("Có bản mới ${i.optString("version_name")}", fontSize = 24.sp, fontWeight = FontWeight.Bold, color = Color.White)
            i.optString("notes").takeIf { it.isNotBlank() }?.let { Text(it, color = Color.LightGray, modifier = Modifier.padding(top = 8.dp)) }
            Text(status ?: "Đang dùng ${BuildConfig.VERSION_NAME}. Cập nhật mất khoảng 1 phút.", color = Color.Gray,
                modifier = Modifier.padding(top = 12.dp, bottom = 18.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = {
                    if (busy) return@Button
                    busy = true
                    scope.launch {
                        try {
                            if (!ctx.packageManager.canRequestPackageInstalls()) {
                                status = "Chọn \"HGVM Phim\" trong danh sách, bật Cho phép, rồi bấm Back và Cập nhật lại"
                                try {
                                    ctx.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
                                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                                    return@launch
                                } catch (_: Exception) { /* TV không có màn này -> thử cài luôn */ }
                            }
                            status = "Đang tải…"
                            val f = Updater.download(i) { status = "Đang tải… $it%" }
                            status = "Đang cài… bấm \"Cài đặt\" nếu Android hỏi. Xong app sẽ tự đóng, mở lại là dùng bản mới."
                            withContext(Dispatchers.IO) { Updater.install(ctx, f) }
                        } catch (e: Exception) { status = "Lỗi: ${e.message}" }
                        finally { busy = false }
                    }
                }, modifier = Modifier.focusRequester(fr)) { Text("Cập nhật") }
                Button(onClick = { Updater.dismissed.value = true }) { Text("Để sau") }
            }
        }
    }
    LaunchedEffect(Unit) { delay(100); try { fr.requestFocus() } catch (_: Exception) {} }
    }
}

/** Nhận kết quả từ PackageInstaller: cần người dùng xác nhận -> mở màn xác nhận; lỗi -> báo lên hộp thoại. */
class InstallReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        when (val st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, -999)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")
                val confirm = i.getParcelableExtra<Intent>(Intent.EXTRA_INTENT) ?: return
                c.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
            PackageInstaller.STATUS_SUCCESS -> {}
            else -> Updater.error.value = i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "mã $st"
        }
    }
}
