package vn.hgvm.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import java.net.Inet4Address
import android.net.NetworkCapabilities
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import vn.hgvm.tun.hgvmtun.Hgvmtun
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class HttpError(val code: Int, msg: String, val body: JSONObject = JSONObject()) : Exception(msg)

/**
 * Đường đi tới máy chủ (dịch vụ HGVM cho app, cổng 8092 – cùng dịch vụ với app TV):
 *  - ở mạng nhà: thẳng tới máy chủ trong nhà (xem file gốc, không qua đường hầm), theo thứ tự HOMES:
 *    VIP http://192.168.88.244:8092 (luôn ở máy đầu não) trước, http://192.168.88.243:8092 (home, chuyển tiếp) dự phòng;
 *  - ra ngoài (4G, Wi-Fi khác): đường hầm riêng NetBird chạy trong app -> http://127.0.0.1:18092.
 * Đổi mạng thì tự chọn lại (App đăng ký theo dõi mạng).
 */
object Conn {
    /** Máy chủ trong nhà theo thứ tự ưu tiên (0.9.21): .244 trước, .243 dự phòng. Chọn lại mỗi lần kiểm mạng (atHome). */
    val HOMES = listOf("http://192.168.88.244:8092", "http://192.168.88.243:8092")
    const val ENROLL_URL = "https://netbird.hgvm.io.vn/hgvm/enroll"
    private const val PORT = 18092
    const val LOCAL = "http://127.0.0.1:$PORT"

    /** Địa chỉ trong nhà đang dùng (lần thăm dò gần nhất trả lời được; mặc định HOMES[0]). */
    @Volatile var home: String = HOMES[0]
        private set

    /** Token đăng nhập CHỈ gửi tới đúng các gốc này: HOMES + LOCAL (so khớp scheme + host + cổng, không so tiền tố chuỗi). */
    private val TRUSTED: List<HttpUrl> = (HOMES + LOCAL).map { it.toHttpUrl() }
    fun trusted(u: HttpUrl): Boolean = TRUSTED.any { it.scheme == u.scheme && it.host == u.host && it.port == u.port }

    sealed interface State {
        data object Idle : State
        data object Connecting : State
        data class Ready(val base: String, val home: Boolean) : State
        data class Failed(val msg: String) : State
    }

    val state = MutableStateFlow<State>(State.Idle)
    /** Đường dùng lần gần nhất: đang nối lại thì vẫn gọi theo đường đó (ở ngoài mà gọi địa chỉ trong nhà sẽ chui qua Tailscale). */
    @Volatile private var lastBase: String? = null
    val base: String get() = (state.value as? State.Ready)?.base ?: lastBase
        ?: if (::ctx.isInitialized && configured && (forceTunnel || homeLan() == null)) LOCAL else home
    val atHomeNow: Boolean get() = (state.value as? State.Ready)?.home == true

    private lateinit var ctx: Context
    private val prefs get() = ctx.getSharedPreferences("tunnel", Context.MODE_PRIVATE)
    private val dir get() = ctx.filesDir.resolve("tun").path
    private val lock = Mutex()

    fun init(c: Context) {
        ctx = c.applicationContext
        // bản cũ (WebView) cấp phiên web + đích cổng 80 -> app gốc phải đăng nhập lại
        if (prefs.getString("target", null) != null && prefs.getString("kind", null) != "app") forget()
    }

    val configured get() = prefs.getString("target", null) != null

    fun deviceName(): String = android.provider.Settings.Global.getString(ctx.contentResolver, "device_name")
        ?: "${Build.MANUFACTURER} ${Build.MODEL}"

    private val probeHttp = OkHttpClient.Builder().connectTimeout(1500, TimeUnit.MILLISECONDS)
        .readTimeout(2000, TimeUnit.MILLISECONDS).callTimeout(3, TimeUnit.SECONDS).build()

    /** Thử/khắc phục: luôn đi đường hầm kể cả khi đang ở nhà (nhấn giữ mục Kết nối trong tab Tôi). */
    var forceTunnel: Boolean
        get() = prefs.getBoolean("force_tunnel", false)
        set(v) { prefs.edit().putBoolean("force_tunnel", v).apply() }

    private val cm get() = ctx.getSystemService(ConnectivityManager::class.java)

    /** Có VPN khác đang bật (Tailscale, VPN công ty…). */
    fun vpnOn(): Boolean = try {
        cm.getNetworkCapabilities(cm.activeNetwork)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
    } catch (_: Exception) { false }

