package vn.hgvm.tv

import android.content.Context
import android.os.Build
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import vn.hgvm.tun.hgvmtun.Hgvmtun
import java.util.concurrent.TimeUnit

/**
 * Đường hầm riêng (NetBird nhúng, chạy trong app – không phải VPN của cả máy). Dùng khi TV ở ngoài mạng nhà:
 * đăng nhập tài khoản HGVM tại cổng gia nhập công khai -> nhận mã gia nhập + phiên TV -> nối đường hầm ->
 * mọi request tới server đi qua http://127.0.0.1:PORT (cổng nội bộ do thư viện mở, nối vào server trong đường hầm).
 */
object Tunnel {
    const val ENROLL_URL = "https://netbird.hgvm.io.vn/hgvm/enroll"
    private const val PORT = 18092

    sealed interface State {
        data object Off : State
        data object Connecting : State
        data class Ready(val port: Int) : State
        data class Failed(val msg: String) : State
    }

    val state = MutableStateFlow<State>(State.Off)
    private lateinit var ctx: Context
    private val prefs get() = ctx.getSharedPreferences("tunnel", Context.MODE_PRIVATE)
    private val dir get() = ctx.filesDir.resolve("tun").path

    fun init(c: Context) { ctx = c.applicationContext }

    /** Đã gia nhập đường hầm (TV dùng chế độ "ở ngoài mạng nhà"). */
    val configured get() = prefs.getString("target", null) != null
    private val target get() = prefs.getString("target", null)
    private val mgmt get() = prefs.getString("mgmt", null) ?: "https://netbird.hgvm.io.vn"

    /** Địa chỉ server khi đi qua đường hầm (cổng cố định để URL ảnh ổn định giữa các lần mở app). */
    fun base(): String = "http://127.0.0.1:" + ((state.value as? State.Ready)?.port ?: PORT)

    private val lock = Any()

    /** Nối đường hầm (chạy trên luồng nền; gọi nhiều lần an toàn). */
    suspend fun connect(setupKey: String = ""): Boolean = withContext(Dispatchers.IO) {
        val t = target ?: return@withContext false
        synchronized(lock) {
            if (state.value is State.Ready && Hgvmtun.running()) return@withContext true
            state.value = State.Connecting
            try {
                Hgvmtun.start(mgmt, setupKey, deviceName(), dir)
                val p = Hgvmtun.forward(t, PORT.toLong()).toInt()
                state.value = State.Ready(p)
                true
            } catch (e: Exception) {
                state.value = State.Failed(e.message ?: e.toString())
                false
            }
        }
    }

    fun status(): String = try { Hgvmtun.status() } catch (e: Exception) { e.message ?: "" }

    /** Gỡ hẳn: xoá khoá thiết bị + cấu hình; TV quay về màn đăng nhập. */
    fun forget() {
        try { Hgvmtun.forget(dir) } catch (_: Exception) {}
        prefs.edit().clear().apply()
        state.value = State.Off
    }

    fun deviceName(): String = android.provider.Settings.Global.getString(ctx.contentResolver, "device_name")
        ?: "${Build.MANUFACTURER} ${Build.MODEL}"

    class NeedTotp(msg: String) : Exception(msg)

    private val http by lazy { OkHttpClient.Builder().connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS).build() }

    private fun post(body: JSONObject): Pair<Int, JSONObject> = try {
        http.newCall(Request.Builder().url(ENROLL_URL).header("User-Agent", "HGVM-TV/${BuildConfig.VERSION_NAME}")
            .post(body.toString().toRequestBody("application/json".toMediaType())).build()).execute().use { r ->
            val t = r.body?.string() ?: ""
            val o = try { JSONObject(t.ifEmpty { "{}" }) } catch (_: Exception) { JSONObject() }
            if (!r.isSuccessful) {
                val m = o.optString("error").ifEmpty { "Lỗi máy chủ (HTTP ${r.code})" }
                throw if (o.optBoolean("need_totp")) NeedTotp(m) else Exception(m)
            }
            r.code to o
        }
    } catch (e: java.io.IOException) {
        throw Exception("Không kết nối được máy chủ – kiểm tra Internet của TV (${e.message})")
    }

    /**
     * Đăng nhập từ xa: gửi tài khoản tới cổng gia nhập (HTTPS công khai), lưu cấu hình, nối đường hầm, lưu phiên.
     * Ở ngoài mạng nhà, TV mới phải được quản trị duyệt: onPending(mã) được gọi rồi chờ tối đa 15 phút.
     * Ném Exception kèm thông báo tiếng Việt khi lỗi.
     */
    suspend fun enroll(username: String, password: String, totp: String, onPending: (String) -> Unit = {}): Unit = withContext(Dispatchers.IO) {
        val body = JSONObject().put("username", username.trim()).put("password", password).put("totp", totp.trim())
            .put("name", deviceName()).put("model", "${Build.MANUFACTURER} ${Build.MODEL}").put("app_version", BuildConfig.VERSION_NAME)
            .put("device_id", android.provider.Settings.Secure.getString(ctx.contentResolver, android.provider.Settings.Secure.ANDROID_ID) ?: "")
        var (code, j) = post(body)
        if (code == 202) {
            val wait = JSONObject().put("request_id", j.optString("request_id")).put("secret", j.optString("secret"))
            withContext(Dispatchers.Main) { onPending(j.optString("code")) }
            while (true) {
                kotlinx.coroutines.delay(4000)
                val (c2, j2) = try { post(wait) } catch (e: Exception) {
                    if (e.message?.startsWith("Không kết nối được") == true) continue else throw e
                }
                if (c2 == 200) { j = j2; break }
            }
        }
        prefs.edit().putString("mgmt", j.optString("mgmt")).putString("target", j.optString("target")).apply()
        if (!connect(j.optString("setup_key"))) {
            val m = (state.value as? State.Failed)?.msg ?: ""
            prefs.edit().clear().apply()
            state.value = State.Off
            throw Exception("Không nối được đường hầm: $m")
        }
        App.api.userName = j.optJSONObject("user")?.optString("display_name")
        App.api.token = j.optString("token")
    }
}
