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
        VoiceSearch.starter = { startVoice() }
        setContent { HgvmTheme { Root() } }
        handleSearchIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleSearchIntent(intent)
    }

    /** 1.9.4: từ tìm kiếm chung của TV – chọn một kết quả HGVM (VIEW hgvm://open/..) hoặc gửi câu tìm (SEARCH). */
    private fun handleSearchIntent(i: Intent?) {
        if (i == null || !App.api.signedIn.value) return
        when (i.action) {
            Intent.ACTION_SEARCH -> {
                val q = cleanVoice(i.getStringExtra(android.app.SearchManager.QUERY).orEmpty())
                if (q.isEmpty()) return
                if (nav.section != AppSection.Phim) nav.switchTo(AppSection.Phim)
                if (nav.stack.lastOrNull() != Screen.Search) nav.go(Screen.Search)
                VoiceSearch.deliver(q)
            }
            Intent.ACTION_VIEW -> {
                val (k, id) = parseOpen(i.dataString) ?: return
                val label = i.getStringExtra(android.app.SearchManager.USER_QUERY).orEmpty()
                if (k == "y") play(id, null, null, label) else nav.go(Screen.Detail(id))
            }
        }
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
        if (event.action == android.view.KeyEvent.ACTION_DOWN) {
            KeyGate.lastUserKey = event.eventTime   // B1: người xem đã bấm phím
            // 1.9.3: đo phím điều khiển thật (chỉ mã phím, không dữ liệu cá nhân): adb logcat -s HGVMKEY
            android.util.Log.i("HGVMKEY", "down code=${event.keyCode} scan=${event.scanCode} repeat=${event.repeatCount} src=${event.source}")
        }
        if (KeyGate.swallow(event.action, event.keyCode, event.eventTime)) return true
        when (voiceKeyAction(event.action, event.keyCode, event.repeatCount)) {
            "voice" -> { onVoiceKey(); return true }
            "consume" -> return true
        }
        // 1.9.3: lỗi Compose "ActiveParent with no focused child" (văng 1.9.2 14:56:04 trên XGIMI): tìm con trỏ bằng D-pad trong
        // danh sách lười vấp vào nút cha còn ghi "có con giữ con trỏ" nhưng con đã bị gỡ. Không để app văng: xoá trạng thái
        // con trỏ, đưa về chỗ an toàn (thẻ vừa rời / thanh trái / lần bấm sau Compose tự chọn).
        return try { super.dispatchKeyEvent(event) } catch (e: IllegalArgumentException) {
            if (!FocusGuard.isStaleFocus(e)) throw e
            FocusGuard.recover(); true
        } catch (e: IllegalStateException) {
            if (!FocusGuard.isStaleFocus(e)) throw e
            FocusGuard.recover(); true
        }
    }

    /** Phím tìm kiếm (KEYCODE_SEARCH) không qua dispatchKeyEvent (vd. gọi từ hệ thống) -> tìm của app, không tìm chung. */
    override fun onSearchRequested(): Boolean { onVoiceKey(); return true }

    /** 1.9.3: phím giọng nói / tìm kiếm -> ô tìm của MỤC HIỆN TẠI + nghe. */
    private fun onVoiceKey() {
        if (nav.section == AppSection.Video) {
            if (nav.stack.size > 1 || VideoNav.mode.value != MODE_HOME) nav.switchTo(AppSection.Video)
            VoiceSearch.wantVoice = true
            VideoNav.search.value++                 // màn Video mở ô tìm, xong thì gọi VoiceSearch.start()
        } else {
            if (nav.stack.lastOrNull() != Screen.Search) nav.go(Screen.Search)
            startVoice()
        }
    }

    // ---------- nhận giọng nói (1.9.3) ----------
    private var recognizer: android.speech.SpeechRecognizer? = null
    private val micPerm = registerForActivityResult(androidx.activity.result.contract.ActivityResultContracts.RequestPermission()) { ok ->
        // OK "Cho phép" trên hộp hỏi quyền: phần UP lọt xuống app làm phát nhầm video (1.9.3) -> nuốt OK trong 0,8 s
        KeyGate.muteOkUntil = android.os.SystemClock.uptimeMillis() + 800
        if (ok) listenRecognizer() else listenIntent()
    }
    private val voiceIntent = registerForActivityResult(androidx.activity.result.contract.ActivityResultContracts.StartActivityForResult()) { r ->
        VoiceSearch.listening.value = false
        r.data?.getStringArrayListExtra(android.speech.RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()?.let { VoiceSearch.deliver(it) }
    }

    private fun speechIntent() = Intent(android.speech.RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
        .putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE_MODEL, android.speech.RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
        .putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE, VoiceSearch.LANG)
        .putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, VoiceSearch.LANG)
        .putExtra(android.speech.RecognizerIntent.EXTRA_MAX_RESULTS, 1)
        .putExtra(android.speech.RecognizerIntent.EXTRA_PROMPT, "Nói tên phim, bài hát, ca sĩ…")

    fun startVoice() {
        if (VoiceSearch.listening.value) { recognizer?.stopListening(); return }   // bấm lần nữa = thôi nghe
        if (android.speech.SpeechRecognizer.isRecognitionAvailable(this)) {
            if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == android.content.pm.PackageManager.PERMISSION_GRANTED) listenRecognizer()
            else micPerm.launch(android.Manifest.permission.RECORD_AUDIO)
        } else listenIntent()
    }

    private fun listenRecognizer() {
        recognizer?.destroy()
        val sr = android.speech.SpeechRecognizer.createSpeechRecognizer(this)
        recognizer = sr
        sr.setRecognitionListener(object : android.speech.RecognitionListener {
            override fun onReadyForSpeech(p: Bundle?) { VoiceSearch.listening.value = true; say("🎤 Hãy nói…") }
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(v: Float) {}
            override fun onBufferReceived(b: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(p: Bundle?) {}
            override fun onEvent(t: Int, p: Bundle?) {}
            override fun onResults(r: Bundle?) {
                VoiceSearch.listening.value = false
                val t = r?.getStringArrayList(android.speech.SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
                if (t.isNullOrBlank()) say("Không nghe rõ, thử lại") else VoiceSearch.deliver(t)
                sr.destroy(); if (recognizer === sr) recognizer = null
            }
            override fun onError(e: Int) {
                VoiceSearch.listening.value = false
                sr.destroy(); if (recognizer === sr) recognizer = null
                android.util.Log.i("HGVMKEY", "voice error=$e")
                when (e) {
                    android.speech.SpeechRecognizer.ERROR_NO_MATCH, android.speech.SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> say("Không nghe rõ, thử lại")
                    android.speech.SpeechRecognizer.ERROR_NETWORK, android.speech.SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> say("Nhận giọng nói cần mạng (lỗi $e)")
                    else -> listenIntent()   // dịch vụ không cho dùng trực tiếp -> màn nhận giọng nói của hệ thống
                }
            }
        })
        try { sr.startListening(speechIntent()) } catch (_: Exception) { listenIntent() }
    }

    private fun listenIntent() {
        try { VoiceSearch.listening.value = true; voiceIntent.launch(speechIntent()) }
        catch (_: android.content.ActivityNotFoundException) { VoiceSearch.listening.value = false; say("TV không có dịch vụ nhận giọng nói") }
    }

    private fun say(t: String) = android.widget.Toast.makeText(this, t, android.widget.Toast.LENGTH_SHORT).show()

    override fun onStop() {
        super.onStop()
        recognizer?.destroy(); recognizer = null; VoiceSearch.listening.value = false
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
        val focusMgr = androidx.compose.ui.platform.LocalFocusManager.current
        androidx.compose.runtime.SideEffect { FocusGuard.manager = focusMgr }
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
