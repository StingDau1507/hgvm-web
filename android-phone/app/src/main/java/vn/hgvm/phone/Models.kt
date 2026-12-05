package vn.hgvm.phone

import org.json.JSONArray
import org.json.JSONObject

data class Resume(val episodeId: String?, val position: Double, val label: String?)

data class Card(
    val id: String, val kind: String, val name: String, val year: Int?, val rating: Double?, val genres: List<String>,
    val poster: String?, val backdrop: String?, val logo: String?, val quality: String?, val badge: String?,
    val episodes: Int?, val progress: Int?, val resume: Resume?, val overview: String?,
    /** Phim chưa có trong thư viện (mục Khám phá / gợi ý yêu cầu): id dạng x-{kind}-{tmdb_id}. */
    val external: Boolean = false, val requested: Boolean = false, val source: Boolean = false,
    /** Video YouTube đã lưu: mã video + ảnh 16:9. */
    val yt: String? = null, val thumb: String? = null,
    /** Phim bộ gom từ video YouTube/Facebook: ảnh vốn 16:9 -> thẻ ngang (mở trang phim bộ, không phát thẳng). */
    val wide: Boolean = false,
    /** Video YouTube đã lưu: kênh, thời lượng (giây), lúc thêm (epoch giây) – thẻ kiểu YouTube. */
    val channel: String? = null, val duration: Int? = null, val added: Long? = null,
)

data class Row(val key: String, val title: String, val items: List<Card>, val wide: Boolean, val link: String? = null)

/** Nội dung YouTube/Facebook: video đã lưu (`yt`) hoặc phim bộ gom từ video (`wide`, ext_id ser-). Mục Phim ẩn, mục YouTube hiện. */
val Card.isYt: Boolean get() = yt != null || wide

/** Mục Phim (0.9.21): chỉ phim – bỏ thẻ YouTube. */
fun List<Card>.phimOnly(): List<Card> = filterNot { it.isYt }

/** Mục Phim (0.9.21): bỏ hàng YouTube, bỏ thẻ YouTube trong mọi hàng (kể cả Xem tiếp); hàng rỗng sau khi lọc thì bỏ cả hàng. */
fun List<Row>.phimOnlyRows(): List<Row> = filter { it.key != "youtube" && it.link != "/youtube" }
    .map { it.copy(items = it.items.phimOnly()) }.filter { it.items.isNotEmpty() }

fun JSONArray?.objs(): List<JSONObject> = if (this == null) emptyList() else (0 until length()).mapNotNull { optJSONObject(it) }
fun JSONArray?.strs(): List<String> = if (this == null) emptyList() else (0 until length()).map { optString(it) }
fun JSONObject.str(k: String): String? = if (isNull(k)) null else optString(k).ifEmpty { null }
fun JSONObject.dbl(k: String): Double? = if (isNull(k) || !has(k)) null else optDouble(k).takeIf { !it.isNaN() }
fun JSONObject.int(k: String): Int? = if (isNull(k) || !has(k)) null else optInt(k)

fun card(j: JSONObject): Card? {
    if (j.optBoolean("external")) {
        val kind = j.optString("kind"); val tid = j.optInt("tmdb_id")
        if (tid <= 0) return null
        val mine = j.optBoolean("requested")
        return Card(id = "x-$kind-$tid", kind = kind, name = j.optString("name"), year = j.int("year"), rating = j.dbl("rating"),
            genres = j.optJSONArray("genres").strs(), poster = j.str("poster"), backdrop = j.str("backdrop"), logo = null,
            quality = null, badge = if (mine) "Đã yêu cầu" else if (j.optBoolean("requested_other")) "Có người yêu cầu" else "Chưa có",
            episodes = null, progress = null, resume = null, overview = j.str("overview"),
            external = true, requested = mine, source = j.optBoolean("source"))
    }
    val id = j.str("id") ?: return null
    val r = j.optJSONObject("resume")
    return Card(
        id = id, kind = j.optString("kind"), name = j.optString("name"), year = j.int("year"), rating = j.dbl("rating"),
        genres = j.optJSONArray("genres").strs(), poster = j.str("poster"), backdrop = j.str("backdrop"), logo = j.str("logo"),
        quality = j.str("quality"), badge = j.str("badge"), episodes = j.int("episodes"), progress = j.int("progress"),
        resume = r?.let { Resume(it.str("episode_id"), it.optDouble("position", 0.0), it.str("label")) },
        overview = j.str("overview"), yt = j.str("yt"), thumb = j.str("thumb"), wide = j.optBoolean("wide"),
        channel = j.str("channel"), duration = j.int("duration"), added = j.optLong("added", 0L).takeIf { it > 0 },
    )
}

fun cards(a: JSONArray?): List<Card> = a.objs().mapNotNull { card(it) }

fun rows(j: JSONObject): List<Row> = j.optJSONArray("rows").objs()
    .map { Row(it.optString("key"), it.optString("title"), cards(it.optJSONArray("items")), it.optBoolean("wide"), it.str("link")) }
    .filter { it.items.isNotEmpty() }

fun fmtTime(sec: Double): String {
    val s = sec.toLong()
    return if (s >= 3600) "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60) else "%d:%02d".format(s / 60, s % 60)
}
