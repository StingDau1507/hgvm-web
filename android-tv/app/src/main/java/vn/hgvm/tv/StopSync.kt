package vn.hgvm.tv

/**
 * 1.9.2 (B8): Back từ trình phát -> hàng "Xem tiếp" phải có vị trí MỚI.
 * Thứ tự Android: Player.onPause -> Main.onResume -> Player.onStop (gửi /stop). 1.9.0–1.9.1 tải lại /api/home ở Main.onResume,
 * CÙNG LÚC với /stop -> lấy dữ liệu cũ. Nay:
 *  - Player.onPause khi đang thoát (isFinishing): đánh dấu pending;
 *  - Main.onResume: pending -> KHÔNG tải lại ngay (chờ trình phát báo); dự phòng FALLBACK_MS nếu không có tin;
 *  - Player gửi /stop XONG -> tải lại; rồi thêm một lần sau AFTER_MS (máy chủ lưu chậm vẫn kịp).
 */
object StopSync {
    const val AFTER_MS = 1500L
    const val FALLBACK_MS = 5000L
    @Volatile var pending = false
        private set
    @Volatile private var since = 0L

    fun playerLeaving(now: Long) { pending = true; since = now }
    fun stopDone() { pending = false }

    /** Màn chính onResume: true = tải lại ngay; false = chờ /stop xong (trình phát tự báo). */
    fun reloadOnResume(now: Long): Boolean = !pending || now - since > FALLBACK_MS
}
