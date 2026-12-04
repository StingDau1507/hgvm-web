package vn.hgvm.phone

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.TimeUnit

/** Mở chi tiết phim khi bấm vào thông báo. */
object Deep { val open = MutableStateFlow<String?>(null) }

/**
 * Thông báo khi app đang đóng (tập mới của phim trong Danh sách, phim yêu cầu đã có).
 * Không dùng Google FCM: WorkManager tự hỏi máy chủ ~30 phút/lần (ở ngoài nhà thì mở đường hầm rồi đóng lại).
 */
class NotifWorker(ctx: Context, p: WorkerParameters) : CoroutineWorker(ctx, p) {
    companion object {
        const val CH = "news"
        fun schedule(ctx: Context) {
            val req = PeriodicWorkRequestBuilder<NotifWorker>(30, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork("notif", ExistingPeriodicWorkPolicy.KEEP, req)
        }
        fun cancel(ctx: Context) = WorkManager.getInstance(ctx).cancelUniqueWork("notif")
        fun channel(ctx: Context) {
            ctx.getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CH, "Tập mới & phim yêu cầu", NotificationManager.IMPORTANCE_DEFAULT))
        }
    }

    override suspend fun doWork(): Result {
        val app = App.I
        if (!app.api.signedIn.value) return Result.success()
        if (app.foreground > 0) return Result.success() // đang mở app: chuông trong app đã báo
        val prefs = app.getSharedPreferences("notif", Context.MODE_PRIVATE)
        val hadTunnel = Conn.tunnelRunning()
        try {
            val st = withTimeoutOrNull(60_000) { Conn.route() }
            if (st !is Conn.State.Ready) return Result.retry()
            val j = app.api.get("/api/notifications")
            val items = j.optJSONArray("items").objs().filter { it.optBoolean("unread") }
            val last = prefs.getLong("last_ts", -1)
            val maxTs = items.maxOfOrNull { it.optLong("ts") } ?: 0
            // lần đầu: chỉ báo những gì chưa đọc trong 2 ngày gần đây (không dội cả lịch sử)
            val since = if (last < 0) System.currentTimeMillis() / 1000 - 2 * 86400 else last
            val fresh = items.filter { it.optLong("ts") > since }
            if (last < 0) prefs.edit().putLong("last_ts", maxOf(maxTs, since)).apply()
            if (fresh.isNotEmpty()) {
                post(app, fresh)
                prefs.edit().putLong("last_ts", maxTs).apply()
            }
            return Result.success()
        } catch (_: Exception) {
            return Result.retry()
        } finally {
            if (!hadTunnel && app.foreground == 0) Conn.stopTunnel() // đỡ pin: đường hầm chỉ mở trong lúc hỏi
        }
    }

    private fun post(ctx: Context, items: List<org.json.JSONObject>) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ctx.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        channel(ctx)
        val nm = ctx.getSystemService(NotificationManager::class.java)
        items.take(5).forEach { n ->
            val tid = n.optString("title_id")
            val pi = PendingIntent.getActivity(ctx, tid.hashCode(),
                Intent(ctx, MainActivity::class.java).putExtra("open_title", tid).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            nm.notify(tid.hashCode(), NotificationCompat.Builder(ctx, CH).setSmallIcon(R.drawable.ic_notif)
                .setContentTitle(n.optString("name")).setContentText(n.optString("text"))
                .setColor(0xFFE50914.toInt()).setContentIntent(pi).setAutoCancel(true).build())
        }
    }
}
