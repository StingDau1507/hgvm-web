package vn.hgvm.phone

import android.app.Application
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import coil.ImageLoader
import coil.ImageLoaderFactory
import coil.disk.DiskCache
import coil.memory.MemoryCache
import kotlinx.coroutines.Job
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

class App : Application(), ImageLoaderFactory {
    companion object {
        lateinit var I: App
            private set
        val api get() = I.api
    }

    lateinit var api: Api
        private set
    val scope = MainScope()
    private var routeJob: Job? = null
    /** Tăng mỗi lần đổi đường (LAN <-> đường hầm): màn hình tải lại dữ liệu. */
    val routeGen = MutableStateFlow(0)
    /** Số màn hình đang hiện (0 = app ở nền). */
    @Volatile var foreground = 0

    override fun onCreate() {
        super.onCreate()
        I = this
        Conn.init(this)
        api = Api(this)
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityStarted(a: android.app.Activity) { foreground++ }
            override fun onActivityStopped(a: android.app.Activity) { foreground = maxOf(0, foreground - 1) }
            override fun onActivityCreated(a: android.app.Activity, b: android.os.Bundle?) {}
            override fun onActivityResumed(a: android.app.Activity) {}
            override fun onActivityPaused(a: android.app.Activity) {}
            override fun onActivitySaveInstanceState(a: android.app.Activity, b: android.os.Bundle) {}
            override fun onActivityDestroyed(a: android.app.Activity) {}
        })
        if (api.signedIn.value) NotifWorker.schedule(this)
        val cm = getSystemService(ConnectivityManager::class.java)
        try {
            cm.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(n: Network) = reroute(2500)
                override fun onLost(n: Network) = reroute(2500)
                override fun onCapabilitiesChanged(n: Network, c: NetworkCapabilities) {
                    if (c.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) && Conn.state.value !is Conn.State.Ready) reroute(1000)
                }
            })
        } catch (_: Exception) {}
        // mạng thật đổi (Wi-Fi <-> 4G) trong khi VPN khác vẫn là mạng mặc định: chọn lại đường / mạng bám
        try {
            // chỉ mạng thật (yêu cầu mặc định có NOT_VPN): Tailscale tự báo đổi liên tục, không theo dõi nó
            cm.registerNetworkCallback(android.net.NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(n: Network) { if (Conn.vpnOn()) reroute(3000) }
                override fun onLost(n: Network) { if (Conn.vpnOn()) reroute(1500) }
            })
        } catch (_: Exception) {}
    }

    /** Chọn lại đường (mạng vừa đổi / request lỗi mạng). Không chạy chồng. */
    fun reroute(delayMs: Long = 0) {
        if (!api.signedIn.value) return
        routeJob?.cancel()
        routeJob = scope.launch {
            delay(delayMs)
            val before = Conn.state.value
            val now = Conn.route()
            if (now is Conn.State.Ready && now != before) routeGen.value++
        }
    }

    private var lastLost = 0L
    fun netLost() {
        val t = System.currentTimeMillis()
        if (t - lastLost < 5000) return
        lastLost = t
        scope.launch { reroute() }
    }

    override fun newImageLoader(): ImageLoader = ImageLoader.Builder(this)
        .okHttpClient(api.http)
        .crossfade(true)
        .memoryCache { MemoryCache.Builder(this).maxSizePercent(0.2).build() }
        .diskCache { DiskCache.Builder().directory(cacheDir.resolve("img")).maxSizeBytes(200L shl 20).build() }
        .respectCacheHeaders(false)
        .build()
}
