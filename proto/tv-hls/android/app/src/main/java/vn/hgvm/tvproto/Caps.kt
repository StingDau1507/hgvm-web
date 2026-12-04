package vn.hgvm.tvproto

import android.content.Context
import android.hardware.display.DisplayManager
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.os.Build
import android.view.Display
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.audio.AudioCapabilities
import org.json.JSONArray
import org.json.JSONObject

/** Dò khả năng thiết bị: giải mã video/audio, passthrough HDMI, HDR, độ phân giải. Gửi lên server để lập kế hoạch GĐ4. */
object Caps {
    fun deviceName() = "${Build.MANUFACTURER} ${Build.MODEL} (Android ${Build.VERSION.RELEASE}, API ${Build.VERSION.SDK_INT})"

    @Suppress("DEPRECATION")
    @UnstableApi
    fun probe(ctx: Context): JSONObject {
        val out = JSONObject()
        out.put("device", deviceName())
        out.put("leanback", ctx.packageManager.hasSystemFeature("android.software.leanback"))
        out.put("google_tv", ctx.packageManager.hasSystemFeature("com.google.android.feature.GOOGLE_EXPERIENCE") ||
                ctx.packageManager.hasSystemFeature("com.google.android.tv.installed"))

        // bộ giải mã
        val dec = JSONObject()
        val list = MediaCodecList(MediaCodecList.REGULAR_CODECS)
        val want = listOf("video/avc", "video/hevc", "video/x-vnd.on2.vp9", "video/av01", "video/dolby-vision",
            "audio/ac3", "audio/eac3", "audio/eac3-joc", "audio/true-hd", "audio/vnd.dts", "audio/mp4a-latm")
        for (info in list.codecInfos) {
            if (info.isEncoder) continue
            for (type in info.supportedTypes) {
                val t = type.lowercase()
                if (t !in want) continue
                val caps = try { info.getCapabilitiesForType(type) } catch (_: Exception) { null }
                val o = JSONObject().put("name", info.name)
                if (Build.VERSION.SDK_INT >= 29) o.put("hw", info.isHardwareAccelerated)
                if (t == "video/hevc" && caps != null) {
                    o.put("main10", caps.profileLevels.any { it.profile == MediaCodecInfo.CodecProfileLevel.HEVCProfileMain10 })
                    o.put("main10_hdr10", caps.profileLevels.any { it.profile == MediaCodecInfo.CodecProfileLevel.HEVCProfileMain10HDR10 })
                }
                caps?.videoCapabilities?.let { v ->
                    o.put("max", "${v.supportedWidths.upper}x${v.supportedHeights.upper}")
                    o.put("4k60", try { v.areSizeAndRateSupported(3840, 2160, 60.0) } catch (_: Exception) { false })
                }
                caps?.audioCapabilities?.let { a -> o.put("max_ch", a.maxInputChannelCount) }
                dec.optJSONArray(t)?.put(o) ?: dec.put(t, JSONArray().put(o))
            }
        }
        out.put("decoders", dec)

        // passthrough HDMI/ARC (soundbar, AV receiver)
        val ac = AudioCapabilities.getCapabilities(ctx)
        out.put("passthrough", JSONObject()
            .put("ac3", ac.supportsEncoding(C.ENCODING_AC3))
            .put("eac3", ac.supportsEncoding(C.ENCODING_E_AC3))
            .put("eac3_joc", ac.supportsEncoding(C.ENCODING_E_AC3_JOC))
            .put("dts", ac.supportsEncoding(C.ENCODING_DTS))
            .put("truehd", ac.supportsEncoding(C.ENCODING_DOLBY_TRUEHD))
            .put("max_ch", ac.maxChannelCount))

        // màn hình
        val dm = ctx.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val d = dm.getDisplay(Display.DEFAULT_DISPLAY)
        if (d != null) {
            val disp = JSONObject()
            if (Build.VERSION.SDK_INT >= 23) {
                val m = d.mode
                disp.put("mode", "${m.physicalWidth}x${m.physicalHeight}@${m.refreshRate}")
                disp.put("modes", JSONArray(d.supportedModes.map { "${it.physicalWidth}x${it.physicalHeight}@${it.refreshRate}" }.distinct()))
            }
            if (Build.VERSION.SDK_INT >= 24) {
                val names = mapOf(1 to "DolbyVision", 2 to "HDR10", 3 to "HLG", 4 to "HDR10+")
                disp.put("hdr", JSONArray(d.hdrCapabilities?.supportedHdrTypes?.map { names[it] ?: "$it" } ?: emptyList<String>()))
            }
            out.put("display", disp)
        }
        return out
    }
}
