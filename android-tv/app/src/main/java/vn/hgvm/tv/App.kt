package vn.hgvm.tv

import android.app.Application
import coil.ImageLoader
import coil.ImageLoaderFactory
import coil.disk.DiskCache
import coil.memory.MemoryCache
import kotlinx.coroutines.launch

class App : Application(), ImageLoaderFactory {
    companion object {
        lateinit var I: App
            private set
        val api get() = I.api
    }

    lateinit var api: Api
        private set

    override fun onCreate() {
        super.onCreate()
        I = this
        Tunnel.init(this)
        api = Api(this)
        Remote.init(this)
        // TV ở ngoài mạng nhà: nối đường hầm ngay khi mở app (màn hình chính chờ tới khi xong)
        if (Tunnel.configured) kotlinx.coroutines.MainScope().launch { Tunnel.connect() }
        // ở nhà (1.9.0): thăm dò .244 / .243 ngay khi mở app; trước khi xong dùng .243 như 1.8.4
        else if (api.autoHome) kotlinx.coroutines.MainScope().launch { Homes.refresh() }
    }

    // Ảnh /img/... cần Bearer -> Coil dùng chung OkHttpClient của Api
    override fun newImageLoader(): ImageLoader = ImageLoader.Builder(this)
        .okHttpClient(api.http)
        .crossfade(true)
        .memoryCache { MemoryCache.Builder(this).maxSizePercent(0.2).build() }
        .diskCache { DiskCache.Builder().directory(cacheDir.resolve("img")).maxSizeBytes(150L shl 20).build() }
        .respectCacheHeaders(false)
        .build()
}
