package vn.hgvm.tvproto

import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Gravity
import android.view.KeyEvent
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import androidx.annotation.OptIn
import androidx.appcompat.app.AppCompatActivity
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.ResolvingDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DecoderReuseEvaluation
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.ForwardingAudioSink
import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioManager
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import androidx.media3.ui.PlayerView
import org.json.JSONArray
import org.json.JSONObject
import kotlin.concurrent.thread
import kotlin.random.Random

@OptIn(UnstableApi::class)
class PlayerActivity : AppCompatActivity() {
    private lateinit var playerView: PlayerView
    private lateinit var info: TextView
    private var player: ExoPlayer? = null
    private var sid: String? = null
    private var session: JSONObject? = null
    private val main = Handler(Looper.getMainLooper())
    private val t0 = SystemClock.elapsedRealtime()
    private var firstFrameMs = -1L
    private var rebuffers = 0
    private var dropped = 0
    private var videoDecoder = ""
    private var audioDecoder = ""
    private var videoFormat = ""
    private val errors = JSONArray()
    private var auto = false
    private var autoRunning = false
    private var autoResults = JSONArray()
    // Bù trễ tiếng (ms): dương = lùi đồng hồ phát -> hình chờ tiếng (dùng khi tiếng nghe CHẬM hơn hình, vd. loa Bluetooth)
    private var avOffsetMs = 0L
    private val prefs by lazy { getSharedPreferences("av", Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        playerView = PlayerView(this).apply { keepScreenOn = true }
        root.addView(playerView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        info = TextView(this).apply {
            setTextColor(Color.WHITE); setBackgroundColor(0x99000000.toInt()); setPadding(24, 12, 24, 12); textSize = 14f
        }
        root.addView(info, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.START))
        setContentView(root)
        auto = intent.getBooleanExtra("auto", false)
        val sample = intent.getStringExtra("sample")!!
        val mode = intent.getStringExtra("mode") ?: "auto"
        say("Đang tạo phiên…")
        thread {
            try {
                val s = Api.play(sample, mode)
                runOnUiThread { start(s) }
            } catch (e: Exception) {
                runOnUiThread { say("Lỗi tạo phiên: ${e.message}") }
            }
        }
    }

    private fun say(t: String) { info.text = t }

    private fun start(s: JSONObject) {
        session = s
        sid = s.getString("sid")
        val upstream = OkHttpDataSource.Factory(Api.http)
        // Khoá AES nằm sau URI riêng hgvm-key://<sid> -> đổi thành API có Bearer. Không có URL khoá công khai trong playlist.
        val ds = ResolvingDataSource.Factory(upstream) { spec ->
            if (spec.uri.scheme == "hgvm-key") {
                val id = spec.uri.toString().removePrefix("hgvm-key://").trimEnd('/')
                spec.withUri(Uri.parse("${Api.base}/tv/s/$id/key"))
            } else spec
        }
        val policy = object : DefaultLoadErrorHandlingPolicy(10) {
            override fun getRetryDelayMsFor(info: LoadErrorHandlingPolicy.LoadErrorInfo): Long {
                val e = info.exception
                if (e is HttpDataSource.InvalidResponseCodeException && e.responseCode == 503) return 1000
                return super.getRetryDelayMsFor(info)
            }
        }
        val src = HlsMediaSource.Factory(ds).setLoadErrorHandlingPolicy(policy)
            .createMediaSource(MediaItem.fromUri(Api.base + s.getString("playlist")))
        val lc = DefaultLoadControl.Builder().setBufferDurationsMs(15_000, 50_000, 1_500, 3_000).build()
        avOffsetMs = prefs.getLong("offset_" + audioOut(), 0L)
        val rf = object : DefaultRenderersFactory(this) {
            override fun buildAudioSink(ctx: Context, float: Boolean, params: Boolean): AudioSink? {
                val base = super.buildAudioSink(ctx, float, params) ?: return null
                return object : ForwardingAudioSink(base) {
                    override fun getCurrentPositionUs(sourceEnded: Boolean): Long {
                        val t = super.getCurrentPositionUs(sourceEnded)
                        return if (t == AudioSink.CURRENT_POSITION_NOT_SET) t else t - avOffsetMs * 1000
                    }
                }
            }
        }
        val p = ExoPlayer.Builder(this, rf).setLoadControl(lc).setSeekForwardIncrementMs(10_000).setSeekBackIncrementMs(10_000).build()
        player = p
        playerView.player = p
        p.addListener(object : Player.Listener {
            override fun onPlayerError(error: PlaybackException) {
                errors.put("${error.errorCodeName}: ${error.message} / ${error.cause}")
                say("LỖI: ${error.errorCodeName}\n${error.cause}")
                report("error")
            }
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_BUFFERING && firstFrameMs > 0 && !autoRunning) rebuffers++
                if (state == Player.STATE_ENDED) report("ended")
            }
        })
        p.addAnalyticsListener(object : AnalyticsListener {
            override fun onRenderedFirstFrame(eventTime: AnalyticsListener.EventTime, output: Any, renderTimeMs: Long) {
                if (firstFrameMs < 0) {
                    firstFrameMs = SystemClock.elapsedRealtime() - t0
                    showInfo()
                    if (auto) main.postDelayed({ runAutoTest() }, 3000)
                }
            }
            override fun onVideoDecoderInitialized(e: AnalyticsListener.EventTime, name: String, a: Long, b: Long) { videoDecoder = name; showInfo() }
            override fun onAudioDecoderInitialized(e: AnalyticsListener.EventTime, name: String, a: Long, b: Long) { audioDecoder = name; showInfo() }
            override fun onVideoInputFormatChanged(e: AnalyticsListener.EventTime, f: Format, r: DecoderReuseEvaluation?) {
                videoFormat = "${f.sampleMimeType} ${f.codecs ?: ""} ${f.width}x${f.height}"; showInfo()
            }
            override fun onDroppedVideoFrames(e: AnalyticsListener.EventTime, count: Int, elapsedMs: Long) { dropped += count }
        })
        p.setMediaSource(src)
        p.prepare()
        p.playWhenReady = true
        showInfo()
    }

    private fun showInfo(extra: String = "") {
        val s = session ?: return
        info.text = "${intent.getStringExtra("label")}\n" +
            "chế độ ${s.optString("mode")} · ${s.optInt("segments")} segment · keyframe ${s.optString("kf_source")}\n" +
            "video: $videoFormat · $videoDecoder\naudio: $audioDecoder\n" +
            "khung đầu: ${if (firstFrameMs > 0) "$firstFrameMs ms" else "…"} · rebuffer $rebuffers · rơi khung $dropped\n" +
            "loa: ${audioOut()} · bù trễ tiếng ${if (avOffsetMs >= 0) "+" else ""}$avOffsetMs ms (▲/▼ chỉnh 20 ms)" +
            (if (extra.isNotEmpty()) "\n$extra" else "")
    }

    // ---------- tự kiểm tra: tua ngẫu nhiên + nhảy ±10/30 s, đo thời gian tới khi phát lại ----------
    private fun runAutoTest() {
        val p = player ?: return
        val dur = p.duration
        if (dur <= 0) { main.postDelayed({ runAutoTest() }, 1000); return }
        autoRunning = true
        val plan = mutableListOf<Pair<String, () -> Long>>()
        repeat(20) { plan += "ngẫu nhiên" to { Random.nextLong(30_000, dur - 60_000) } }
        repeat(8) { plan += "+10s" to { p.currentPosition + 10_000 } }
        repeat(4) { plan += "-30s" to { maxOf(0, p.currentPosition - 30_000) } }
        repeat(3) { plan += "+5 phút" to { minOf(dur - 60_000, p.currentPosition + 300_000) } }
        val results = JSONArray()
        autoResults = results
        fun step(i: Int) {
            if (i >= plan.size || isFinishing) { finishAuto(results); return }
            val (kind, target) = plan[i]
            val to = target()
            val start = SystemClock.elapsedRealtime()
            p.seekTo(to)
            fun waitReady() {
                val el = SystemClock.elapsedRealtime() - start
                if (p.playbackState == Player.STATE_READY && p.isPlaying) {
                    // chờ 4 s xem có phát trơn không
                    main.postDelayed({
                        val adv = p.currentPosition - to
                        val ok = adv in 2_500..7_000
                        results.put(JSONObject().put("kind", kind).put("to_s", to / 1000.0).put("ready_ms", el)
                            .put("advanced_ms", adv).put("ok", ok))
                        showInfo("Tự kiểm tra ${i + 1}/${plan.size}: $kind → ${fmt(to)} sẵn sàng ${el} ms, phát ${adv} ms ${if (ok) "✓" else "✗"}")
                        step(i + 1)
                    }, 4000)
                } else if (el > 30_000) {
                    results.put(JSONObject().put("kind", kind).put("to_s", to / 1000.0).put("ready_ms", el).put("ok", false).put("timeout", true))
                    step(i + 1)
                } else main.postDelayed({ waitReady() }, 50)
            }
            waitReady()
        }
        step(0)
    }

    private fun finishAuto(results: JSONArray) {
        autoRunning = false
        val ready = (0 until results.length()).map { results.getJSONObject(it).getLong("ready_ms") }.sorted()
        val fails = (0 until results.length()).count { !results.getJSONObject(it).getBoolean("ok") }
        val summary = "XONG: ${results.length()} lần tua · trung vị ${ready.getOrNull(ready.size / 2)} ms · tối đa ${ready.lastOrNull()} ms · lỗi $fails"
        showInfo(summary)
        report("autotest", JSONObject().put("results", results).put("summary", summary))
    }

    private fun fmt(ms: Long) = "%d:%02d:%02d".format(ms / 3_600_000, ms / 60_000 % 60, ms / 1000 % 60)

    private fun report(kind: String, extra: JSONObject = JSONObject()) {
        val s = session ?: return
        val d = extra.put("sample", intent.getStringExtra("sample")).put("mode", s.optString("mode"))
            .put("sid", sid).put("first_frame_ms", firstFrameMs).put("rebuffers", rebuffers).put("dropped", dropped)
            .put("video_decoder", videoDecoder).put("audio_decoder", audioDecoder).put("video_format", videoFormat)
            .put("errors", errors).put("audio_out", audioOut()).put("av_offset_ms", avOffsetMs).put("position_s", (player?.currentPosition ?: 0) / 1000.0)
        thread { Api.report(kind, d) }
    }

    private fun audioOut(): String {
        val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val outs = am.getDevices(AudioManager.GET_DEVICES_OUTPUTS).map { it.type }
        return when {
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP in outs -> "bluetooth"
            AudioDeviceInfo.TYPE_HDMI_ARC in outs -> "hdmi_arc"
            AudioDeviceInfo.TYPE_HDMI in outs -> "hdmi"
            AudioDeviceInfo.TYPE_USB_HEADSET in outs || AudioDeviceInfo.TYPE_USB_DEVICE in outs -> "usb"
            else -> "loa_trong"
        }
    }

    // ▲/▼ khi thanh điều khiển đang ẩn: chỉnh bù trễ tiếng, lưu theo loại loa
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val up = event.keyCode == KeyEvent.KEYCODE_DPAD_UP; val down = event.keyCode == KeyEvent.KEYCODE_DPAD_DOWN
        if ((up || down) && !playerView.isControllerFullyVisible) {
            if (event.action == KeyEvent.ACTION_DOWN) {
                avOffsetMs = (avOffsetMs + if (up) 20 else -20).coerceIn(-500, 1000)
                prefs.edit().putLong("offset_" + audioOut(), avOffsetMs).apply()
                info.visibility = android.view.View.VISIBLE
                showInfo()
            }
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (keyCode == KeyEvent.KEYCODE_MENU || keyCode == KeyEvent.KEYCODE_INFO) {
            info.visibility = if (info.visibility == android.view.View.VISIBLE) android.view.View.GONE else android.view.View.VISIBLE
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun onStop() {
        super.onStop()
        if (autoRunning) report("autotest_partial", JSONObject().put("results", autoResults)
            .put("summary", "dừng giữa chừng sau ${autoResults.length()} lần tua"))
        else report("stop")
        main.removeCallbacksAndMessages(null)
        player?.release()
        player = null
        sid?.let { id -> thread { Api.stop(id) } }
        finish()
    }
}
