package vn.hgvm.tv

import android.content.Context
import android.graphics.Color
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import androidx.annotation.OptIn
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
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
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.ForwardingAudioSink
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import androidx.media3.ui.PlayerView
import android.os.Looper
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.text.TextOutput
import androidx.media3.exoplayer.text.TextRenderer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import kotlin.concurrent.thread

/** Loại loa đang phát (để nhớ "bù trễ tiếng" riêng cho từng loại). */
object AudioOut {
    fun current(ctx: Context): String {
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val outs = am.getDevices(AudioManager.GET_DEVICES_OUTPUTS).map { it.type }
        return when {
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP in outs -> "bluetooth"
            AudioDeviceInfo.TYPE_HDMI_ARC in outs -> "hdmi_arc"
            AudioDeviceInfo.TYPE_HDMI in outs -> "hdmi"
            AudioDeviceInfo.TYPE_USB_HEADSET in outs || AudioDeviceInfo.TYPE_USB_DEVICE in outs -> "usb"
            else -> "speaker"
        }
    }

    fun label(k: String) = when (k) {
        "bluetooth" -> "Bluetooth"; "hdmi_arc" -> "HDMI ARC (loa/amply)"; "hdmi" -> "HDMI"; "usb" -> "USB"; else -> "loa của TV"
    }
}

