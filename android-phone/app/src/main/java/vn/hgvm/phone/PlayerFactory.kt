package vn.hgvm.phone

import android.content.Context
import android.net.Uri
import android.os.Looper
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.MimeTypes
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
import org.json.JSONObject

/** Tạo ExoPlayer cho một phiên /tv/play (dùng chung cho màn hình phát và dịch vụ phát nền). */
@OptIn(UnstableApi::class)
object PlayerFactory {
    fun build(ctx: Context, s: JSONObject, startSec: Double, subsOn: Boolean?, prefAudioLang: String?,
              meta: MediaMetadata, background: Boolean): ExoPlayer {
        val newSid = s.getString("sid")
        val base = App.api.base
        val audio = s.optJSONArray("audio").objs()
        val firstLang = audio.firstOrNull()?.optString("lang") ?: ""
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
            if (spec.uri.scheme == "hgvm-key") spec.withUri(Uri.parse("$base/tv/s/${spec.uri.host ?: newSid}/key")) else spec
        }
        val policy = object : DefaultLoadErrorHandlingPolicy(12) {
            override fun getRetryDelayMsFor(info: LoadErrorHandlingPolicy.LoadErrorInfo): Long {
                val e = info.exception
                if (e is HttpDataSource.InvalidResponseCodeException && e.responseCode == 503) return 1000
                return super.getRetryDelayMsFor(info)
            }
        }
        @Suppress("DEPRECATION")
        val msf = DefaultMediaSourceFactory(ds).setLoadErrorHandlingPolicy(policy).experimentalParseSubtitlesDuringExtraction(false)
        val item = MediaItem.Builder().setUri(base + s.getString("playlist")).setMimeType(MimeTypes.APPLICATION_M3U8)
            .setSubtitleConfigurations(subs).setMediaMetadata(meta).build()
        val rf = object : DefaultRenderersFactory(ctx) {
            override fun buildTextRenderers(ctx: Context, output: TextOutput, looper: Looper, mode: Int, out: java.util.ArrayList<Renderer>) {
                out.add(TextRenderer(output, looper).apply { experimentalSetLegacyDecodingEnabled(true) })
            }
        }.setEnableDecoderFallback(true)
        val lc = DefaultLoadControl.Builder().setBufferDurationsMs(15_000, 50_000, 1_500, 3_000).build()
        val p = ExoPlayer.Builder(ctx, rf).setMediaSourceFactory(msf).setLoadControl(lc)
            .setSeekBackIncrementMs(10_000).setSeekForwardIncrementMs(10_000)
            .setHandleAudioBecomingNoisy(true) // rút tai nghe -> tạm dừng
            .setAudioAttributes(androidx.media3.common.AudioAttributes.Builder().setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(), true) // có cuộc gọi -> tự dừng
            .setWakeMode(if (background) C.WAKE_MODE_NETWORK else C.WAKE_MODE_NONE) // phát nền khi tắt màn hình
            .build()
        prefAudioLang?.let { p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setPreferredAudioLanguage(it).build() }
        p.setMediaItem(item, (startSec * 1000).toLong())
        p.prepare()
        p.playWhenReady = true
        return p
    }

    fun meta(title: String, artist: String?, thumb: String?): MediaMetadata = MediaMetadata.Builder()
        .setTitle(title).setArtist(artist ?: "HGVM Phim")
        .apply { thumb?.let { setArtworkUri(Uri.parse(if (it.startsWith("/")) App.api.base + it else it)) } }
        .build()
}
