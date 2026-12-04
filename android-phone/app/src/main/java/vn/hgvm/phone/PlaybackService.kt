package vn.hgvm.phone

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Phát dưới nền (nhạc / video YouTube). Bình thường trình phát nằm trong PlayerActivity, dịch vụ chỉ giữ MediaSession
 * (thông báo + nút ⏮ ⏯ ⏭ trên màn hình khoá). Khi hệ thống huỷ màn hình phát (ẩn / đóng cửa sổ nổi trên Android gốc)
 * mà nhạc đang phát, màn hình phát giao trình phát cho dịch vụ: dịch vụ tự gửi tiến độ, tự mở bài kế trong hàng
 * "Tiếp theo"; mở lại màn hình phát (thanh "Đang phát") thì lấy trình phát về.
 */
@UnstableApi
class PlaybackService : MediaSessionService() {
    interface Host { fun hasPrev(): Boolean; fun hasNext(): Boolean; fun prev(); fun next(); fun close() }

    /** Đang phát nền: hiện thanh "Đang phát" trong màn hình chính. */
    data class Now(val title: String, val artist: String, val art: String?, val playing: Boolean)

    /** Trình phát dịch vụ đang giữ, trả lại cho màn hình phát. */
    class Detached(val player: ExoPlayer, val sid: String?, val sess: JSONObject?)

    companion object {
        private const val TAG = "HgvmBg"
        @Volatile var instance: PlaybackService? = null
        private var pending: Pair<Player, Host>? = null
        val now = kotlinx.coroutines.flow.MutableStateFlow<Now?>(null)

        fun toggle() { instance?.raw?.let { if (it.isPlaying) it.pause() else { if (it.playbackState == Player.STATE_ENDED) it.seekTo(0); it.play() } } }
        fun close() { instance?.host?.close() }

        /** Gọi khi bắt đầu phát nền hoặc khi trình phát đổi bài (ExoPlayer mới). */
        fun attach(ctx: Context, player: Player, host: Host) {
            val s = instance
            if (s != null) { s.detached = false; s.bind(player, host); return }
            pending = player to host
            val i = Intent(ctx, PlaybackService::class.java)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        }

        /** Màn hình phát bị huỷ khi đang phát nền: dịch vụ giữ trình phát. false = dịch vụ không chạy. */
        fun detach(p: ExoPlayer, sid: String?, sess: JSONObject?): Boolean {
            val s = instance ?: return false
            s.takeOver(p, sid, sess); return true
        }

        /** Màn hình phát mở lại: lấy trình phát dịch vụ đang giữ (null nếu không có). */
        fun adopt(): Detached? = instance?.giveBack()

        fun stop(ctx: Context) {
            pending = null
            now.value = null
            instance?.shutdown() ?: ctx.stopService(Intent(ctx, PlaybackService::class.java))
        }
    }

    private var session: MediaSession? = null
    private var raw: Player? = null
    private var host: Host? = null
    private var detached = false
    private var bgSid: String? = null
    private var bgSess: JSONObject? = null
    private var bgRetry = 0
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val handler = Handler(Looper.getMainLooper())
    private val tick = object : Runnable {
        override fun run() { progress(); handler.postDelayed(this, 10_000) }
    }
    private val listener = object : Player.Listener {
        override fun onEvents(player: Player, events: Player.Events) { publish() }
    }

    override fun onCreate() {
        super.onCreate()
        instance = this
        pending?.let { (p, h) -> bind(p, h) }
        pending = null
    }

    private fun publish() {
        val p = raw ?: return
        val m = p.mediaMetadata
        now.value = Now(m.title?.toString().orEmpty(), m.artist?.toString().orEmpty(), m.artworkUri?.toString(), p.playWhenReady)
    }

    private fun wrap(p: Player, h: Host): Player = object : ForwardingPlayer(p) {
        override fun getAvailableCommands(): Player.Commands = super.getAvailableCommands().buildUpon()
            .addIf(Player.COMMAND_SEEK_TO_NEXT, h.hasNext()).addIf(Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM, h.hasNext())
            .addIf(Player.COMMAND_SEEK_TO_PREVIOUS, h.hasPrev()).addIf(Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM, h.hasPrev())
            .build()
        override fun isCommandAvailable(c: Int): Boolean = when (c) {
            Player.COMMAND_SEEK_TO_NEXT, Player.COMMAND_SEEK_TO_NEXT_MEDIA_ITEM -> h.hasNext()
            Player.COMMAND_SEEK_TO_PREVIOUS, Player.COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM -> h.hasPrev()
            else -> super.isCommandAvailable(c)
        }
        override fun hasNextMediaItem() = h.hasNext()
        override fun hasPreviousMediaItem() = h.hasPrev()
        override fun seekToNext() { if (h.hasNext()) h.next() }
        override fun seekToNextMediaItem() { if (h.hasNext()) h.next() }
        override fun seekToPrevious() { if (h.hasPrev() && currentPosition < 5000) h.prev() else seekTo(0) }
        override fun seekToPreviousMediaItem() { if (h.hasPrev()) h.prev() }
    }

