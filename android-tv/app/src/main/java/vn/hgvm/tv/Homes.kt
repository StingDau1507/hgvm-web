package vn.hgvm.tv

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import java.util.concurrent.TimeUnit

/**
 * Máy chủ trong nhà của TV (1.9.0, M2 – giống app điện thoại 0.9.21):
 *  - HOMES theo thứ tự ưu tiên: VIP http://192.168.88.244:8092 (luôn ở máy đầu não) trước, http://192.168.88.243:8092
 *    (home, chuyển tiếp) dự phòng. Thăm dò /healthz CÙNG LÚC, chọn địa chỉ ĐẦU TIÊN THEO THỨ TỰ trả lời 200.
 *  - TV ở mạng IoT (192.168.40.x) chưa có luật router tới .244 -> .244 không trả lời -> tự dùng .243 (như 1.8.4).
 *  - Trước khi thăm dò xong: dùng .243 (địa chỉ 1.8.4, chắc chắn tới được từ mọi mạng trong nhà).
 *  - Lỗi mạng tới một địa chỉ HOMES -> thăm dò lại (tối đa 1 lần / REPROBE_MS).
 *  - Người dùng tự đặt máy chủ khác trong Cài đặt -> dùng đúng địa chỉ đó (không thăm dò).
 */
object Homes {
    val HOMES = listOf("http://192.168.88.244:8092", "http://192.168.88.243:8092")
    const val REPROBE_MS = 20_000L

    /** Địa chỉ trong nhà đang dùng. */
    @Volatile var home: String = HOMES.last()
        private set

    /** Giá trị "server" đã lưu: null / một địa chỉ HOMES / địa chỉ mặc định cũ = TỰ CHỌN; khác = máy chủ người dùng tự đặt. */
    fun isAuto(saved: String?): Boolean {
        val s = saved?.trim()?.trimEnd('/')
        return s.isNullOrEmpty() || s in HOMES || s == BuildConfig.SERVER_URL.trimEnd('/')
    }

    /** Token CHỈ gửi tới đúng các gốc: HOMES + máy chủ đang dùng (đường hầm 127.0.0.1 / máy chủ tự đặt). So scheme + host + cổng. */
    fun trusted(u: HttpUrl, base: String): Boolean =
        (HOMES + base).mapNotNull { it.toHttpUrlOrNull() }.any { it.scheme == u.scheme && it.host == u.host && it.port == u.port }

    /** u thuộc một địa chỉ HOMES (để biết lỗi mạng có cần thăm dò lại không). */
    fun isHome(u: HttpUrl): Boolean =
        HOMES.mapNotNull { it.toHttpUrlOrNull() }.any { it.scheme == u.scheme && it.host == u.host && it.port == u.port }

    private val probeClient = OkHttpClient.Builder().connectTimeout(2, TimeUnit.SECONDS).readTimeout(3, TimeUnit.SECONDS)
        .callTimeout(4, TimeUnit.SECONDS).build()

    /** Thăm dò MỌI địa chỉ cùng lúc; trả địa chỉ đầu tiên THEO THỨ TỰ HOMES trả lời 200 (null = không cái nào). */
    suspend fun pick(): String? = coroutineScope {
        val probes = HOMES.map { h ->
            async(Dispatchers.IO) {
                try { probeClient.newCall(Request.Builder().url("$h/healthz").build()).execute().use { it.code == 200 } } catch (_: Exception) { false }
            }
        }
        HOMES.indices.firstOrNull { probes[it].await() }?.let { HOMES[it] }
    }

    /** Thăm dò rồi đổi địa chỉ; không cái nào trả lời -> giữ địa chỉ cũ. */
    suspend fun refresh(): String {
        pick()?.let { home = it }
        lastProbe = android.os.SystemClock.elapsedRealtime()
        return home
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    @Volatile private var lastProbe = 0L

    /** Gọi khi gặp lỗi mạng tới một địa chỉ trong nhà: thăm dò lại ở nền (giới hạn tần suất). */
    fun kick() {
        val now = android.os.SystemClock.elapsedRealtime()
        if (now - lastProbe < REPROBE_MS) return
        lastProbe = now
        scope.launch { refresh() }
    }
}
