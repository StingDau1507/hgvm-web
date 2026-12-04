package vn.hgvm.tv

import android.app.Activity
import android.app.Application
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.os.Bundle
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Điện thoại điều khiển TV: TV giữ một long-poll tới /tv/remote/poll (chỉ khi app đang mở trên màn hình –
 * Android không cho mở phim từ nền). Lệnh "play" mở trình phát; âm lượng xử lý ngay; lệnh khác gửi cho PlayerActivity.
 */
object Remote {
    val cmds = MutableSharedFlow<JSONObject>(extraBufferCapacity = 16)
    @Volatile var state: JSONObject = JSONObject()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var job: Job? = null
    private var started = 0
    private var stopJob: Job? = null
    private lateinit var app: Context
    private val JSON = "application/json".toMediaType()
    private val http by lazy { App.api.http.newBuilder().readTimeout(40, TimeUnit.SECONDS).build() }

    fun init(a: Application) {
        app = a
        a.registerActivityLifecycleCallbacks(object : Application.ActivityLifecycleCallbacks {
            override fun onActivityStarted(x: Activity) { started++; stopJob?.cancel(); ensure() }
            override fun onActivityStopped(x: Activity) {
                started = maxOf(0, started - 1)
                // chuyển giữa màn chính <-> trình phát: chờ chút rồi mới ngắt
                if (started == 0) { stopJob?.cancel(); stopJob = scope.launch { delay(5000); if (started == 0) { job?.cancel(); job = null } } }
            }
            override fun onActivityCreated(x: Activity, b: Bundle?) {}
            override fun onActivityResumed(x: Activity) {}
            override fun onActivityPaused(x: Activity) {}
            override fun onActivitySaveInstanceState(x: Activity, b: Bundle) {}
            override fun onActivityDestroyed(x: Activity) {}
        })
    }

    private fun ensure() {
        if (job?.isActive == true) return
        job = scope.launch {
            var fail = 0
            while (isActive) {
                if (App.api.token == null) { delay(5000); continue }
                val code = try {
                    val body = JSONObject().put("state", state).put("wait", 25).toString().toRequestBody(JSON)
                    http.newCall(Request.Builder().url(App.api.base + "/tv/remote/poll").post(body).build()).execute().use { r ->
                        if (r.isSuccessful) {
                            val arr = JSONObject(r.body?.string() ?: "{}").optJSONArray("cmds")
                            if (arr != null) for (i in 0 until arr.length()) handle(arr.getJSONObject(i))
                        }
                        r.code
                    }
                } catch (_: Exception) { 0 }
                if (code == 200) fail = 0 else { fail++; delay(minOf(30_000L, 2000L * fail)) }
            }
        }
    }

    /** Báo trạng thái ngay (chạy nền, không ném lỗi). */
    fun push(s: JSONObject) {
        state = s
        scope.launch { App.api.postQuiet("/tv/remote/state", JSONObject().put("state", s)) }
    }

    private suspend fun handle(c: JSONObject) {
        val am = app.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        when (c.optString("cmd")) {
            "vol_up" -> am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_RAISE, AudioManager.FLAG_SHOW_UI)
            "vol_down" -> am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_LOWER, AudioManager.FLAG_SHOW_UI)
            "mute" -> am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_TOGGLE_MUTE, AudioManager.FLAG_SHOW_UI)
            "play" -> withContext(Dispatchers.Main) {
                val start = if (c.has("start") && !c.isNull("start")) c.optDouble("start", -1.0) else -1.0
                app.startActivity(Intent(app, PlayerActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    .putExtra("title_id", c.optString("title_id"))
                    .putExtra("episode_id", c.optString("episode_id").takeIf { it.isNotEmpty() && it != "null" })
                    .putExtra("start", start).putExtra("label", c.optString("label"))
                    .putExtra("from", c.optString("from")))
            }
            else -> cmds.emit(c)
        }
    }
}