    fun bind(p: Player, h: Host) {
        check(Looper.myLooper() == Looper.getMainLooper())
        raw?.removeListener(listener)
        raw = p; host = h
        p.addListener(listener)
        publish()
        val w = wrap(p, h)
        val s = session
        if (s == null) {
            val open = PendingIntent.getActivity(this, 0,
                Intent(this, PlayerActivity::class.java).putExtra("resume", true).addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            session = MediaSession.Builder(this, w).setSessionActivity(open)
                .setBitmapLoader(androidx.media3.datasource.DataSourceBitmapLoader(
                    androidx.media3.datasource.DataSourceBitmapLoader.DEFAULT_EXECUTOR_SERVICE.get(),
                    androidx.media3.datasource.okhttp.OkHttpDataSource.Factory(App.api.http)))   // ảnh cần token của app
                .build().also { addSession(it) }
        } else s.player = w
    }

    // ---------- tự phát khi không còn màn hình phát ----------
    private val bgListener = object : Player.Listener {
        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_READY) bgRetry = 0
            if (state == Player.STATE_ENDED) { progress(); if (bgHost.hasNext()) bgHost.next() }
        }
        override fun onIsPlayingChanged(isPlaying: Boolean) { if (!isPlaying) progress() }
        override fun onPlayerError(error: PlaybackException) {
            Log.w(TAG, "lỗi phát nền: ${error.errorCodeName}")
            if (bgRetry++ < 3) openBg(YtQueue.index, (raw?.currentPosition ?: 0) / 1000.0)
        }
    }

    private val bgHost = object : Host {
        override fun hasPrev() = YtQueue.items.size > 1 && YtQueue.index > 0
        override fun hasNext() = YtQueue.index + 1 < YtQueue.items.size
        override fun prev() { openBg(YtQueue.index - 1, 0.0) }
        override fun next() { openBg(YtQueue.index + 1, 0.0) }
        override fun close() { stop(this@PlaybackService) }
    }

    private fun takeOver(p: ExoPlayer, sid: String?, sess: JSONObject?) {
        Log.i(TAG, "giữ trình phát (màn hình phát đã đóng)")
        detached = true; bgSid = sid; bgSess = sess; bgRetry = 0
        p.addListener(bgListener)
        bind(p, bgHost)
        handler.removeCallbacks(tick); handler.postDelayed(tick, 10_000)
    }

    private fun giveBack(): Detached? {
        val p = raw as? ExoPlayer ?: return null
        if (!detached) return null
        detached = false
        handler.removeCallbacks(tick)
        p.removeListener(bgListener)
        return Detached(p, bgSid, bgSess)
    }

    private fun progress() {
        val id = bgSid ?: return
        val p = raw ?: return
        if (!detached) return
        val d = JSONObject().put("pos", p.currentPosition / 1000.0).put("paused", !p.isPlaying)
        thread { App.api.postQuiet("/tv/s/$id/progress", d) }
    }

    private fun sendStop() {
        val id = bgSid ?: return
        val pos = (raw?.currentPosition ?: 0) / 1000.0
        bgSid = null
        thread { App.api.postQuiet("/tv/s/$id/stop", JSONObject().put("pos", pos)) }
    }

    private fun caps(): JSONObject {
        val c = Caps.probe(this)
        if (App.api.dataSaver && !Conn.atHomeNow && Conn.metered()) c.put("maxh", 720)
        return c
    }

    /** Mở bài thứ i của hàng "Tiếp theo" ngay trong dịch vụ. */
    private fun openBg(i: Int, start: Double) {
        val q = YtQueue.items.getOrNull(i) ?: return
        if (!detached) return
        YtQueue.index = i
        sendStop()
        (raw as? Player)?.let { it.removeListener(bgListener); it.stop() }
        now.value = Now(q.title, q.channel ?: YtQueue.label.removePrefix("Kênh "), now.value?.art, true)
        scope.launch {
            try {
                val body = (if (q.lib != null) JSONObject().put("title_id", q.lib)
                    else JSONObject().put("yt", q.yt).put("title", q.title).put("channel", q.channel ?: "")).put("caps", caps())
                var s = App.api.post("/tv/play", body)
                val lib = s.optString("library")
                if (lib.isNotEmpty()) s = App.api.post("/tv/play", JSONObject().put("title_id", lib).put("caps", caps()))
                if (!detached || YtQueue.index != i) return@launch   // đã đổi bài / màn hình phát đã lấy lại
                val st = if (q.lib != null && start == 0.0) s.optDouble("resume", 0.0) else start
                val artist = q.channel ?: YtQueue.label.removePrefix("Kênh ").ifEmpty { null }
                val p = PlayerFactory.build(this@PlaybackService, s, st, null, null, PlayerFactory.meta(q.title, artist, q.thumb), true)
                val old = raw
                bgSid = s.optString("sid"); bgSess = s
                p.addListener(bgListener)
                bind(p, bgHost)
                if (old !== p) old?.release()
            } catch (e: Exception) {
                Log.w(TAG, "không mở được bài kế: $e")
            }
        }
    }

    private fun shutdown() {
        handler.removeCallbacks(tick)
        if (detached) { sendStop(); raw?.release(); raw = null; detached = false }
        session?.release(); session = null
        stopSelf()
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onTaskRemoved(rootIntent: Intent?) {
        // vuốt bỏ app / đóng cửa sổ nổi: đang phát thì phát tiếp (giống YouTube), đang dừng thì tắt hẳn
        if (raw?.playWhenReady != true) stop(this)
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        handler.removeCallbacks(tick)
        scope.cancel()
        if (detached) { sendStop(); raw?.release() }
        raw?.removeListener(listener); raw = null; host = null
        now.value = null
        session?.release()
        session = null
        instance = null
        super.onDestroy()
    }
}
