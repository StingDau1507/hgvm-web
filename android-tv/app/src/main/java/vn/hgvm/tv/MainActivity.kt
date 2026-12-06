package vn.hgvm.tv

import android.content.Intent
import android.os.Bundle
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Modifier

sealed interface Screen {
    val key: String
    data object Home : Screen { override val key = "home" }
    data class Detail(val id: String) : Screen { override val key = "detail:$id" }
    data class Browse(val kind: String, val title: String, val sort: String = "updated", val cat: String? = null) : Screen {
        override val key = "browse:$kind:${cat ?: ""}"
    }
    data object Hot : Screen { override val key = "hot" }
    data class YtChannel(val name: String) : Screen { override val key = "ytch:$name" }
    data class YtPlaylist(val id: String, val title: String, val channel: String) : Screen { override val key = "ytpl:$id" }
    data object Search : Screen { override val key = "search" }
    data object MyList : Screen { override val key = "mylist" }
    data object Explore : Screen { override val key = "explore" }
    /** q: tên phim mang sang từ ô Tìm kiếm (không thấy trong thư viện) -> tìm sẵn trên TMDB */
    data class Requests(val q: String = "") : Screen { override val key = if (q.isEmpty()) "requests" else "requests:$q" }
    data object Settings : Screen { override val key = "settings" }
    data object Profiles : Screen { override val key = "profiles" }
    data object YouTube : Screen { override val key = "youtube" }
}

/** Điều hướng đơn giản bằng ngăn xếp màn hình; Back = lùi một màn. Gốc ngăn xếp = màn gốc của mục đang dùng (1.9.0). */
class Nav {
    var section by mutableStateOf(SectionState.load())
        private set
    val stack = mutableStateListOf<Screen>(section.root())
    fun go(s: Screen) { FocusMemory.arm(); stack.add(s) }
    fun back() { if (stack.size > 1) { FocusMemory.arm(); stack.removeAt(stack.lastIndex) } }
    fun home() { FocusMemory.arm(); stack.clear(); stack.add(section.root()) }
    /** Đổi mục Phim / Video: nhớ lựa chọn, về màn gốc của mục. */
    fun switchTo(s: AppSection) { SectionState.save(s); section = s; VideoNav.mode.value = MODE_HOME; home() }
}

class MainActivity : ComponentActivity() {
    private val nav = Nav()

    override fun onCreate(savedInstanceState: Bundle?) {
        // 1.9.2 (B1): KHÔNG khôi phục trạng thái giao diện lưu từ phiên trước (sau cài đè, Android tạo lại Activity với bundle
        // của bản cũ -> con trỏ ở "Tìm kiếm", danh sách cuộn xuống "Yêu cầu lưu"). Mở app luôn từ đầu, con trỏ ở thẻ đầu.
        super.onCreate(null)
        OpenTitle.go = { nav.go(Screen.Detail(it)) }   // video YouTube đã thành tập phim bộ -> trang phim bộ
        setContent { HgvmTheme { Root() } }
    }

    fun play(titleId: String, episodeId: String?, start: Double?, label: String) {
        startActivity(Intent(this, PlayerActivity::class.java)
            .putExtra("title_id", titleId).putExtra("episode_id", episodeId)
            // vị trí > 0 lấy lúc nạp màn hình có thể đã cũ -> -1 = máy chủ dùng vị trí xem tiếp MỚI NHẤT lúc bấm phát;
            // 0 = "Xem từ đầu" (gửi tường minh)
            .putExtra("start", start?.takeIf { it <= 0.0 } ?: -1.0).putExtra("label", label))
    }

    /** Phát thẳng video YouTube (không lưu về máy chủ). */
    fun playYt(ytId: String, title: String, channel: String?) {
        startActivity(Intent(this, PlayerActivity::class.java)
            .putExtra("yt", ytId).putExtra("label", title).putExtra("channel", channel ?: "").putExtra("start", -1.0))
    }

    /** 1.9.1 (mục 8): cổng giữ phím chạy TRƯỚC mọi màn hình – nuốt DOWN lặp / UP của lần giữ đã mở bảng thẻ. */
    override fun dispatchKeyEvent(event: android.view.KeyEvent): Boolean {
        if (event.action == android.view.KeyEvent.ACTION_DOWN) KeyGate.lastUserKey = event.eventTime   // B1: người xem đã bấm phím
        if (KeyGate.swallow(event.action, event.keyCode, event.eventTime)) return true
        return super.dispatchKeyEvent(event)
    }

    override fun onResume() {
        super.onResume()
        FocusMemory.arm()   // quay về từ trình phát: đưa con trỏ về thẻ vừa chọn (1 lần)
        // 1.9.2 (B8): vừa thoát trình phát -> KHÔNG tải lại ngay (trùng lúc /stop); trình phát báo khi /stop xong.
        // Dự phòng: sau FALLBACK_MS vẫn chưa có tin thì tự tải lại.
        if (StopSync.reloadOnResume(android.os.SystemClock.elapsedRealtime())) Refresh.bump()
        else lifecycleScope.launch {
            kotlinx.coroutines.delay(StopSync.FALLBACK_MS)
            if (StopSync.pending) { StopSync.stopDone(); Refresh.bump() }
        }
    }

    @Composable
    private fun Root() {
        val signedIn by App.api.signedIn.collectAsState()
        val holder = rememberSaveableStateHolder()
        Box(Modifier.fillMaxSize().background(Bg)) {
            val tun by Tunnel.state.collectAsState()
            if (!signedIn) {
                PairScreen()
                return@Box
            }
            if (Tunnel.configured && tun !is Tunnel.State.Ready) { // ở ngoài mạng nhà: chờ nối đường hầm
                TunnelWaitScreen(tun)
                return@Box
            }
            androidx.compose.runtime.LaunchedEffect(signedIn) { Profiles.refresh() }
            val needPick by Profiles.needPick.collectAsState()
            if (needPick == true) { // tài khoản nhiều hồ sơ: hỏi "Ai đang xem?" trước khi vào trang chủ
                ProfilePickScreen(nav)
                return@Box
            }
            val top = nav.stack.last()
            BackHandler(enabled = nav.stack.size > 1) { nav.back() }
            key(top.key) {
                holder.SaveableStateProvider(top.key) {
                    when (top) {
                        Screen.Home -> HomeScreen(nav, ::play)
                        is Screen.Detail -> if (top.id.startsWith("x-")) ExternalDetailScreen(top.id, nav) else DetailScreen(top.id, nav, ::play)
                        is Screen.Browse -> BrowseScreen(top.kind, top.title, nav, top.sort, top.cat)
                        is Screen.Hot -> HotScreen(nav)
                        Screen.Search -> SearchScreen(nav)
                        Screen.MyList -> MyListScreen(nav)
                        Screen.Explore -> ExploreScreen(nav)
                        is Screen.Requests -> RequestsScreen(nav, top.q)
                        Screen.Settings -> SettingsScreen(nav)
                        Screen.Profiles -> ProfilePickScreen(nav) { nav.back() }
                        Screen.YouTube -> VideoShell(nav, ::play) { YouTubeScreen(nav, ::playYt, ::play) }
                        is Screen.YtChannel -> YtChannelScreen(top.name, nav, ::playYt, ::play)
                        is Screen.YtPlaylist -> YtPlaylistScreen(top.id, top.title, top.channel, ::playYt, ::play)
                    }
                }
            }
            UpdateDialog()
        }
    }
}