@OptIn(UnstableApi::class)
class PlayerActivity : AppCompatActivity() {
    private lateinit var playerView: PlayerView
    private lateinit var toast: TextView
    private var player: ExoPlayer? = null
    private var sess: JSONObject? = null
    private var sid: String? = null
    private var titleId = ""
    private var ytId: String? = null   // phát thẳng từ YouTube (chưa lưu trong thư viện)
    private var episodeId: String? = null
    private var stereoOnly = false
    private var audioRetry = false
    private var genericRetry = 0
    private var avOffsetMs = 0L
    private var progressJob: Job? = null
    private var prefAudioLang: String? = null
    private var audioIdx: Int? = null   // track âm thanh người xem chọn (chỉ số trong file của phim/tập hiện tại)
    private var subsOn: Boolean? = null
    private var hintShown = false
    private var kicked = false
    // ---------- hàng "Tiếp theo" (YouTube: video khác của kênh / danh sách phát) ----------
    private val panelOpen = androidx.compose.runtime.mutableStateOf(false)
    private val queueVer = androidx.compose.runtime.mutableIntStateOf(0)
    private lateinit var panelView: androidx.compose.ui.platform.ComposeView
    private var queueHint = false
    private fun hasQueue() = ytMode() && YtQueue.items.size > 1
    /** Chỉ phần YouTube mới có hàng "Tiếp theo": đang phát video YouTube (thẳng hoặc bản đã lưu nằm trong hàng chờ). */
    private fun ytMode() = ytId != null || YtQueue.matches(titleId, null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        playerView = PlayerView(this).apply {
            keepScreenOn = true
            setShowSubtitleButton(true)
            setShowNextButton(false); setShowPreviousButton(false)
            controllerShowTimeoutMs = 4000
        }
        root.addView(playerView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        toast = TextView(this).apply {
            setTextColor(Color.WHITE); setBackgroundColor(0xAA000000.toInt()); setPadding(28, 14, 28, 14); textSize = 18f
            visibility = View.GONE
        }
        root.addView(toast, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply { topMargin = 48 })
        panelView = androidx.compose.ui.platform.ComposeView(this).apply {
            setContent {
                queueVer.intValue
                if (panelOpen.value && YtQueue.items.isNotEmpty())
                    UpNextPanel(YtQueue.items, YtQueue.index, YtQueue.label) { i -> closePanel(); playIndex(i) }
            }
        }
        root.addView(panelView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)
        titleId = intent.getStringExtra("title_id") ?: ""
        ytId = intent.getStringExtra("yt")
        // hàng chờ do màn YouTube đặt chỉ dùng khi đúng video này; không thì tự lấy video cùng kênh (nếu là video YouTube)
        if (!YtQueue.matches(titleId, ytId)) { YtQueue.clear(); lifecycleScope.launch { autoQueue() } }
        else if (hasQueue()) lifecycleScope.launch { delay(5000); if (!queueHint) { queueHint = true; say("▲ ▼  Video khác · ${YtQueue.label}", 3500) } }
        episodeId = intent.getStringExtra("episode_id")
        val start = intent.getDoubleExtra("start", -1.0)
        open(episodeId, if (start >= 0) start else null)
        intent.getStringExtra("from")?.takeIf { it.isNotEmpty() }?.let { say("Mở từ điện thoại của $it", 2500) }
        lifecycleScope.launch { Remote.cmds.collect { remoteCmd(it) } }
        lifecycleScope.launch { while (isActive) { delay(5000); if (player?.isPlaying == true) pushState() } }
    }

    // ---------- điều khiển từ điện thoại ----------
    private fun remoteCmd(c: JSONObject) {
        val p = player
        when (c.optString("cmd")) {
            "stop", "home" -> { finish(); return }
            "next" -> {
                if (hasQueue()) { if (YtQueue.index + 1 < YtQueue.items.size) playIndex(YtQueue.index + 1) else say("Đây là video cuối"); return }
                val n = sess?.optJSONObject("next"); if (n != null) open(n.optString("id"), 0.0) else say("Đây là tập cuối"); return
            }
        }
        if (p == null) return
        when (c.optString("cmd")) {
            "pause" -> p.pause()
            "resume" -> p.play()
            "toggle" -> if (p.isPlaying) p.pause() else p.play()
            "seek" -> { p.seekTo((c.optDouble("pos", 0.0) * 1000).toLong()); say(fmtTime(c.optDouble("pos", 0.0)), 1200) }
            "seek_by" -> {
                val d = c.optDouble("pos", 10.0)
                p.seekTo(maxOf(0L, p.currentPosition + (d * 1000).toLong()))
                say((if (d >= 0) "+" else "−") + "${kotlin.math.abs(d).toInt()} giây  ·  ${fmtTime(p.currentPosition / 1000.0)}", 1200)
            }
            "subs" -> toggleSubs()
        }
        pushState()
    }

    private fun toggleSubs() {
        val p = player ?: return
        val groups = p.currentTracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
        if (groups.any { it.isSelected }) {
            p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true).build()
            subsOn = false; say("Phụ đề: Tắt", 1500)
        } else {
            val g = groups.firstOrNull { it.mediaTrackGroup.getFormat(0).language in listOf("vi", "vie") } ?: groups.firstOrNull()
            if (g == null) { say("Phim này không có phụ đề"); return }
            p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false)
                .setOverrideForType(TrackSelectionOverride(g.mediaTrackGroup, 0)).build()
            subsOn = true; say("Phụ đề: ${g.mediaTrackGroup.getFormat(0).label ?: "Bật"}", 1500)
        }
    }

    private fun pushState() {
        val p = player ?: return
        val s = sess ?: return
        val ep = s.optJSONObject("episode")
        val name = intent.getStringExtra("label")?.takeIf { it.isNotEmpty() } ?: s.optJSONObject("title")?.optString("name") ?: ""
        val dur = p.duration.takeIf { it > 0 }?.div(1000.0) ?: s.optDouble("duration", 0.0)
        Remote.push(JSONObject().put("title_id", titleId).put("episode_id", episodeId)
            .put("label", if (ep != null) "$name · Tập ${ep.optInt("episode")}" else name)
            .put("pos", p.currentPosition / 1000.0).put("dur", dur).put("paused", !p.playWhenReady)
            .put("playing", p.isPlaying).put("subs", C.TRACK_TYPE_TEXT !in p.trackSelectionParameters.disabledTrackTypes &&
                (subsOn == true || p.currentTracks.groups.any { it.type == C.TRACK_TYPE_TEXT && it.isSelected }))
            .put("poster", s.optJSONObject("title")?.optString("poster")))
    }

    private var toastJob: Job? = null
    private fun say(t: String, ms: Long = 3000) {
        toast.text = t; toast.visibility = View.VISIBLE
        toastJob?.cancel()
        if (ms > 0) toastJob = lifecycleScope.launch { delay(ms); toast.visibility = View.GONE }
    }

    /** Tạo phiên xem trên server rồi phát. start = null -> dùng vị trí xem dở server trả về. */
    private var episodeIdOfAudio: String? = null

    private fun open(ep: String?, start: Double?) {
        episodeId = ep
        say(if (ytId != null) "Đang lấy video…" else "Đang mở phim…", 0)
        lifecycleScope.launch {
            try {
                val yt = ytId
                if (yt != null) {
                    val body = JSONObject().put("yt", yt).put("caps", Caps.probe(this@PlayerActivity))
                        .put("title", intent.getStringExtra("label") ?: "").put("channel", intent.getStringExtra("channel") ?: "")
                    val s = App.api.post("/tv/play", body)
                    val lib = s.optString("library")
                    if (lib.isNotEmpty()) { ytId = null; titleId = lib; open(null, null); return@launch } // đã lưu -> bản thư viện
                    setup(s, start ?: 0.0)
                    return@launch
                }
                val body = JSONObject().put("title_id", titleId).put("episode_id", ep).put("caps", Caps.probe(this@PlayerActivity))
                    .put("stereo_only", stereoOnly)
                if (ep == episodeIdOfAudio) audioIdx?.let { body.put("audio", it) }
                prefAudioLang?.let { body.put("audio_lang", it) }
                start?.let { body.put("start", it) }   // máy chủ bắt đầu cắt ĐÚNG vị trí app sẽ phát (trước: lệch -> chạy lại ffmpeg)
                val s = App.api.post("/tv/play", body)
                setup(s, start ?: s.optDouble("resume", 0.0))
            } catch (e: HttpError) {
                if (e.code == 429 && e.body.optString("code") == "stream_limit" && e.body.optJSONArray("streams").objs().isNotEmpty()) {
                    toast.visibility = View.GONE
                    limitDialog(e.body, ep, start)
                } else say("Không mở được phim: ${e.message}\nBấm Back để quay lại", 0) // lỗi mở phim đã được máy chủ ghi lại
            } catch (e: Exception) {
                say("Không mở được phim: ${e.message}\nBấm Back để quay lại", 0)
                App.api.reportError("play", "Không mở được phim: ${e.javaClass.simpleName}: ${e.message}", titleId, ep)
            }
        }
    }

    private fun setup(s: JSONObject, startSec: Double) {
        releasePlayer(sendStop = true)
        sess = s
        sid = s.getString("sid")
        val base = App.api.base
        val audio = s.optJSONArray("audio").objs()
        val firstLang = audio.firstOrNull()?.optString("lang") ?: ""
        // Phụ đề tiếng Việt bật sẵn khi âm thanh không phải tiếng Việt (giữ lựa chọn của người xem cho tập sau)
        val wantSubs = subsOn ?: (firstLang !in listOf("vie", "vi") && (prefAudioLang == null || prefAudioLang !in listOf("vie", "vi")))
        var defaultSet = false
        val subs = s.optJSONArray("subs").objs().map { x ->
            val isVi = x.optString("lang") in listOf("vi", "vie")
            val def = wantSubs && isVi && !defaultSet
            if (def) defaultSet = true
            MediaItem.SubtitleConfiguration.Builder(Uri.parse(base + x.optString("url")))
                .setMimeType(MimeTypes.TEXT_VTT).setLanguage(x.optString("lang").ifEmpty { null }).setLabel(x.optString("label"))
                .setSelectionFlags(if (def) C.SELECTION_FLAG_DEFAULT else 0).setId("sub${x.optInt("idx")}").build()
        }
        val ds = ResolvingDataSource.Factory(OkHttpDataSource.Factory(App.api.http)) { spec ->
            if (spec.uri.scheme == "hgvm-key") spec.withUri(Uri.parse("$base/tv/s/${spec.uri.host ?: sid}/key")) else spec
        }
        val policy = object : DefaultLoadErrorHandlingPolicy(12) {
            override fun getRetryDelayMsFor(info: LoadErrorHandlingPolicy.LoadErrorInfo): Long {
                val e = info.exception
                if (e is HttpDataSource.InvalidResponseCodeException && e.responseCode == 503) return 1000
                return super.getRetryDelayMsFor(info)
            }
        }
        // Phụ đề rời nạp kiểu SingleSample: không phải tải xong MỌI phụ đề mới bắt đầu phát
        // (phụ đề nhúng cần máy chủ trích ra vài giây – trước đây làm màn hình đen tới ~10 giây)
        @Suppress("DEPRECATION")
        val msf = DefaultMediaSourceFactory(ds).setLoadErrorHandlingPolicy(policy).experimentalParseSubtitlesDuringExtraction(false)
        val item = MediaItem.Builder().setUri(base + s.getString("playlist")).setMimeType(MimeTypes.APPLICATION_M3U8)
            .setSubtitleConfigurations(subs).build()
        avOffsetMs = getSharedPreferences("av", Context.MODE_PRIVATE).getLong("offset_" + AudioOut.current(this), 0L)
        val rf = object : DefaultRenderersFactory(this) {
            override fun buildAudioSink(ctx: Context, float: Boolean, params: Boolean): AudioSink? {
                val sink = super.buildAudioSink(ctx, float, params) ?: return null
                return object : ForwardingAudioSink(sink) {
                    override fun getCurrentPositionUs(sourceEnded: Boolean): Long {
                        val t = super.getCurrentPositionUs(sourceEnded)
                        return if (t == AudioSink.CURRENT_POSITION_NOT_SET || avOffsetMs == 0L) t else t - avOffsetMs * 1000
                    }
                }
            }
            override fun buildTextRenderers(ctx: Context, output: TextOutput, looper: Looper, mode: Int, out: java.util.ArrayList<Renderer>) {
                out.add(TextRenderer(output, looper).apply { experimentalSetLegacyDecodingEnabled(true) })
            }
        }.setEnableDecoderFallback(true)
        val lc = DefaultLoadControl.Builder().setBufferDurationsMs(15_000, 50_000, 1_500, 3_000).build()
        val p = ExoPlayer.Builder(this, rf).setMediaSourceFactory(msf).setLoadControl(lc)
            .setSeekBackIncrementMs(10_000).setSeekForwardIncrementMs(10_000).build()
        prefAudioLang?.let { p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setPreferredAudioLanguage(it).build() }
        player = p
        playerView.player = p
        p.addListener(object : Player.Listener {
            override fun onPlayerError(error: PlaybackException) = handleError(error)
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_READY) {
                    toast.visibility = View.GONE
                    genericRetry = 0
                    pushState()
                    if (!hintShown) { hintShown = true; say("Bấm ▲ để chọn thuyết minh / phụ đề hoặc báo lỗi", 4000) }
                }
                if (state == Player.STATE_ENDED) onEnded()
            }
            override fun onIsPlayingChanged(isPlaying: Boolean) { if (!isPlaying) sendProgress(); pushState() }
            override fun onTracksChanged(tracks: androidx.media3.common.Tracks) = pushState()
        })
        p.setMediaItem(item, (startSec * 1000).toLong())
        p.prepare()
        p.playWhenReady = true
        val ep = s.optJSONObject("episode")
        val label = intent.getStringExtra("label") ?: s.optJSONObject("title")?.optString("name") ?: ""
        say(if (ep != null) "$label · Tập ${ep.optInt("episode")}" else label, 2500)
        progressJob?.cancel()
        progressJob = lifecycleScope.launch {
            while (isActive) { delay(10_000); sendProgress() }
        }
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

    // ---------- giới hạn số thiết bị xem cùng lúc ----------
    /** Vượt giới hạn: liệt kê thiết bị ĐANG XEM, người xem chọn 1 thiết bị để thoát rồi phát tiếp trên TV này. */
    private fun limitDialog(body: JSONObject, ep: String?, start: Double?) {
        val streams = body.optJSONArray("streams").objs()
        val limit = body.optInt("limit", streams.size)
        val labels = streams.map { x ->
            val epL = if (x.has("season") && !x.isNull("season")) " · S%02dE%02d".format(x.optInt("season"), x.optInt("episode")) else ""
            val min = x.optDouble("pos_end", 0.0).let { if (it > 0) " · phút ${(it / 60).toInt()}" else "" }
            val where = if (x.optInt("remote") == 1) "Qua Internet" else "Trong nhà"
            "${x.optString("device").ifEmpty { "Thiết bị khác" }}\n   ${x.optString("title_vi")}$epL$min\n   $where · ${x.optString("ip")}"
        }
        AlertDialog.Builder(this, androidx.appcompat.R.style.Theme_AppCompat_Dialog_Alert)
            .setTitle("Đang xem trên ${streams.size}/$limit thiết bị – chọn thiết bị cần thoát để xem trên TV này")
            .setItems(labels.toTypedArray()) { _, which -> stopOther(streams[which].optInt("id"), ep, start) }
            .setNegativeButton("Quay lại") { _, _ -> finish() }
            .setOnCancelListener { finish() }
            .show()
    }

    private fun stopOther(playId: Int, ep: String?, start: Double?) {
        say("Đang thoát thiết bị kia…", 0)
        lifecycleScope.launch {
            try {
                App.api.post("/tv/streams/$playId/stop")
            } catch (e: HttpError) {
                if (e.code != 404) { say("Không thoát được: ${e.message}\nBấm Back để quay lại", 0); return@launch }
            } catch (e: Exception) {
                say("Không thoát được: ${e.message}\nBấm Back để quay lại", 0); return@launch
            }
            delay(800)
            open(ep, start)
        }
    }

    /** TV này bị thiết bị khác (hoặc quản trị) cho thoát: dừng hẳn, không tự thử lại. */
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
            .getButton(AlertDialog.BUTTON_POSITIVE)?.requestFocus() // TV: chọn sẵn nút OK (không thì phải bấm 2 lần)
    }

    private fun httpCode(e: Throwable?): Int {
        var c = e
        while (c != null) {
            if (c is HttpDataSource.InvalidResponseCodeException) return c.responseCode
            c = c.cause
        }
        return 0
    }

    // ---------- báo lỗi ----------
    private val reasons = arrayOf("Không phát được / đứng hình", "Hình giật, lag, mờ", "Không có tiếng / tiếng lệch hình",
        "Phụ đề sai, lệch hoặc thiếu", "Sai phim / sai tập", "Thuyết minh, lồng tiếng có vấn đề", "Khác")

    private fun reportDialog() {
        val pos = (player?.currentPosition ?: 0) / 1000.0
        AlertDialog.Builder(this, androidx.appcompat.R.style.Theme_AppCompat_Dialog_Alert)
            .setTitle("Báo lỗi phim này cho quản trị")
            .setItems(reasons) { _, which ->
                val s = sess
                val detail = JSONObject().put("pos", pos.toInt()).put("mode", s?.optString("mode")).put("reason", s?.optString("reason"))
                    .put("audio", s?.optString("audio_desc")).put("subs_on", subsOn).put("av_offset_ms", avOffsetMs)
                App.api.reportError("report", reasons[which], titleId, episodeId, detail, "${reasons[which]} (phút ${(pos / 60).toInt()})")
                say("Đã gửi báo lỗi. Cảm ơn bạn!", 3000)
            }
            .setNegativeButton("Huỷ") { d, _ -> d.dismiss() }
            .show()
    }

    private fun handleError(e: PlaybackException) {
        if (kicked) return
        if (httpCode(e) == 410) { // bị thiết bị khác cho thoát -> không tự mở lại (tránh giành luồng qua lại)
            thread {
                val (_, body) = App.api.postCode("/tv/s/${sid ?: "x"}/progress", JSONObject().put("pos", 0))
                runOnUiThread { onKicked(body.optString("error")) }
            }
            return
        }
        val pos = (player?.currentPosition ?: 0) / 1000.0
        val audioErr = e.errorCode in listOf(PlaybackException.ERROR_CODE_AUDIO_TRACK_INIT_FAILED,
            PlaybackException.ERROR_CODE_AUDIO_TRACK_WRITE_FAILED) ||
            (e.errorCode == PlaybackException.ERROR_CODE_DECODER_INIT_FAILED && (e.cause?.message ?: "").contains("audio"))
        when {
            audioErr && !audioRetry -> {
                audioRetry = true; stereoOnly = true
                say("Thiết bị không phát được âm thanh này – chuyển sang stereo…", 4000)
                open(episodeId, pos)
            }
            genericRetry < 2 -> {
                genericRetry++
                say("Mạng chập chờn, đang thử lại…", 3000)
                open(episodeId, pos) // phiên mới (phiên cũ có thể đã hết hạn)
            }
            else -> {
                say("Lỗi phát: ${e.errorCodeName}\n${e.cause?.message ?: ""}\nBấm Back để quay lại\n(đã tự gửi lỗi cho quản trị)", 0)
                App.api.reportError("play", "Lỗi phát: ${e.errorCodeName} ${e.cause?.message ?: ""}".trim(), titleId, episodeId,
                    JSONObject().put("pos", pos.toInt()).put("mode", sess?.optString("mode")).put("reason", sess?.optString("reason"))
                        .put("http", httpCode(e)).put("stack", e.stackTraceToString().take(1500)))
            }
        }
    }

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
            if (i < 0) {   // video đang phát chưa có trong danh sách kênh -> thêm vào đầu
                YtQueue.set(listOf(QItem(tid.ifEmpty { null }, ytId, intent.getStringExtra("label").orEmpty(), ch, null)) + YtQueue.items, 0, "Kênh $ch")
                i = 0
            }
            YtQueue.index = i
            queueVer.intValue++
            if (hasQueue() && !queueHint) { queueHint = true; say("▲ ▼  Xem video khác của kênh", 3500) }
        } catch (e: kotlinx.coroutines.CancellationException) { throw e } catch (_: Exception) {}
    }

    /** Phát mục i của hàng chờ (bản đã lưu hoặc phát thẳng YouTube) ngay trong trình phát. */
    private fun playIndex(i: Int) {
        val q = YtQueue.items.getOrNull(i) ?: return
        YtQueue.index = i
        queueVer.intValue++
        releasePlayer(sendStop = true)
        sid = null
        intent.putExtra("label", q.title).putExtra("channel", q.channel ?: "")
        if (q.lib != null) { ytId = null; titleId = q.lib } else { ytId = q.yt; titleId = "" }
        say("▶ ${q.title}", 2500)
        open(null, if (q.lib != null) null else 0.0)
    }

    private fun openPanel() {
        playerView.hideController()
        playerView.useController = false   // thanh điều khiển không chồng lên danh sách
        panelOpen.value = true
        panelView.requestFocus()
    }

    private fun closePanel() {
        panelOpen.value = false
        playerView.useController = true
        playerView.requestFocus()
    }

    private fun onEnded() {
        sendProgress()
        if (hasQueue() && YtQueue.index + 1 < YtQueue.items.size) {   // YouTube: tự phát video tiếp theo
            say("Tiếp theo: ${YtQueue.items[YtQueue.index + 1].title}", 4000)
            playIndex(YtQueue.index + 1)
            return
        }
        val next = sess?.optJSONObject("next")
        if (next != null) {
            say("Tập tiếp theo: Tập ${next.optInt("episode")} ${next.optString("name")}", 4000)
            open(next.optString("id"), 0.0)
        } else {
            finish()
        }
    }

    // ---------- chọn âm thanh / phụ đề ----------
    private fun trackDialog() {
        val p = player ?: return
        val s = sess ?: return
        val audio = s.optJSONArray("audio").objs()
        val subs = s.optJSONArray("subs").objs()
        val tGroups = p.currentTracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
        val labels = mutableListOf<String>()
        val actions = mutableListOf<() -> Unit>()
        // ExoPlayer HLS chỉ nhận 1 track âm thanh trong luồng ghép -> track đang phát luôn là bản đầu tiên;
        // đổi bản khác = mở phiên mới với track đó ở vị trí hiện tại (vài giây).
        audio.forEachIndexed { n, a ->
            labels += (if (n == 0) "✓ " else "    ") + "Âm thanh: " + a.optString("label")
            actions += { if (n != 0) switchAudio(a) }
        }
        val textOn = tGroups.any { it.isSelected }
        labels += (if (!textOn) "✓ " else "    ") + "Phụ đề: Tắt"
        actions += {
            p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true).build()
            subsOn = false
        }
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
            // dừng phiên cũ TRƯỚC khi mở phiên mới để không vượt giới hạn thiết bị xem cùng lúc
            if (old != null) withContext(Dispatchers.IO) { App.api.postQuiet("/tv/s/$old/stop", JSONObject().put("pos", pos)) }
            sid = null
            open(episodeId, pos)
        }
    }

    private val centerIds = setOf(androidx.media3.ui.R.id.exo_play_pause, androidx.media3.ui.R.id.exo_rew,
        androidx.media3.ui.R.id.exo_ffwd, androidx.media3.ui.R.id.exo_rew_with_amount, androidx.media3.ui.R.id.exo_ffwd_with_amount,
        androidx.media3.ui.R.id.exo_prev, androidx.media3.ui.R.id.exo_next)

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val p = player
        if (panelOpen.value) {   // hàng "Tiếp theo" đang mở: Back đóng, phím khác cho hàng video
            if (event.keyCode == KeyEvent.KEYCODE_BACK) { if (event.action == KeyEvent.ACTION_UP) closePanel(); return true }
            return super.dispatchKeyEvent(event)
        }
        if (event.action == KeyEvent.ACTION_DOWN && p != null) {
            val hidden = !playerView.isControllerFullyVisible
            when (event.keyCode) {
                KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_CAPTIONS, KeyEvent.KEYCODE_INFO -> { trackDialog(); return true }
                KeyEvent.KEYCODE_MEDIA_NEXT -> if (hasQueue()) { if (YtQueue.index + 1 < YtQueue.items.size) playIndex(YtQueue.index + 1); return true }
                KeyEvent.KEYCODE_MEDIA_PREVIOUS -> if (hasQueue()) { if (YtQueue.index > 0) playIndex(YtQueue.index - 1); return true }
                // YouTube: ▲/▼ mở danh sách video của kênh / danh sách phát (âm thanh & phụ đề vẫn ở nút ⚙ / Menu)
                KeyEvent.KEYCODE_DPAD_DOWN -> if (hidden && hasQueue()) { openPanel(); return true }
                // ▲ (khi ẩn hoặc focus ở hàng nút giữa): YouTube có hàng chờ -> danh sách video; phim/phim bộ -> âm thanh & phụ đề như cũ
                KeyEvent.KEYCODE_DPAD_UP -> if (hidden || currentFocus?.id in centerIds) {
                    if (ytMode() && hasQueue()) openPanel() else trackDialog(); return true
                }
                KeyEvent.KEYCODE_DPAD_LEFT -> if (hidden) { p.seekBack(); say("−10 giây  ·  ${fmtTime(p.currentPosition / 1000.0)}", 1200); return true }
                KeyEvent.KEYCODE_DPAD_RIGHT -> if (hidden) { p.seekForward(); say("+10 giây  ·  ${fmtTime(p.currentPosition / 1000.0)}", 1200); return true }
            }
        }
        return super.dispatchKeyEvent(event)
    }

    /** true = đã gửi /stop (luồng nền sẽ báo tải lại "Xem tiếp"). */
    private fun releasePlayer(sendStop: Boolean): Boolean {
        progressJob?.cancel()
        val p = player ?: return false
        val pos = p.currentPosition / 1000.0
        val id = sid
        p.release()
        player = null
        // 1.9.2 (B8): CHỜ /stop trả về rồi mới tải lại "Xem tiếp", thêm một lần sau 1,5 s (xem StopSync)
        if (sendStop && id != null) {
            thread {
                App.api.postQuiet("/tv/s/$id/stop", JSONObject().put("pos", pos))
                StopSync.stopDone(); Refresh.bump()
                Thread.sleep(StopSync.AFTER_MS); Refresh.bump()
            }
            return true
        }
        return false
    }

    override fun onPause() {
        super.onPause()
        if (isFinishing) StopSync.playerLeaving(android.os.SystemClock.elapsedRealtime())   // B8: màn chính chờ /stop
    }

    override fun onStop() {
        super.onStop()
        if (!releasePlayer(sendStop = true)) { StopSync.stopDone(); Refresh.bump() }   // không có /stop để chờ
        Remote.push(JSONObject())
        finish()
    }
}
