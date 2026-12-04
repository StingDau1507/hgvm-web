package vn.hgvm.tvproto

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** Gọi server mẫu GĐ0. Token Bearer gắn ở interceptor -> dùng chung cho API, playlist, segment, khoá. */
object Api {
    val base: String = BuildConfig.PROTO_URL.trimEnd('/')

    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(40, TimeUnit.SECONDS) // server có thể giữ request tới ~25 s khi đang tạo segment
        .addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder()
                .header("Authorization", "Bearer " + BuildConfig.PROTO_TOKEN)
                .build())
        }
        .build()

    private val JSON = "application/json".toMediaType()

    fun get(path: String): String =
        http.newCall(Request.Builder().url(base + path).build()).execute().use { r ->
            val body = r.body?.string() ?: ""
            if (!r.isSuccessful) throw RuntimeException("HTTP ${r.code}: $body")
            body
        }

    fun post(path: String, data: JSONObject): String =
        http.newCall(Request.Builder().url(base + path).post(data.toString().toRequestBody(JSON)).build()).execute().use { r ->
            val body = r.body?.string() ?: ""
            if (!r.isSuccessful) throw RuntimeException("HTTP ${r.code}: $body")
            body
        }

    fun samples(): JSONArray = JSONArray(get("/tv/samples"))

    fun play(sample: String, mode: String): JSONObject =
        JSONObject(post("/tv/play", JSONObject().put("sample", sample).put("mode", mode).put("keyuri", "scheme")))

    fun stop(sid: String) = try { post("/tv/s/$sid/stop", JSONObject()) } catch (_: Exception) { "" }

    fun report(kind: String, data: JSONObject) = try {
        post("/tv/report", data.put("kind", kind).put("device", Caps.deviceName()))
    } catch (_: Exception) { "" }
}
