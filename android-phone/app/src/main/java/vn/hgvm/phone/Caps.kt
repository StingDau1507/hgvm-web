package vn.hgvm.phone

import android.content.Context
import android.hardware.display.DisplayManager
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.view.Display
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.audio.AudioCapabilities
import org.json.JSONObject

/** Khả năng thiết bị gửi kèm /tv/play: server quyết định phát thẳng hay chuyển mã, giữ 5.1 hay về stereo.
 *  Dò lại MỖI lần phát (cắm/rút soundbar, bật/tắt loa Bluetooth làm passthrough thay đổi – thấy ở GĐ0). */
object Caps {
    @OptIn(UnstableApi::class)
    fun probe(ctx: Context): JSONObject {
        var hevc = false; var hevc10 = false; var maxh = 1080; var aacCh = 2; var ac3Dec = false; var eac3Dec = false
        val list = MediaCodecList(MediaCodecList.REGULAR_CODECS)
        for (info in list.codecInfos) {
            if (info.isEncoder) continue
            for (type in info.supportedTypes) {
                val caps = try { info.getCapabilitiesForType(type) } catch (_: Exception) { continue }
                when (type.lowercase()) {
                    "video/hevc" -> {
                        hevc = true
                        if (caps.profileLevels.any { it.profile == MediaCodecInfo.CodecProfileLevel.HEVCProfileMain10 }) hevc10 = true
                        val v = caps.videoCapabilities
                        if (v != null && v.isSizeSupported(3840, 2160)) maxh = 2160
                    }
                    "video/avc" -> caps.videoCapabilities?.let { if (it.isSizeSupported(3840, 2160)) maxh = maxOf(maxh, 2160) }
                    "audio/mp4a-latm" -> aacCh = maxOf(aacCh, caps.audioCapabilities?.maxInputChannelCount ?: 2)
                    "audio/ac3" -> ac3Dec = true
                    "audio/eac3" -> eac3Dec = true
                }
            }
        }
        val ac = AudioCapabilities.getCapabilities(ctx)
        val dm = ctx.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val hdr = dm.getDisplay(Display.DEFAULT_DISPLAY)?.hdrCapabilities?.supportedHdrTypes?.isNotEmpty() == true
        return JSONObject()
            .put("hevc", hevc).put("hevc10", hevc10).put("maxh", maxh).put("hdr", hdr)
            .put("aac_ch", minOf(aacCh, 8))
            .put("ac3", ac3Dec || ac.supportsEncoding(C.ENCODING_AC3))
            .put("eac3", eac3Dec || ac.supportsEncoding(C.ENCODING_E_AC3))
    }
}
