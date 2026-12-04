package vn.hgvm.phone

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/** Tự cập nhật: hỏi /phone/app, có bản mới thì tải APK, kiểm sha256, cài qua PackageInstaller. */
object Updater {
    val available = MutableStateFlow<JSONObject?>(null)
    val error = MutableStateFlow<String?>(null)
    val dismissed = MutableStateFlow(false)
    private var checked = false

    suspend fun check(force: Boolean = false): JSONObject? {
        if (checked && !force) return available.value
        checked = true
        if (force) dismissed.value = false
        val j = try { App.api.get("/phone/app") } catch (_: Exception) { return null }
        val v = if (j.optInt("version_code") > BuildConfig.VERSION_CODE) j else null
        available.value = v
        return v
    }

    suspend fun download(info: JSONObject, progress: (Int) -> Unit): File = withContext(Dispatchers.IO) {
        val dir = File(App.I.cacheDir, "update").apply { mkdirs() }
        val f = File(dir, "hgvm-phone.apk")
        App.api.http.newCall(Request.Builder().url(App.api.url(info.optString("apk_url"))!!).build()).execute().use { r ->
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

    fun install(ctx: Context, f: File) {
        val pi = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(ctx.packageName)
        if (Build.VERSION.SDK_INT >= 31) params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        val id = pi.createSession(params)
        pi.openSession(id).use { s ->
            s.openWrite("base.apk", 0, f.length()).use { out -> f.inputStream().use { it.copyTo(out) }; s.fsync(out) }
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            s.commit(PendingIntent.getBroadcast(ctx, id, Intent(ctx, InstallReceiver::class.java), flags).intentSender)
        }
    }
}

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
