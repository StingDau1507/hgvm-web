package vn.hgvm.tv

import android.view.KeyEvent

/**
 * 1.9.1 (mục 8): mở bảng thẻ video bằng GIỮ OK trên điều khiển THẬT.
 * Điều khiển thật gửi: DOWN (repeat 0) – DOWN lặp (repeat 1, 2, …, cờ long-press ở repeat 1) – UP khi thả.
 * Lỗi 1.9.0: bảng mở ở lần giữ, nhưng các DOWN lặp / UP của CHÍNH lần giữ đó rơi vào nút "Phát" của bảng -> bảng đóng.
 * Sửa:
 *  (a) mở bảng ĐÚNG MỘT lần: DOWN có repeat == 1 (hoặc cờ long-press khi repeat ≤ 1) -> OPEN, bật cổng giữ phím;
 *  (b) KeyGate (gọi ở MainActivity.dispatchKeyEvent, trước mọi màn hình) nuốt MỌI DOWN lặp và UP của phím đang giữ
 *      cho tới khi thả; bảng chỉ nhận lệnh từ một DOWN MỚI sau khi đã thả;
 *  (d) đường dự phòng không cần giữ: phím Menu hoặc phím ⏯ (Play/Pause, Play) trên thẻ video mở bảng ngay (DOWN repeat 0),
 *      cổng nuốt UP của phím đó.
 * Logic thuần (không phụ thuộc Android ngoài hằng số) để test mô phỏng chuỗi sự kiện.
 */
object MenuKeys {
    val OK_KEYS = setOf(KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER)
    val MENU_KEYS = setOf(KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_MEDIA_PLAY)

    enum class Act { PASS, OPEN, CONSUME }

    /** Thẻ video đang có con trỏ nhận sự kiện này: mở bảng / nuốt / để thẻ xử lý như thường (OK ngắn = phát). */
    fun onCard(action: Int, keyCode: Int, repeat: Int, longPress: Boolean): Act {
        if (action != KeyEvent.ACTION_DOWN) return Act.PASS
        if (keyCode in OK_KEYS) return when {
            repeat == 1 || (longPress && repeat <= 1) -> Act.OPEN
            repeat > 1 -> Act.CONSUME
            else -> Act.PASS
        }
        if (keyCode in MENU_KEYS && repeat == 0) return Act.OPEN
        if (keyCode in MENU_KEYS) return Act.CONSUME
        return Act.PASS
    }
}

/** Cổng giữ phím: sau khi bảng mở bằng một phím, nuốt mọi sự kiện của phím đó tới hết lần UP (thả). */
object KeyGate {
    @Volatile var held: Int = -1
        private set
    @Volatile private var since = 0L
    /** Lần bấm phím gần nhất của người xem (uptime ms) – màn Video chỉ tự đặt con trỏ khi người xem chưa bấm gì. */
    @Volatile var lastUserKey = 0L
    const val MAX_HOLD_MS = 15_000L   // an toàn: mất UP (đổi app giữa chừng…) -> tự mở cổng

    fun hold(keyCode: Int, now: Long) { held = keyCode; since = now }
    /** 1.9.4: nuốt OK/Enter tới mốc này (vd. sau hộp hỏi quyền micro: OK "Cho phép" lọt xuống làm phát nhầm video). */
    @Volatile var muteOkUntil = 0L

    /** true = nuốt sự kiện (không cho màn hình nào thấy). */
    fun swallow(action: Int, keyCode: Int, now: Long): Boolean {
        if (now < muteOkUntil && keyCode in MenuKeys.OK_KEYS) return true
        val k = held
        if (k < 0) return false
        if (now - since > MAX_HOLD_MS) { held = -1; return false }
        if (keyCode != k) return false
        if (action == KeyEvent.ACTION_UP) held = -1
        return true
    }
}
