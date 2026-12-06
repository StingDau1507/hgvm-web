package vn.hgvm.tv

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class HttpError(val code: Int, msg: String, val body: JSONObject = JSONObject()) : Exception(msg)

/** Gọi dịch vụ TV (tvsvc). Token thiết bị gửi bằng Authorization: Bearer cho API, ảnh, playlist, segment, khoá. */
class Api(ctx: Context) {
    private val prefs = ctx.getSharedPreferences("hgvm", Context.MODE_PRIVATE)
    val signedIn = MutableStateFlow(false)

    var base: String
        // 1.9.0 (M2): ở nhà tự chọn .244 rồi .243 (Homes); máy chủ người dùng tự đặt trong Cài đặt thì dùng đúng địa chỉ đó
        get() = if (Tunnel.configured) Tunnel.base() else prefs.getString("server", null).let { s ->
            if (Homes.isAuto(s)) Homes.home else s!!.trim().trimEnd('/') }
        set(v) { prefs.edit().putString("server", v.trim().trimEnd('/')).apply() }

    /** Cài đặt -> "Mặc định": bỏ máy chủ tự đặt, quay về tự chọn trong nhà (.244, dự phòng .243). */
    fun resetServer() { prefs.edit().remove("server").apply() }

    /** Đang tự chọn máy chủ trong nhà (không đường hầm, không máy chủ tự đặt) -> cần thăm dò Homes. */
    val autoHome: Boolean get() = !Tunnel.configured && Homes.isAuto(prefs.getString("server", null))

    @Volatile private var tokenCache: String? = null
    var token: String?
        get() {
            tokenCache?.let { return it }
            val enc = prefs.getString("token", null) ?: return null
            return try { TokenCrypto.decrypt(enc).also { tokenCache = it } } catch (_: Exception) { null }
        }
        set(v) {
            tokenCache = v
            prefs.edit().putString("token", v?.let { TokenCrypto.encrypt(it) }).apply()
            signedIn.value = v != null
        }

    var userName: String?
        get() = prefs.getString("user", null)
        set(v) { prefs.edit().putString("user", v).apply() }

    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(40, TimeUnit.SECONDS) // server có thể giữ request tới ~25 s khi đang tạo segment
        .addInterceptor { chain ->
            val req = chain.request()
            val b = req.newBuilder().header("X-HGVM", "1").header("User-Agent", "HGVM-TV/${BuildConfig.VERSION_NAME}")
            val t = token
            // token chỉ gửi tới đúng gốc (scheme + host + cổng) của máy chủ HGVM – không so tiền tố chuỗi (…:80920, ….evil.com)
            if (t != null && Homes.trusted(req.url, base)) b.header("Authorization", "Bearer $t")
            val resp = try { chain.proceed(b.build()) } catch (e: java.io.IOException) {
                if (Homes.isHome(req.url) && autoHome) Homes.kick()   // địa chỉ trong nhà không trả lời -> thăm dò lại ở nền
                throw e
            }
            if (resp.code == 401 && t != null && req.url.encodedPath.let { it.startsWith("/api/") || it == "/tv/play" }) {
                token = null // TV bị đăng xuất (xoá phiên trên web / đổi mật khẩu) -> về màn ghép
            }
            resp
        }
        .build()

    init { signedIn.value = token != null }

    fun url(path: String?): String? = when {
        path.isNullOrEmpty() -> null
        path.startsWith("http") -> path
        else -> base + path
    }

    private val JSON = "application/json".toMediaType()

    private fun exec(r: Request): JSONObject = http.newCall(r).execute().use { resp ->
        val body = resp.body?.string() ?: ""
        val j = try { JSONObject(body.ifEmpty { "{}" }) } catch (_: Exception) { JSONObject() }
        if (!resp.isSuccessful) throw HttpError(resp.code, j.optString("error").ifEmpty { "Lỗi máy chủ (HTTP ${resp.code})" }, j)
        j
    }

    suspend fun get(path: String): JSONObject = withContext(Dispatchers.IO) {
        exec(Request.Builder().url(base + path).build())
    }

    suspend fun post(path: String, data: JSONObject = JSONObject()): JSONObject = withContext(Dispatchers.IO) {
        exec(Request.Builder().url(base + path).post(data.toString().toRequestBody(JSON)).build())
    }

    suspend fun delete(path: String): JSONObject = withContext(Dispatchers.IO) {
        exec(Request.Builder().url(base + path).delete().build())
    }

    fun postQuiet(path: String, data: JSONObject) {
        postCode(path, data)
    }

    /** POST không ném lỗi; trả về (mã HTTP, nội dung JSON) – mã 0 khi mất mạng. */
    fun postCode(path: String, data: JSONObject): Pair<Int, JSONObject> = try {
        http.newCall(Request.Builder().url(base + path).post(data.toString().toRequestBody(JSON)).build()).execute().use { r ->
            val b = r.body?.string() ?: ""
            r.code to (try { JSONObject(b.ifEmpty { "{}" }) } catch (_: Exception) { JSONObject() })
        }
    } catch (_: Exception) {
        0 to JSONObject()
    }

    /** Gửi lỗi về Quản trị → Lỗi & báo lỗi (chạy nền, không bao giờ ném lỗi). */
    fun reportError(kind: String, message: String, titleId: String?, episodeId: String?, detail: JSONObject? = null, note: String? = null) {
        val d = JSONObject().put("kind", kind).put("message", message.take(500)).put("title_id", titleId).put("episode_id", episodeId)
            .put("note", note).put("detail", (detail ?: JSONObject()).put("app", BuildConfig.VERSION_NAME))
        kotlin.concurrent.thread { postQuiet("/tv/report", d) }
    }
}

/** Mã hoá token bằng khoá AES của Android Keystore (khoá không rời thiết bị). */
object TokenCrypto {
    private const val ALIAS = "hgvm_token"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val g = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        g.init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).build())
        return g.generateKey()
    }

    fun encrypt(s: String): String {
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, key())
        val out = c.iv + c.doFinal(s.toByteArray())
        return Base64.encodeToString(out, Base64.NO_WRAP)
    }

    fun decrypt(s: String): String {
        val b = Base64.decode(s, Base64.NO_WRAP)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b, 0, 12))
        return String(c.doFinal(b, 12, b.size - 12))
    }
}
