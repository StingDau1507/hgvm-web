package vn.hgvm.tv

import android.app.SearchManager
import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.provider.BaseColumns

/**
 * 1.9.4 (thử nghiệm): nguồn gợi ý cho TÌM KIẾM CHUNG của TV (Google/katniss). Nút micro điều khiển XGIMI gửi KEY_SEARCH nhưng
 * hệ thống mở tìm chung TRƯỚC khi phím tới app -> đăng ký app vào tìm chung để kết quả HGVM hiện trong màn đó.
 * Chỉ hệ thống (quyền GLOBAL_SEARCH) đọc được (khai báo ở manifest) – app khác không dùng được token của người xem.
 * Mỗi dòng: tên + năm/kênh, ảnh (nếu tải được không cần đăng nhập), dữ liệu hgvm://open/{t|y}/{id} -> MainActivity mở/phát.
 */
class SearchProvider : ContentProvider() {
    override fun onCreate() = true

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, args: Array<out String>?, sort: String?): Cursor {
        val q = (args?.firstOrNull()?.takeIf { it.isNotBlank() } ?: uri.lastPathSegment)?.trim().orEmpty()
        val c = MatrixCursor(COLS)
        if (q.length < 2 || q == SearchManager.SUGGEST_URI_PATH_QUERY) return c
        val items = try {
            if (!App.api.signedIn.value) return c
            kotlinx.coroutines.runBlocking {
                kotlinx.coroutines.withTimeout(4000) {
                    cards(App.api.get("/api/search?q=" + java.net.URLEncoder.encode(cleanVoice(q), "UTF-8")).optJSONArray("items"))
                }
            }
        } catch (_: Exception) { emptyList() }
        suggestRows(items).forEachIndexed { i, r -> c.addRow(arrayOf<Any?>(i, r[0], r[1], r[2], r[3], r[4])) }
        return c
    }

    override fun getType(uri: Uri): String = SearchManager.SUGGEST_MIME_TYPE
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, args: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, args: Array<out String>?) = 0

    companion object {
        val COLS = arrayOf(BaseColumns._ID, SearchManager.SUGGEST_COLUMN_TEXT_1, SearchManager.SUGGEST_COLUMN_TEXT_2,
            SearchManager.SUGGEST_COLUMN_RESULT_CARD_IMAGE, SearchManager.SUGGEST_COLUMN_INTENT_DATA_ID,
            SearchManager.SUGGEST_COLUMN_PRODUCTION_YEAR)
    }
}

/** Dòng gợi ý: [tên, dòng phụ, ảnh, data id ("t/{id}" phim, "y/{id}" video), năm]; tối đa 10, bỏ phim chưa có. */
fun suggestRows(items: List<Card>): List<Array<Any?>> = items.filter { !it.external }.take(10).map { c ->
    val sub = if (c.yt != null) (c.channel ?: "Video") else listOfNotNull(c.year?.toString(), c.genres.take(2).joinToString(", ").ifEmpty { null }).joinToString(" · ")
    arrayOf(c.name, sub.ifEmpty { "HGVM" }, App.api.url(c.thumb ?: c.poster), (if (c.yt != null) "y/" else "t/") + c.id, c.year)
}

/** hgvm://open/{t|y}/{id} -> (loại, id) hoặc null. */
fun parseOpen(data: String?): Pair<String, String>? {
    if (data == null || !data.startsWith("hgvm://open/")) return null
    val rest = data.removePrefix("hgvm://open/")
    val k = rest.substringBefore('/'); val id = rest.substringAfter('/', "")
    return if ((k == "t" || k == "y") && id.isNotEmpty() && '/' !in id) k to id else null
}