    /** Mạng thật (Wi-Fi / dây / 4G, không phải VPN) đang có Internet; ưu tiên Wi-Fi, dây. */
    @Suppress("DEPRECATION")
    private fun physical(): List<Network> = try {
        cm.allNetworks.mapNotNull { n -> cm.getNetworkCapabilities(n)?.let { n to it } }
            .filter { (_, c) -> !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) && c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) }
            .sortedBy { (_, c) -> if (c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) 0 else 1 }
            .map { it.first }
    } catch (_: Exception) { emptyList() }

    /** Dải mạng trong nhà: 192.168.88.x (máy tính, điện thoại), 192.168.40.x (Wi-Fi IoT: TV, máy chiếu…). */
    private val HOME_NETS = setOf(88, 40)

    /** Wi-Fi/dây của nhà: mạng thật (không qua VPN) có địa chỉ 192.168.88.x hoặc 192.168.40.x. Tailscale tới được máy chủ trong nhà không tính. */
    private fun homeLan(): Network? = physical().firstOrNull { n ->
        val c = cm.getNetworkCapabilities(n)
        (c?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true || c?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true) &&
            cm.getLinkProperties(n)?.linkAddresses?.any { la ->
                val a = la.address
                a is Inet4Address && a.address.let { b -> (b[0].toInt() and 255) == 192 && (b[1].toInt() and 255) == 168 && (b[2].toInt() and 255) in HOME_NETS }
            } == true
    }

    suspend fun atHome(): Boolean = withContext(Dispatchers.IO) {
        if (forceTunnel && configured) return@withContext false
        val lan = homeLan()
        // đã có đường hầm mà không ở Wi-Fi nhà -> là ở ngoài (kể cả khi Tailscale vẫn tới được máy chủ)
        if (lan == null && configured) return@withContext false
        val c = if (lan != null) probeHttp.newBuilder().socketFactory(lan.socketFactory).build() else probeHttp
        val h = pickHome(c) ?: return@withContext false
        home = h
        true
    }

    /** Thăm dò /healthz MỌI địa chỉ HOMES cùng lúc; trả địa chỉ ĐẦU TIÊN THEO THỨ TỰ HOMES trả lời 200 (null = không cái nào). */
    private suspend fun pickHome(c: OkHttpClient): String? = coroutineScope {
        val probes = HOMES.map { h ->
            async(Dispatchers.IO) {
                try { c.newCall(Request.Builder().url("$h/healthz").build()).execute().use { it.code == 200 } } catch (_: Exception) { false }
            }
        }
        HOMES.indices.firstOrNull { probes[it].await() }?.let { HOMES[it] }
    }

    /** Mạng thật mà cả app đang bám vào (để đường hầm không chui qua VPN khác). */
    var boundNet: Network? = null
        private set

    /** Ở ngoài mà có VPN khác (Tailscale…): cho riêng app đi thẳng mạng thật, không qua VPN đó.
     *  VPN không cho đi vòng (allowBypass) thì bỏ, chạy như cũ. Trả về true nếu bám mạng đã đổi. */
    private fun bindForTunnel(): Boolean = bindTo(if (vpnOn()) physical().firstOrNull() else null)

    /** Mạng đã thử bám mà VPN không cho -> không thử lại (tránh khởi động lại đường hầm liên tục). */
    private var bindRefused: Network? = null

    private fun bindTo(want: Network?): Boolean {
        if (want == boundNet || (want != null && want == bindRefused)) return false
        try { cm.bindProcessToNetwork(null) } catch (_: Exception) {}
        boundNet = null
        if (want != null) {
            val ok = try {
                cm.bindProcessToNetwork(want) &&
                    // thử thật: VPN chặn đi vòng thì kết nối ra ngoài sẽ lỗi
                    probeHttp.newCall(Request.Builder().url("https://netbird.hgvm.io.vn/").head().build()).execute().use { true }
            } catch (_: Exception) { false }
            if (ok) boundNet = want else {
                try { cm.bindProcessToNetwork(null) } catch (_: Exception) {}
                bindRefused = want
                return false   // vẫn như cũ (không bám) -> không cần khởi động lại đường hầm
            }
        }
        return true
    }

    private fun unbind() {
        if (boundNet != null) { try { cm.bindProcessToNetwork(null) } catch (_: Exception) {}; boundNet = null }
    }

    /** Đang dùng dữ liệu di động (để bật chế độ tiết kiệm). */
    fun metered(): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val c = cm.getNetworkCapabilities(cm.activeNetwork) ?: return false
        return c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) || !c.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
    }

    /** Chọn đường: ở nhà -> LAN (tắt đường hầm cho đỡ pin), ngoài -> đường hầm. */
    suspend fun route(): State = lock.withLock {
        if (state.value !is State.Ready) state.value = State.Connecting
        val s = if (atHome()) {
            stopTunnel()
            // ở nhà mà Tailscale vẫn bật: bám thẳng Wi-Fi nhà, không để VPN chen vào
            withContext(Dispatchers.IO) { bindTo(if (vpnOn()) homeLan() else null) }
            State.Ready(home, true)
        } else if (!configured) {
            State.Failed("Không thấy máy chủ trong mạng nhà. Máy này chưa được cấp đường hầm – đăng xuất rồi đăng nhập lại.")
        } else try {
            // đổi mạng bám -> khởi động lại đường hầm để socket WireGuard mở trên mạng mới
            if (withContext(Dispatchers.IO) { bindForTunnel() }) stopTunnel()
            connectTunnel(); State.Ready(LOCAL, false)
        } catch (e: Exception) {
            State.Failed(e.message ?: "Không nối được đường hầm")
        }
        if (s is State.Ready) lastBase = s.base
        state.value = s
        s
    }

    /** Mã gia nhập dùng 1 lần: chỉ gửi khi thiết bị chưa đăng ký xong với máy chủ đường hầm. */
    private fun pendingKey() = if (prefs.getBoolean("registered", false)) "" else prefs.getString("setup_key", "") ?: ""

    private fun startTun() {
        Hgvmtun.start(prefs.getString("mgmt", null) ?: "https://netbird.hgvm.io.vn", pendingKey(), deviceName(), dir)
        prefs.edit().putBoolean("registered", true).remove("setup_key").apply()
    }

    private suspend fun connectTunnel(): Unit = withContext(Dispatchers.IO) {
        val t = prefs.getString("target", null) ?: throw Exception("Chưa đăng nhập")
        if (!Hgvmtun.running()) startTun()
        val p = Hgvmtun.forward(t, PORT.toLong()).toInt()
        if (p != PORT) throw Exception("Cổng nội bộ $PORT đang bị app khác dùng")
        // chờ đường hầm thông (lần đầu có thể mất vài giây)
        val until = System.currentTimeMillis() + 45_000
        while (true) {
            val ok = try {
                probeHttp.newCall(Request.Builder().url("$LOCAL/healthz").build()).execute().use { it.code == 200 }
            } catch (_: Exception) { false }
            if (ok) break
            if (System.currentTimeMillis() > until) throw Exception("Đường hầm chưa thông: ${status()}")
            Thread.sleep(800)
        }
    }

    fun tunnelRunning(): Boolean = try { Hgvmtun.running() } catch (_: Exception) { false }

    fun stopTunnel() { try { if (Hgvmtun.running()) Hgvmtun.stop() } catch (_: Exception) {} }

    fun status(): String = try { Hgvmtun.status() } catch (e: Exception) { e.message ?: "" }

    fun forget() {
        stopTunnel(); if (::ctx.isInitialized) unbind()
        try { Hgvmtun.forget(dir) } catch (_: Exception) {}
        prefs.edit().clear().apply()
        if (::ctx.isInitialized) state.value = State.Idle
    }

    class NeedTotp(msg: String) : Exception(msg)

    private val http = OkHttpClient.Builder().connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS).build()

    private fun post(url: String, body: JSONObject): Pair<Int, JSONObject> = try {
        http.newCall(Request.Builder().url(url).header("User-Agent", "HGVM-Phone/${BuildConfig.VERSION_NAME}")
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
        throw Exception("Không kết nối được máy chủ – kiểm tra mạng (${e.message})")
    }

    /**
     * Đăng nhập tài khoản HGVM -> nhận phiên + mã gia nhập đường hầm. Ở nhà cấp ngay; từ Internet phải được quản trị
     * duyệt (Telegram / trang quản trị): onPending(mã) được gọi và app chờ tối đa 15 phút. Trả về token phiên.
     */
    suspend fun enroll(username: String, password: String, totp: String, onPending: (String) -> Unit): String = withContext(Dispatchers.IO) {
        val home = atHome()
        val url = if (home) "${Conn.home}/tv/tunnel/enroll" else ENROLL_URL
        val body = JSONObject().put("client", "app").put("username", username.trim()).put("password", password)
            .put("totp", totp.trim()).put("name", deviceName()).put("model", "${Build.MANUFACTURER} ${Build.MODEL}")
            .put("app_version", BuildConfig.VERSION_NAME)
            .put("device_id", android.provider.Settings.Secure.getString(ctx.contentResolver, android.provider.Settings.Secure.ANDROID_ID) ?: "")
        var (code, j) = post(url, body)
        if (code == 202) {
            val wait = JSONObject().put("request_id", j.optString("request_id")).put("secret", j.optString("secret"))
            withContext(Dispatchers.Main) { onPending(j.optString("code")) }
            while (true) {
                kotlinx.coroutines.delay(4000)
                val (c2, j2) = try { post(url, wait) } catch (e: Exception) {
                    if (e.message?.startsWith("Không kết nối được") == true) continue else throw e
                }
                if (c2 == 200) { j = j2; break }
            }
        }
        prefs.edit().putString("mgmt", j.optString("mgmt")).putString("target", j.optString("target"))
            .putString("kind", "app").putString("setup_key", j.optString("setup_key")).putBoolean("registered", false).commit()
        if (!home) {
            try { lock.withLock { connectTunnel(); state.value = State.Ready(LOCAL, false) } }
            catch (e: Exception) { prefs.edit().clear().apply(); throw Exception("Không nối được đường hầm: ${e.message}") }
        } else {
            // ở nhà: gia nhập đường hầm ngay (nền) để lúc ra ngoài là dùng được, không phải đăng nhập lại
            state.value = State.Ready(Conn.home, true)
            kotlin.concurrent.thread {
                try {
                    startTun()
                    Thread.sleep(8000)
                    if (atHomeNow) stopTunnel()
                } catch (_: Exception) {}
            }
        }
        j.optString("token")
    }
}

