package vn.hgvm.phone

import android.app.PictureInPictureParams
import android.content.Context
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Looper
import android.util.Rational
import android.view.GestureDetector
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.annotation.OptIn
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.ResolvingDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.text.TextOutput
import androidx.media3.exoplayer.text.TextRenderer
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.DefaultTimeBar
import androidx.media3.ui.PlayerView
import androidx.media3.ui.TimeBar
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Trình phát cho điện thoại: HLS + AES-128 từ dịch vụ HGVM (giống app TV).
 * Chạm 2 lần bên trái/phải: lùi/tới 10 giây; vuốt dọc bên phải: âm lượng, bên trái: độ sáng;
 * ⚙ âm thanh/phụ đề/báo lỗi; ⧉ xem nổi (PiP) – thoát ra màn chính khi đang phát cũng tự xem nổi.
 * Rê thanh tua: hiện ảnh xem trước.
 */
@OptIn(UnstableApi::class)
class PlayerActivity : AppCompatActivity() {
    private lateinit var playerView: PlayerView
    private lateinit var toast: TextView
    private lateinit var titleView: TextView
    private lateinit var thumb: ImageView
    private lateinit var thumbTime: TextView
    private lateinit var thumbBox: LinearLayout
    private var player: ExoPlayer? = null
    private var sess: JSONObject? = null
    private var sid: String? = null
    private var titleId = ""
    private var ytId: String? = null   // phát thẳng từ YouTube (chưa lưu trong thư viện)
    private lateinit var queueBtn: TextView
    private fun ytMode() = ytId != null || YtQueue.matches(titleId, null)
    private fun hasQueue() = ytMode() && YtQueue.items.size > 1
    private var episodeId: String? = null
    private var label = ""
    // bảng "Video khác" (ảnh thu nhỏ, kéo ngang) – như app TV
    private val panelOpen = androidx.compose.runtime.mutableStateOf(false)
    private val queueVer = androidx.compose.runtime.mutableIntStateOf(0)
    private val panelBack = object : androidx.activity.OnBackPressedCallback(false) { override fun handleOnBackPressed() = closePanel() }
    private var stereoOnly = false
    private var audioRetry = false
    private var genericRetry = 0
    private var progressJob: Job? = null
    private var prefAudioLang: String? = null
    private var audioIdx: Int? = null
    private var episodeIdOfAudio: String? = null
    private var subsOn: Boolean? = null
    private var kicked = false
    private var trick: JSONObject? = null
    private var sprite: Bitmap? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        if (Build.VERSION.SDK_INT >= 28) window.attributes.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
        immersive()
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        playerView = PlayerView(this).apply {
            setShowSubtitleButton(false)
            setShowNextButton(false); setShowPreviousButton(false)
            controllerShowTimeoutMs = 3500
            resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
        }
        root.addView(playerView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        // thanh trên: quay lại · tên phim · ⧉ · ⚙ (hiện/ẩn cùng thanh điều khiển)
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL; setPadding(dp(8), dp(8), dp(8), dp(8))
            setBackgroundColor(0x66000000)
        }
        fun btn(icon: Int, desc: String, f: () -> Unit) = ImageButton(this).apply {
            setImageResource(icon); setColorFilter(Color.WHITE); background = null; contentDescription = desc
            setPadding(dp(10), dp(10), dp(10), dp(10)); setOnClickListener { f() }
        }
        bar.addView(btn(androidx.appcompat.R.drawable.abc_ic_ab_back_material, "Quay lại") { finish() })
        titleView = TextView(this).apply { setTextColor(Color.WHITE); textSize = 16f; maxLines = 1; ellipsize = android.text.TextUtils.TruncateAt.END }
        bar.addView(titleView, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        queueBtn = TextView(this).apply {
            text = "☰ Tiếp theo"; setTextColor(Color.WHITE); textSize = 14f; setPadding(dp(10), dp(10), dp(10), dp(10))
            visibility = View.GONE; setOnClickListener { openPanel() }
        }
        bar.addView(queueBtn)
        if (Build.VERSION.SDK_INT >= 26) bar.addView(btn(R.drawable.ic_pip, "Xem nổi") { pip() })
        bar.addView(btn(R.drawable.ic_subs, "Âm thanh, phụ đề") { trackDialog() })
        root.addView(bar, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP))
        playerView.setControllerVisibilityListener(PlayerView.ControllerVisibilityListener { v -> bar.visibility = v })
        // ảnh xem trước khi tua
        thumbBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER_HORIZONTAL; visibility = View.GONE
            setBackgroundColor(0xDD000000.toInt()); setPadding(dp(3), dp(3), dp(3), dp(3))
        }
        thumb = ImageView(this).apply { scaleType = ImageView.ScaleType.FIT_XY }
        thumbBox.addView(thumb, LinearLayout.LayoutParams(dp(192), dp(108)))
        thumbTime = TextView(this).apply { setTextColor(Color.WHITE); textSize = 13f; gravity = Gravity.CENTER }
        thumbBox.addView(thumbTime)
        root.addView(thumbBox, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            Gravity.BOTTOM or Gravity.START).apply { bottomMargin = dp(90) })
        toast = TextView(this).apply {
            setTextColor(Color.WHITE); setBackgroundColor(0xAA000000.toInt()); setPadding(dp(16), dp(8), dp(16), dp(8)); textSize = 15f
            visibility = View.GONE; gravity = Gravity.CENTER
        }
        root.addView(toast, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER))
        root.addView(androidx.compose.ui.platform.ComposeView(this).apply {
            setContent {
                queueVer.intValue
                if (panelOpen.value && YtQueue.items.isNotEmpty())
                    UpNextPanel(YtQueue.items, YtQueue.index, YtQueue.label, { i -> closePanel(); if (i != YtQueue.index) playIndex(i) }, { closePanel() })
            }
        }, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        onBackPressedDispatcher.addCallback(this, panelBack)
        setContentView(root)
        setupGestures()
        setupScrubPreview()
        androidx.core.content.ContextCompat.registerReceiver(this, pipRx, android.content.IntentFilter(PIP_ACTION),
            androidx.core.content.ContextCompat.RECEIVER_NOT_EXPORTED)
        if (intent.getBooleanExtra("resume", false)) {   // mở lại từ thanh "Đang phát": lấy trình phát dịch vụ đang giữ
            val d = PlaybackService.adopt()
            if (d != null) adoptPlayer(d) else finish()
            return
        }
        startFromIntent()
    }

    /** Lấy lại trình phát mà dịch vụ nền đang giữ (màn hình phát trước đã bị hệ thống huỷ). */
    private fun adoptPlayer(d: PlaybackService.Detached) {
        val q = YtQueue.items.getOrNull(YtQueue.index)
        if (q != null) {
            label = q.title
            if (q.lib != null) { titleId = q.lib; ytId = null } else { ytId = q.yt; titleId = "" }
            intent.putExtra("label", q.title).putExtra("channel", q.channel ?: "")
        }
        sess = d.sess; sid = d.sid
        player = d.player
        playerView.player = d.player
        d.player.addListener(actListener)
        val ep = d.sess?.optJSONObject("episode")
        val name = d.sess?.optJSONObject("title")?.optString("name")?.ifEmpty { null } ?: label
        titleView.text = if (ep != null) "$name · Tập ${ep.optInt("episode")}" else name
        updateQueueBtn()
        PlaybackService.attach(this, d.player, bgHost)
        progressJob?.cancel()
        progressJob = lifecycleScope.launch { while (isActive) { delay(10_000); sendProgress() } }
        trick = null; sprite = null
        updatePip()
    }

    // ---------- nút trong cửa sổ nổi: 🎧 nghe nền (ẩn cửa sổ) · ⏯ · ⏭ ----------
    private val PIP_ACTION = "vn.hgvm.phone.PIP"
    private val pipRx = object : android.content.BroadcastReceiver() {
        override fun onReceive(c: Context, i: android.content.Intent) {
            when (i.getIntExtra("a", 0)) {
                1 -> goBackground()   // ẩn cửa sổ nổi, nhạc vẫn phát; điều khiển trên thanh thông báo
                2 -> player?.let { if (it.isPlaying) it.pause() else { if (it.playbackState == Player.STATE_ENDED) it.seekTo(0); it.play() } }
                3 -> if (bgHost.hasNext()) bgHost.next()
            }
        }
    }

    private var handedOff = false

    /** 🎧: giao trình phát cho dịch vụ nền rồi đóng cửa sổ (giống YouTube). */
    private fun goBackground() {
        android.util.Log.i("HgvmBg", "🎧 nghe nền")
        val p = player ?: return
        progressJob?.cancel()
        p.removeListener(actListener)
        playerView.player = null
        if (!PlaybackService.detach(p, sid, sess)) { p.addListener(actListener); playerView.player = p; return }
        player = null
        handedOff = true
        finishAndRemoveTask()
    }

    private fun pipAction(code: Int, icon: Int, title: String): android.app.RemoteAction? {
        if (Build.VERSION.SDK_INT < 26) return null
        val pi = android.app.PendingIntent.getBroadcast(this, code,
            android.content.Intent(PIP_ACTION).setPackage(packageName).putExtra("a", code),
            android.app.PendingIntent.FLAG_IMMUTABLE or android.app.PendingIntent.FLAG_UPDATE_CURRENT)
        return android.app.RemoteAction(android.graphics.drawable.Icon.createWithResource(this, icon), title, title, pi)
    }

    /** Mở theo intent (lần đầu, hoặc khi đang phát nền mà chọn video khác từ app). */
    private fun startFromIntent() {
        titleId = intent.getStringExtra("title_id") ?: ""
        ytId = intent.getStringExtra("yt")?.ifEmpty { null }
        if (!YtQueue.matches(titleId, ytId)) { YtQueue.clear(); lifecycleScope.launch { autoQueue() } }
        updateQueueBtn()
        episodeId = intent.getStringExtra("episode_id")
        label = intent.getStringExtra("label") ?: ""
        val start = intent.getDoubleExtra("start", -1.0)
        open(episodeId, if (start >= 0) start else null)
    }

    override fun onNewIntent(i: android.content.Intent) {
        super.onNewIntent(i)
        if (i.getBooleanExtra("resume", false)) return   // bấm vào thông báo phát nền: quay lại đúng chỗ đang phát
        setIntent(i)
        releasePlayer(sendStop = true)
        sid = null; sess = null
        startFromIntent()
    }

    /** Nút ⏮ ⏭ trên thông báo / màn hình khoá = bài trước / sau trong hàng "Tiếp theo". */
    private val bgHost = object : PlaybackService.Host {
        override fun hasPrev() = hasQueue() && YtQueue.index > 0
        override fun hasNext() = hasQueue() && YtQueue.index + 1 < YtQueue.items.size
        override fun prev() { playIndex(YtQueue.index - 1) }
        override fun next() { playIndex(YtQueue.index + 1) }
        override fun close() { finish() }
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun immersive() {
        WindowInsetsControllerCompat(window, window.decorView).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
    }

    private var toastJob: Job? = null
    private fun say(t: String, ms: Long = 2500) {
        toast.text = t; toast.visibility = View.VISIBLE
        toastJob?.cancel()
        if (ms > 0) toastJob = lifecycleScope.launch { delay(ms); toast.visibility = View.GONE }
    }

    // ---------- cử chỉ ----------
    private fun setupGestures() {
        val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        var mode = 0 // 0 chưa rõ, 1 âm lượng, 2 độ sáng
        var startVal = 0f
        val gd = GestureDetector(this, object : GestureDetector.SimpleOnGestureListener() {
            override fun onDown(e: MotionEvent): Boolean { mode = 0; return true }
            override fun onSingleTapConfirmed(e: MotionEvent): Boolean {
                if (playerView.isControllerFullyVisible) playerView.hideController() else playerView.showController(); return true
            }
            override fun onDoubleTap(e: MotionEvent): Boolean {
                val p = player ?: return true
                val w = playerView.width
                when {
                    e.x < w * 0.4f -> { p.seekBack(); say("−10 giây  ·  ${fmtTime(p.currentPosition / 1000.0)}", 900) }
                    e.x > w * 0.6f -> { p.seekForward(); say("+10 giây  ·  ${fmtTime(p.currentPosition / 1000.0)}", 900) }
                    else -> { if (p.isPlaying) p.pause() else p.play() }
                }
                return true
            }
            override fun onScroll(e1: MotionEvent?, e2: MotionEvent, dx: Float, dy: Float): Boolean {
                val s = e1 ?: return false
                val total = s.y - e2.y
                if (mode == 0) {
                    if (kotlin.math.abs(total) < dp(16)) return false
                    if (kotlin.math.abs(e2.x - s.x) > kotlin.math.abs(total)) return false
                    mode = if (s.x > playerView.width / 2) 1 else 2
                    startVal = if (mode == 1) am.getStreamVolume(AudioManager.STREAM_MUSIC).toFloat() / am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
                    else window.attributes.screenBrightness.let { if (it < 0) 0.5f else it }
                }
                val v = (startVal + total / (playerView.height * 0.8f)).coerceIn(0f, 1f)
                if (mode == 1) {
                    am.setStreamVolume(AudioManager.STREAM_MUSIC, (v * am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)).toInt(), 0)
                    say("🔊 ${(v * 100).toInt()}%", 700)
                } else {
                    window.attributes = window.attributes.apply { screenBrightness = v.coerceAtLeast(0.02f) }
                    say("☀ ${(v * 100).toInt()}%", 700)
                }
                return true
            }
        })
        playerView.setOnTouchListener { _, ev -> gd.onTouchEvent(ev); true }
    }

    private fun setupScrubPreview() {
        val tb = playerView.findViewById<DefaultTimeBar>(androidx.media3.ui.R.id.exo_progress) ?: return
        tb.addListener(object : TimeBar.OnScrubListener {
            override fun onScrubStart(timeBar: TimeBar, position: Long) = showThumb(tb, position)
            override fun onScrubMove(timeBar: TimeBar, position: Long) = showThumb(tb, position)
            override fun onScrubStop(timeBar: TimeBar, position: Long, canceled: Boolean) { thumbBox.visibility = View.GONE }
        })
    }

    private fun showThumb(tb: View, posMs: Long) {
        val t = posMs / 1000.0
        thumbTime.text = fmtTime(t)
        val m = trick; val bmp = sprite
        if (m != null && bmp != null) {
            val iv = m.optDouble("interval", 10.0); val n = m.optInt("count"); val cols = m.optInt("cols", 10)
            val w = m.optInt("w"); val h = m.optInt("h")
            val i = ((t - m.optDouble("offset", 0.0) + iv / 2) / iv).toInt().coerceIn(0, n - 1)
            try { thumb.setImageBitmap(Bitmap.createBitmap(bmp, (i % cols) * w, (i / cols) * h, w, h)) } catch (_: Exception) {}
            thumb.visibility = View.VISIBLE
        } else thumb.visibility = View.GONE
        thumbBox.visibility = View.VISIBLE
        thumbBox.post {
            val dur = player?.duration?.takeIf { it > 0 } ?: return@post
            val loc = IntArray(2); tb.getLocationInWindow(loc)
            val x = loc[0] + tb.width * (posMs.toFloat() / dur) - thumbBox.width / 2f
            thumbBox.translationX = x.coerceIn(dp(4).toFloat(), (playerView.width - thumbBox.width - dp(4)).toFloat())
        }
    }

    private fun loadTrick(s: String) {
        trick = null; sprite = null
        lifecycleScope.launch {
            delay(5000)
            repeat(40) {
                if (sid != s) return@launch
                val (code, j) = withContext(Dispatchers.IO) {
                    try {
                        App.api.http.newCall(Request.Builder().url("${App.api.base}/tv/s/$s/trick").build()).execute().use { r ->
                            r.code to JSONObject(r.body?.string()?.ifEmpty { "{}" } ?: "{}")
                        }
                    } catch (_: Exception) { 0 to JSONObject() }
                }
                if (code == 202) { delay(10_000); return@repeat }
                if (code != 200 || j.optBoolean("none")) return@launch
                val bmp = withContext(Dispatchers.IO) {
                    try {
                        App.api.http.newCall(Request.Builder().url("${App.api.base}/tv/s/$s/trick.jpg").build()).execute().use { r ->
                            if (r.isSuccessful) r.body?.byteStream()?.use { BitmapFactory.decodeStream(it) } else null
                        }
                    } catch (_: Exception) { null }
                }
                if (bmp != null && sid == s) { trick = j; sprite = bmp }
                return@launch
            }
        }
    }

    // ---------- mở phim ----------
    private fun caps(): JSONObject {
        val c = Caps.probe(this)
        if (App.api.dataSaver && !Conn.atHomeNow && Conn.metered()) c.put("maxh", 720) // 4G: tối đa 720p
        return c
    }

    private fun open(ep: String?, start: Double?) {
        episodeId = ep
        say(if (ytId != null) "Đang lấy video từ YouTube…" else "Đang mở phim…", 0)
        lifecycleScope.launch {
            try {
                val yt = ytId
                if (yt != null) {
                    val body = JSONObject().put("yt", yt).put("caps", caps())
                        .put("title", intent.getStringExtra("label") ?: "").put("channel", intent.getStringExtra("channel") ?: "")
                    val s = App.api.post("/tv/play", body)
                    val lib = s.optString("library")
                    if (lib.isNotEmpty()) { ytId = null; titleId = lib; open(null, null); return@launch } // đã lưu -> bản thư viện
                    setup(s, start ?: 0.0)
                    return@launch
                }
                val body = JSONObject().put("title_id", titleId).put("episode_id", ep).put("caps", caps()).put("stereo_only", stereoOnly)
                if (ep == episodeIdOfAudio) audioIdx?.let { body.put("audio", it) }
                prefAudioLang?.let { body.put("audio_lang", it) }
                start?.let { body.put("start", it) }   // máy chủ bắt đầu cắt ĐÚNG vị trí app sẽ phát (trước: lệch -> chạy lại ffmpeg)
                val s = App.api.post("/tv/play", body)
                setup(s, start ?: s.optDouble("resume", 0.0))
            } catch (e: HttpError) {
                if (e.code == 429 && e.body.optString("code") == "stream_limit" && e.body.optJSONArray("streams").objs().isNotEmpty()) {
                    toast.visibility = View.GONE
                    limitDialog(e.body, ep, start)
                } else say("Không mở được phim: ${e.message}", 0)
            } catch (e: Exception) {
                say("Không mở được phim: ${e.message}", 0)
                App.api.reportError("play", "Không mở được phim (điện thoại): ${e.javaClass.simpleName}: ${e.message}", titleId, ep)
            }
        }
    }

    private fun setup(s: JSONObject, startSec: Double) {
        releasePlayer(sendStop = true)
        sess = s
        val newSid = s.getString("sid")
        sid = newSid
        val p = PlayerFactory.build(this, s, startSec, subsOn, prefAudioLang, metaFor(s), ytMode())
        player = p
        playerView.player = p
        p.addListener(actListener)
        if (ytMode()) PlaybackService.attach(this, p, bgHost)   // nhạc/YouTube: thông báo + phát nền
        val ep = s.optJSONObject("episode")
        val name = s.optJSONObject("title")?.optString("name")?.ifEmpty { null } ?: label
        titleView.text = if (ep != null) "$name · Tập ${ep.optInt("episode")}" else name
        if (s.optString("reason").contains("Hạ chất lượng")) say("Đang dùng 4G – xem bản tiết kiệm dữ liệu", 3000)
        progressJob?.cancel()
        progressJob = lifecycleScope.launch { while (isActive) { delay(10_000); sendProgress() } }
        if (s.str("yt") == null) loadTrick(newSid) else { trick = null; sprite = null }   // video YouTube: không có ảnh tua
        updatePip()
    }

    private val actListener = object : Player.Listener {
        override fun onPlayerError(error: PlaybackException) = handleError(error)
        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_READY) { if (toast.text.startsWith("Đang mở") || toast.text.startsWith("Đang lấy")) toast.visibility = View.GONE; genericRetry = 0 }
            if (state == Player.STATE_ENDED) onEnded()
        }
        override fun onIsPlayingChanged(isPlaying: Boolean) { if (!isPlaying) sendProgress(); updatePip() }
    }

    /** Tên bài / kênh / ảnh cho thông báo và màn hình khoá. */
    private fun metaFor(s: JSONObject): androidx.media3.common.MediaMetadata {
        val ep = s.optJSONObject("episode")
        val name = s.optJSONObject("title")?.optString("name")?.ifEmpty { null } ?: label
        val qi = if (ytMode()) YtQueue.items.getOrNull(YtQueue.index) else null
        val artist = qi?.channel ?: intent.getStringExtra("channel")?.ifEmpty { null }
            ?: YtQueue.label.removePrefix("Kênh ").ifEmpty { null }.takeIf { qi != null } ?: "HGVM Phim"
        val t = qi?.thumb ?: s.optJSONObject("title")?.str("backdrop")
        return androidx.media3.common.MediaMetadata.Builder()
            .setTitle(if (ep != null) "$name · Tập ${ep.optInt("episode")}" else name).setArtist(artist)
            .apply { t?.let { setArtworkUri(Uri.parse(if (it.startsWith("/")) App.api.base + it else it)) } }
            .build()
    }

    private fun sendProgress() {
        val id = sid ?: return
        val p = player ?: return
        val d = JSONObject().put("pos", p.currentPosition / 1000.0).put("paused", !p.isPlaying)
        thread {
            val (code, body) = App.api.postCode("/tv/s/$id/progress", d)
            if (code == 410) runOnUiThread { onKicked(body.optString("error")) }
        }
    }

    // ---------- giới hạn số thiết bị ----------
    private fun limitDialog(body: JSONObject, ep: String?, start: Double?) {
        val streams = body.optJSONArray("streams").objs()
        val limit = body.optInt("limit", streams.size)
        val labels = streams.map { x ->
            val epL = if (x.has("season") && !x.isNull("season")) " · S%02dE%02d".format(x.optInt("season"), x.optInt("episode")) else ""
            "${x.optString("device").ifEmpty { "Thiết bị khác" }}\n   ${x.optString("title_vi")}$epL"
        }
        AlertDialog.Builder(this, androidx.appcompat.R.style.Theme_AppCompat_Dialog_Alert)
            .setTitle("Đang xem trên ${streams.size}/$limit thiết bị – chọn thiết bị cần thoát")
            .setItems(labels.toTypedArray()) { _, which -> stopOther(streams[which].optInt("id"), ep, start) }
            .setNegativeButton("Quay lại") { _, _ -> finish() }
            .setOnCancelListener { finish() }
            .show()
    }

    private fun stopOther(playId: Int, ep: String?, start: Double?) {
        say("Đang thoát thiết bị kia…", 0)
        lifecycleScope.launch {
            try { App.api.post("/tv/streams/$playId/stop") } catch (e: HttpError) {
                if (e.code != 404) { say("Không thoát được: ${e.message}", 0); return@launch }
            } catch (e: Exception) { say("Không thoát được: ${e.message}", 0); return@launch }
            delay(800)
            open(ep, start)
        }
    }

    private fun onKicked(msg: String?) {
        if (kicked) return
        kicked = true
        releasePlayer(sendStop = false)
        sid = null
        if (isFinishing) return
        AlertDialog.Builder(this, androidx.appcompat.R.style.Theme_AppCompat_Dialog_Alert)
            .setTitle("Đã dừng xem")
            .setMessage(msg?.ifEmpty { null } ?: "Phim đã dừng vì tài khoản của bạn vừa mở phim trên thiết bị khác.")
            .setPositiveButton("OK") { _, _ -> finish() }
            .setOnCancelListener { finish() }
            .show()
    }

    private fun httpCode(e: Throwable?): Int {
        var c = e
        while (c != null) { if (c is HttpDataSource.InvalidResponseCodeException) return c.responseCode; c = c.cause }
        return 0
    }

    private val reasons = arrayOf("Không phát được / đứng hình", "Hình giật, lag, mờ", "Không có tiếng / tiếng lệch hình",
        "Phụ đề sai, lệch hoặc thiếu", "Sai phim / sai tập", "Thuyết minh, lồng tiếng có vấn đề", "Khác")

    private fun reportDialog() {
        val pos = (player?.currentPosition ?: 0) / 1000.0
        AlertDialog.Builder(this, androidx.appcompat.R.style.Theme_AppCompat_Dialog_Alert)
            .setTitle("Báo lỗi phim này cho quản trị")
            .setItems(reasons) { _, which ->
                val s = sess
                val detail = JSONObject().put("pos", pos.toInt()).put("mode", s?.optString("mode")).put("reason", s?.optString("reason"))
                    .put("audio", s?.optString("audio_desc")).put("subs_on", subsOn).put("client", "phone")
                App.api.reportError("report", reasons[which], titleId, episodeId, detail, "${reasons[which]} (phút ${(pos / 60).toInt()})")
                say("Đã gửi báo lỗi. Cảm ơn bạn!", 3000)
            }
            .setNegativeButton("Huỷ") { d, _ -> d.dismiss() }
            .show()
    }

    private fun handleError(e: PlaybackException) {
        if (kicked) return
        if (httpCode(e) == 410) {
            thread {
                val (_, body) = App.api.postCode("/tv/s/${sid ?: "x"}/progress", JSONObject().put("pos", 0))
                runOnUiThread { onKicked(body.optString("error")) }
            }
            return
        }
        val pos = (player?.currentPosition ?: 0) / 1000.0
        val audioErr = e.errorCode in listOf(PlaybackException.ERROR_CODE_AUDIO_TRACK_INIT_FAILED, PlaybackException.ERROR_CODE_AUDIO_TRACK_WRITE_FAILED) ||
            (e.errorCode == PlaybackException.ERROR_CODE_DECODER_INIT_FAILED && (e.cause?.message ?: "").contains("audio"))
        when {
            audioErr && !audioRetry -> { audioRetry = true; stereoOnly = true; say("Chuyển âm thanh sang stereo…", 3000); open(episodeId, pos) }
            genericRetry < 3 -> {
                genericRetry++
                say("Mạng chập chờn, đang nối lại…", 3000)
                lifecycleScope.launch {
                    if (genericRetry > 1) { Conn.route(); delay(500) } // đổi Wi-Fi <-> 4G: chọn lại đường rồi mở phiên mới
                    open(episodeId, pos)
                }
            }
            else -> {
                say("Lỗi phát: ${e.errorCodeName}\n(đã tự gửi lỗi cho quản trị)", 0)
                App.api.reportError("play", "Lỗi phát (điện thoại): ${e.errorCodeName} ${e.cause?.message ?: ""}".trim(), titleId, episodeId,
                    JSONObject().put("pos", pos.toInt()).put("mode", sess?.optString("mode")).put("http", httpCode(e))
                        .put("stack", e.stackTraceToString().take(1500)))
            }
        }
    }

    private fun onEnded() {
        sendProgress()
        if (hasQueue() && YtQueue.index + 1 < YtQueue.items.size) {   // YouTube: tự phát video tiếp theo
            say("Tiếp theo: ${YtQueue.items[YtQueue.index + 1].title}", 3000)
            playIndex(YtQueue.index + 1)
            return
        }
        val next = sess?.optJSONObject("next")
        if (next != null) { say("Tập tiếp theo: Tập ${next.optInt("episode")}", 3000); open(next.optString("id"), 0.0) } else finish()
    }

    // ---------- hàng chờ YouTube ----------
    private fun updateQueueBtn() { queueBtn.visibility = if (hasQueue()) View.VISIBLE else View.GONE; queueVer.intValue++; updatePip() }

    /** Video YouTube mở từ chỗ khác (trang chủ…): hàng chờ = video đã tải + toàn bộ video của cùng kênh. */
    private suspend fun autoQueue() {
        try {
            var ch = intent.getStringExtra("channel").orEmpty()
            val tid = titleId
            if (ytId == null) {
                if (tid.isEmpty()) return
                val d = App.api.get("/api/titles/$tid")
                if (d.str("yt") == null) return          // phim thường: không có hàng chờ
                ch = d.str("channel") ?: return
            }
            if (ch.isEmpty()) return
            val enc = java.net.URLEncoder.encode(ch, "UTF-8")
            val saved = cards(App.api.get("/api/search?yt=1&channel=$enc").optJSONArray("items"))
            val vids = try { App.api.get("/api/yt/channel?channel=$enc").optJSONArray("items").objs() } catch (e: Exception) { emptyList() }
            YtQueue.cards(saved, 0, "Kênh $ch", vids)
            var i = YtQueue.items.indexOfFirst { (tid.isNotEmpty() && it.lib == tid) || (ytId != null && it.yt == ytId) }
            if (i < 0) {
                YtQueue.set(listOf(QItem(tid.ifEmpty { null }, ytId, intent.getStringExtra("label").orEmpty(), ch, null)) + YtQueue.items, 0, "Kênh $ch")
                i = 0
            }
            YtQueue.index = i
            updateQueueBtn()
            val s0 = sess
            player?.let { if (ytMode()) {
                if (s0 != null && it.mediaItemCount > 0) it.replaceMediaItem(0, it.getMediaItemAt(0).buildUpon().setMediaMetadata(metaFor(s0)).build())
                it.setWakeMode(C.WAKE_MODE_NETWORK); PlaybackService.attach(this, it, bgHost) } }
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
    }

    private fun playIndex(i: Int) {
        val q = YtQueue.items.getOrNull(i) ?: return
        YtQueue.index = i
        releasePlayer(sendStop = true)
        sid = null
        intent.putExtra("label", q.title).putExtra("channel", q.channel ?: "")
        label = q.title
        if (q.lib != null) { ytId = null; titleId = q.lib } else { ytId = q.yt; titleId = "" }
        updateQueueBtn()
        open(null, if (q.lib != null) null else 0.0)
    }

    private fun openPanel() {
        if (YtQueue.items.isEmpty()) return
        queueVer.intValue++
        playerView.hideController()
        panelOpen.value = true
        panelBack.isEnabled = true
    }

    private fun closePanel() {
        panelOpen.value = false
        panelBack.isEnabled = false
    }


    // ---------- âm thanh / phụ đề ----------
    private fun trackDialog() {
        val p = player ?: return
        val s = sess ?: return
        val audio = s.optJSONArray("audio").objs()
        val subs = s.optJSONArray("subs").objs()
        val tGroups = p.currentTracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
        val labels = mutableListOf<String>()
        val actions = mutableListOf<() -> Unit>()
        audio.forEachIndexed { n, a ->
            labels += (if (n == 0) "✓ " else "    ") + "Âm thanh: " + a.optString("label")
            actions += { if (n != 0) switchAudio(a) }
        }
        val textOn = tGroups.any { it.isSelected }
        labels += (if (!textOn) "✓ " else "    ") + "Phụ đề: Tắt"
        actions += { p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true).build(); subsOn = false }
        subs.forEach { x ->
            val g = tGroups.firstOrNull { it.mediaTrackGroup.getFormat(0).label == x.optString("label") }
            labels += (if (g?.isSelected == true) "✓ " else "    ") + "Phụ đề: " + x.optString("label")
            actions += {
                if (g != null) {
                    p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false)
                        .setOverrideForType(TrackSelectionOverride(g.mediaTrackGroup, 0)).build()
                    subsOn = true
                } else say("Phụ đề đang chuẩn bị, thử lại sau vài giây")
            }
        }
        labels += "⚠  Báo lỗi phim này…"
        actions += { reportDialog() }
        val info = "${s.optString("reason")} · ${s.optString("audio_desc")}"
        AlertDialog.Builder(this, androidx.appcompat.R.style.Theme_AppCompat_Dialog_Alert)
            .setTitle("Âm thanh & phụ đề")
            .setItems(labels.toTypedArray()) { _, which -> actions[which]() }
            .setNegativeButton(info) { d, _ -> d.dismiss() }
            .show()
    }

    private fun switchAudio(a: JSONObject) {
        val pos = (player?.currentPosition ?: 0) / 1000.0
        val old = sid
        audioIdx = a.optInt("idx"); episodeIdOfAudio = episodeId
        prefAudioLang = a.optString("lang").ifEmpty { null }
        releasePlayer(sendStop = false)
        say("Đang chuyển âm thanh: ${a.optString("label")}…", 0)
        lifecycleScope.launch {
            if (old != null) withContext(Dispatchers.IO) { App.api.postQuiet("/tv/s/$old/stop", JSONObject().put("pos", pos)) }
            sid = null
            open(episodeId, pos)
        }
    }

    // ---------- xem nổi (PiP) ----------
    private fun pipParams(): PictureInPictureParams? {
        if (Build.VERSION.SDK_INT < 26) return null
        val b = PictureInPictureParams.Builder().setAspectRatio(Rational(16, 9))
        if (ytMode()) {
            val playing = player?.playWhenReady == true
            b.setActions(listOfNotNull(
                pipAction(1, R.drawable.ic_headset, "Nghe nền"),
                pipAction(2, if (playing) android.R.drawable.ic_media_pause else android.R.drawable.ic_media_play, if (playing) "Tạm dừng" else "Phát"),
                if (bgHost.hasNext()) pipAction(3, android.R.drawable.ic_media_next, "Bài tiếp") else null))
        }
        if (Build.VERSION.SDK_INT >= 31) b.setAutoEnterEnabled(player?.isPlaying == true).setSeamlessResizeEnabled(true)
        return b.build()
    }

    private fun updatePip() { if (Build.VERSION.SDK_INT >= 26) try { setPictureInPictureParams(pipParams()!!) } catch (_: Exception) {} }

    private fun pip() {
        if (Build.VERSION.SDK_INT >= 26) try { enterPictureInPictureMode(pipParams()!!) } catch (_: Exception) {}
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (Build.VERSION.SDK_INT in 26..30 && player?.isPlaying == true) pip()
    }

    override fun onPictureInPictureModeChanged(inPip: Boolean, cfg: Configuration) {
        super.onPictureInPictureModeChanged(inPip, cfg)
        playerView.useController = !inPip
        if (inPip) { closePanel(); playerView.hideController(); toast.visibility = View.GONE; thumbBox.visibility = View.GONE } else immersive()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) immersive()
    }

    private fun releasePlayer(sendStop: Boolean) {
        progressJob?.cancel()
        val p = player ?: return
        val pos = p.currentPosition / 1000.0
        val id = sid
        p.release()
        player = null
        if (sendStop && id != null) thread { App.api.postQuiet("/tv/s/$id/stop", JSONObject().put("pos", pos)) }
    }

    override fun onStop() {
        super.onStop()
        // Nhạc/YouTube: tắt màn hình, rời app, đóng cửa sổ nổi -> vẫn phát nền (dừng bằng nút ← hoặc thông báo)
        if (handedOff) return
        if (!isFinishing && ytMode() && player != null && PlaybackService.instance != null) { sendProgress(); return }
        // phim thường: đóng cửa sổ nổi hoặc rời app (không xem nổi): dừng hẳn, lưu vị trí
        releasePlayer(sendStop = true)
        PlaybackService.stop(this)
        if (!isFinishing) finish()
    }

    private var userClosed = false
    override fun finish() { userClosed = true; super.finish() }

    override fun onDestroy() {
        try { unregisterReceiver(pipRx) } catch (_: Exception) {}
        if (handedOff) { super.onDestroy(); return }
        val p = player
        // hệ thống huỷ màn hình phát (ẩn / đóng cửa sổ nổi) khi nhạc đang phát: giao trình phát cho dịch vụ nền
        if (!userClosed && !isChangingConfigurations && ytMode() && p != null && p.playWhenReady) {
            progressJob?.cancel()
            p.removeListener(actListener)
            playerView.player = null
            if (PlaybackService.detach(p, sid, sess)) { player = null; super.onDestroy(); return }
            p.addListener(actListener)
        }
        releasePlayer(sendStop = true)
        PlaybackService.stop(this)
        super.onDestroy()
    }
}