/** Gọi dịch vụ HGVM. Token thiết bị gửi bằng Authorization: Bearer cho API, ảnh, playlist, segment, khoá. */
class Api(ctx: Context) {
    private val prefs = ctx.getSharedPreferences("hgvm", Context.MODE_PRIVATE)
    val signedIn = MutableStateFlow(false)
    val base: String get() = Conn.base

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

    var dataSaver: Boolean
        get() = prefs.getBoolean("data_saver", true)
        set(v) { prefs.edit().putBoolean("data_saver", v).apply() }

    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(40, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            val req = chain.request()
            val b = req.newBuilder().header("X-HGVM", "1").header("User-Agent", "HGVM-Phone/${BuildConfig.VERSION_NAME} (Android ${Build.VERSION.RELEASE})")
            val t = token
            if (t != null && Conn.trusted(req.url)) b.header("Authorization", "Bearer $t")
            val resp = chain.proceed(b.build())
            if (resp.code == 401 && t != null && req.url.encodedPath.let { it.startsWith("/api/") || it == "/tv/play" }) {
                token = null // phiên bị xoá trên web / đổi mật khẩu -> về màn đăng nhập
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

    private fun exec(r: Request): JSONObject = try {
        http.newCall(r).execute().use { resp ->
            val body = resp.body?.string() ?: ""
            val j = try { JSONObject(body.ifEmpty { "{}" }) } catch (_: Exception) { JSONObject() }
            if (!resp.isSuccessful) throw HttpError(resp.code, j.optString("error").ifEmpty { "Lỗi máy chủ (HTTP ${resp.code})" }, j)
            j
        }
    } catch (e: java.io.IOException) {
        App.I.netLost()
        throw Exception("Mất kết nối máy chủ – đang nối lại…")
    }

    suspend fun get(path: String): JSONObject = withContext(Dispatchers.IO) { exec(Request.Builder().url(base + path).build()) }

    suspend fun post(path: String, data: JSONObject = JSONObject()): JSONObject = withContext(Dispatchers.IO) {
        exec(Request.Builder().url(base + path).post(data.toString().toRequestBody(JSON)).build())
    }

    suspend fun delete(path: String): JSONObject = withContext(Dispatchers.IO) { exec(Request.Builder().url(base + path).delete().build()) }

    /** POST không ném lỗi; trả về (mã HTTP, JSON) – mã 0 khi mất mạng. */
    fun postCode(path: String, data: JSONObject): Pair<Int, JSONObject> = try {
        http.newCall(Request.Builder().url(base + path).post(data.toString().toRequestBody(JSON)).build()).execute().use { r ->
            val b = r.body?.string() ?: ""
            r.code to (try { JSONObject(b.ifEmpty { "{}" }) } catch (_: Exception) { JSONObject() })
        }
    } catch (_: Exception) { 0 to JSONObject() }

    fun postQuiet(path: String, data: JSONObject) { postCode(path, data) }

    fun reportError(kind: String, message: String, titleId: String?, episodeId: String?, detail: JSONObject? = null, note: String? = null) {
        val d = JSONObject().put("kind", kind).put("message", message.take(500)).put("title_id", titleId).put("episode_id", episodeId)
            .put("note", note).put("detail", (detail ?: JSONObject()).put("app", "phone " + BuildConfig.VERSION_NAME))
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
        return Base64.encodeToString(c.iv + c.doFinal(s.toByteArray()), Base64.NO_WRAP)
    }

    fun decrypt(s: String): String {
        val b = Base64.decode(s, Base64.NO_WRAP)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b, 0, 12))
        return String(c.doFinal(b, 12, b.size - 12))
    }
}
