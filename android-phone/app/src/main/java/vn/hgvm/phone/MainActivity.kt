package vn.hgvm.phone

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AccountCircle
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.List
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

sealed interface Screen {
    data object Home : Screen
    data object Search : Screen
    data object MyList : Screen
    data object Requests : Screen
    data object Me : Screen
    data class Detail(val id: String) : Screen
    data class Browse(val title: String, val path: String) : Screen
    data object Notifications : Screen
    data object Profiles : Screen
    data class Remote(val id: String) : Screen
    data object PairTv : Screen
    data object YouTube : Screen
    data object YtChannels : Screen
    data object YtLibrary : Screen
    data object Hot : Screen
    data class YtChannel(val name: String) : Screen
    data class YtPlaylist(val id: String, val title: String, val channel: String) : Screen
}

/** Hồ sơ/tài khoản đang dùng (từ /api/auth/me). */
object Me {
    val user = MutableStateFlow<JSONObject?>(null)
    val unread = MutableStateFlow(0)
    suspend fun refresh() {
        try { user.value = App.api.get("/api/auth/me").optJSONObject("user") } catch (_: Exception) {}
    }
    suspend fun refreshUnread() {
        try { unread.value = App.api.get("/api/notifications").optInt("unread") } catch (_: Exception) {}
    }
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { HgvmTheme { Root() } }
        intent?.getStringExtra("open_title")?.let { Deep.open.value = it }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra("open_title")?.let { Deep.open.value = it }
    }

    /** Xin quyền gửi thông báo (Android 13+) – chỉ hỏi 1 lần, sau khi đã đăng nhập. */
    fun askNotifPermission() {
        NotifWorker.schedule(this)
        if (android.os.Build.VERSION.SDK_INT < 33) return
        val p = getSharedPreferences("notif", MODE_PRIVATE)
        if (p.getBoolean("asked", false)) return
        if (checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) == android.content.pm.PackageManager.PERMISSION_GRANTED) return
        p.edit().putBoolean("asked", true).apply()
        requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 7)
    }

    override fun onStart() {
        super.onStart()
        if (App.api.signedIn.value) App.I.reroute() // quay lại app: có thể đã đổi mạng
    }

    fun play(titleId: String, episodeId: String?, start: Double?, label: String) {
        startActivity(Intent(this, PlayerActivity::class.java).putExtra("title_id", titleId).putExtra("episode_id", episodeId)
            // vị trí > 0 lấy lúc nạp màn hình có thể đã cũ -> -1 = máy chủ dùng vị trí xem tiếp MỚI NHẤT lúc bấm phát;
            // 0 = "Xem từ đầu" (gửi tường minh)
            .putExtra("start", start?.takeIf { it <= 0.0 } ?: -1.0).putExtra("label", label))
    }

    /** Phát thẳng một video YouTube chưa lưu (không tải về máy chủ). */
    fun playYt(vid: String, label: String, channel: String?) {
        startActivity(Intent(this, PlayerActivity::class.java).putExtra("yt", vid).putExtra("title_id", "")
            .putExtra("label", label).putExtra("channel", channel ?: ""))
    }

    val ytPlay by lazy { YtPlay(yt = { v, t, c -> playYt(v, t, c) }, lib = { id, t -> play(id, null, null, t) }) }
}

@Composable
fun Root() {
    val signedIn by App.api.signedIn.collectAsState()
    val conn by Conn.state.collectAsState()
    Box(Modifier.fillMaxSize().background(Bg)) {
        when {
            !signedIn -> LoginScreen()
            conn !is Conn.State.Ready -> ConnectScreen(conn)
            else -> SignedIn()
        }
    }
}

@Composable
fun ConnectScreen(st: Conn.State) {
    LaunchedEffect(Unit) { if (st is Conn.State.Idle) App.I.reroute() }
    Column(Modifier.fillMaxSize().padding(28.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
        Text("HGVM", color = Red, fontSize = 40.sp, fontWeight = FontWeight.Black)
        VSpace(16)
        if (st is Conn.State.Failed) {
            Text("Chưa nối được về máy chủ.", color = Color.White, fontSize = 17.sp)
            Text(st.msg, color = Muted, fontSize = 13.sp, modifier = Modifier.padding(vertical = 10.dp))
            LaunchedEffect(st) { delay(15_000); App.I.reroute() }
            RedButton("Thử lại") { App.I.reroute() }
            TextButton(onClick = { signOut() }) { Text("Đăng nhập lại", color = Muted) }
        } else {
            Text("Đang kết nối máy chủ…", color = Muted)
            VSpace(16)
            LinearProgressIndicator(color = Red, modifier = Modifier.width(180.dp))
        }
    }
}

fun signOut() {
    val api = App.api
    NotifWorker.cancel(App.I)
    kotlin.concurrent.thread { if (api.token != null) api.postQuiet("/tv/logout", JSONObject()) ; Conn.forget() ; api.token = null }
}

@Composable
fun LoginScreen() {
    val scope = rememberCoroutineScope()
    var user by rememberSaveable { mutableStateOf("") }
    var pass by rememberSaveable { mutableStateOf("") }
    var totp by rememberSaveable { mutableStateOf("") }
    var needTotp by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf<String?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    var warn by remember { mutableStateOf(false) }
    fun go() {
        if (user.isBlank() || pass.isEmpty()) { msg = "Nhập tên đăng nhập và mật khẩu"; return }
        busy = "Đang đăng nhập…"; msg = "Lần đầu có thể mất tới 1 phút"; warn = false
        scope.launch {
            try {
                val tok = Conn.enroll(user, pass, totp) { code ->
                    busy = "Đang chờ quản trị duyệt…"; warn = true
                    msg = "Máy này đăng nhập từ ngoài mạng nhà nên cần quản trị duyệt (Telegram hoặc trang Quản trị).\nMã của máy: $code\nGiữ app mở – được duyệt là tự vào (tối đa 15 phút)."
                }
                App.api.token = tok
                Me.refresh()
            } catch (e: Exception) {
                if (e is Conn.NeedTotp) needTotp = true
                msg = e.message; warn = false
            }
            busy = null
        }
    }
    Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing).imePadding().verticalScroll(rememberScrollState()).padding(28.dp)) {
        VSpace(30)
        Text("HGVM", color = Red, fontSize = 42.sp, fontWeight = FontWeight.Black)
        Text("Xem phim gia đình", color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold)
        VSpace(8)
        Text("Đăng nhập bằng tài khoản xem phim. Ở nhà app vào thẳng máy chủ; ra ngoài (4G) app tự nối đường hầm riêng. " +
            "Máy mới đăng nhập từ bên ngoài cần quản trị duyệt.", color = Muted, fontSize = 14.sp)
        VSpace(18)
        OutlinedTextField(user, { user = it }, label = { Text("Tên đăng nhập") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii, imeAction = ImeAction.Next))
        VSpace(8)
        OutlinedTextField(pass, { pass = it }, label = { Text("Mật khẩu") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = if (needTotp) ImeAction.Next else ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { go() }))
        if (needTotp) {
            VSpace(8)
            OutlinedTextField(totp, { totp = it.filter { c -> c.isDigit() }.take(6) }, label = { Text("Mã xác thực 2 bước (6 số)") }, singleLine = true,
                modifier = Modifier.fillMaxWidth(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword, imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { go() }))
        }
        msg?.let { Text(it, color = if (warn) Color(0xFFFFD54F) else if (busy != null) Muted else Color(0xFFFF8A80), fontSize = 14.sp,
            modifier = Modifier.padding(top = 12.dp)) }
        VSpace(14)
        RedButton(busy ?: "Đăng nhập", Modifier.fillMaxWidth().height(50.dp), enabled = busy == null) { go() }
        VSpace(24)
        Text("Phiên bản ${BuildConfig.VERSION_NAME}", color = Color.Gray, fontSize = 12.sp)
    }
}

@Composable
fun SignedIn() {
    val me by Me.user.collectAsState()
    val gen by App.I.routeGen.collectAsState()
    LaunchedEffect(gen) { Me.refresh(); Me.refreshUnread(); Updater.check() }
    val u = me
    when {
        u == null -> Loading()
        u.optBoolean("need_profile") -> ProfilePicker(canCancel = false) {}
        else -> MainShell()
    }
    UpdateDialog()
}

/** Màn hình gốc của từng mục (0.9.21). */
fun Section.root(): Screen = when (this) {
    Section.Phim -> Screen.Home
    Section.YouTube -> Screen.YouTube
}

/** Mở app: vào mục đã nhớ; chưa chọn lần nào -> màn chọn mục. Đổi mục -> dựng lại khung (ngăn xếp màn hình mới). */
@Composable
fun MainShell() {
    remember { SectionState.load() }
    val section by SectionState.current.collectAsState()
    val s = section
    if (s == null) { SectionChooser(); return }
    key(s) { SectionShell(s) }
}

@Composable
fun SectionShell(section: Section) {
    val root = section.root()
    // lưới phân trang trong mục Phim chỉ giữ phim (Danh sách, Xem tất cả); mục YouTube giữ nguyên
    val keep: (Card) -> Boolean = if (section == Section.Phim) ({ !it.isYt }) else ({ true })
    val stack = remember { mutableStateListOf<Screen>(root) }
    val top = stack.last()
    val tab = stack.first()
    val ctx = LocalContext.current as MainActivity
    val unread by Me.unread.collectAsState()
    fun go(s: Screen) { stack.add(s) }
    fun open(c: Card) = go(Screen.Detail(c.id))
    val deep by Deep.open.collectAsState()
    LaunchedEffect(deep) { deep?.let { go(Screen.Detail(it)); Deep.open.value = null } }
    LaunchedEffect(Unit) { ctx.askNotifPermission() }
    BackHandler(stack.size > 1) { stack.removeAt(stack.lastIndex) }
    BackHandler(stack.size == 1 && tab != root) { stack.clear(); stack.add(root) }
    Scaffold(containerColor = Bg, bottomBar = { Column {
        NowPlayingBar()
        NavigationBar(containerColor = Color(0xFF0E0E0E)) {
            val tabs = when (section) {
                Section.Phim -> listOf(Triple(Screen.Home, "Trang chủ", Icons.Filled.Home), Triple(Screen.Search, "Tìm kiếm", Icons.Filled.Search),
                    Triple(Screen.MyList, "Danh sách", Icons.Filled.Favorite), Triple(Screen.Requests, "Yêu cầu", Icons.Filled.Star),
                    Triple(Screen.Me, "Tôi", Icons.Filled.AccountCircle))
                // Y1: Trang chủ / Kênh / Thư viện / Tôi (chữ to hơn mục Phim)
                Section.YouTube -> listOf(Triple(Screen.YouTube, "Trang chủ", Icons.Filled.Home), Triple(Screen.YtChannels, "Kênh", Icons.Filled.Person),
                    Triple(Screen.YtLibrary, "Thư viện", Icons.Filled.List), Triple(Screen.Me, "Tôi", Icons.Filled.AccountCircle))
            }
            tabs.forEach { (s, l, ic) ->
                NavigationBarItem(selected = tab == s, onClick = { stack.clear(); stack.add(s) },
                    icon = { Box { Icon(ic, l); if (s == Screen.Me && unread > 0) Dot(Modifier.align(Alignment.TopEnd)) } },
                    label = { Text(l, fontSize = if (section == Section.YouTube) 13.sp else 11.sp, maxLines = 1) },
                    colors = NavigationBarItemDefaults.colors(selectedIconColor = Color.White, selectedTextColor = Color.White,
                        indicatorColor = Red, unselectedIconColor = Muted, unselectedTextColor = Muted))
            }
        }
    } }) { pad ->
        Box(Modifier.padding(bottom = pad.calculateBottomPadding()).fillMaxSize()) {
            key(top) {
                when (top) {
                    Screen.Home -> HomeScreen(::open, { go(it) }, { go(Screen.Notifications) }) { c, ep, pos -> ctx.play(c.id, ep, pos, c.name) }
                    Screen.Search -> SearchScreen(::open)
                    Screen.MyList -> Column(Modifier.statusBarsPadding()) { TitleBar("Danh sách của tôi"); PagedGrid("/api/watchlist", ::open, keep = keep) }
                    Screen.Requests -> RequestsScreen(::open) { go(it) }
                    Screen.Me -> MeScreen { go(it) }
                    is Screen.Detail -> if (top.id.startsWith("x-")) ExternalDetail(top.id, ::open) { stack.removeAt(stack.lastIndex) }
                        else DetailScreen(top.id, ::open, { stack.removeAt(stack.lastIndex) }) { ep, pos, label -> ctx.play(top.id, ep, pos, label) }
                    is Screen.Browse -> Column(Modifier.statusBarsPadding()) {
                        TitleBar(top.title, back = { stack.removeAt(stack.lastIndex) }); PagedGrid(top.path, ::open, keep = keep)
                    }
                    Screen.Notifications -> NotificationsScreen({ stack.removeAt(stack.lastIndex) }) { go(Screen.Detail(it)) }
                    Screen.Profiles -> ProfilePicker(canCancel = true) { stack.clear(); stack.add(root) }
                    is Screen.Remote -> RemoteScreen(top.id) { stack.removeAt(stack.lastIndex) }
                    Screen.PairTv -> PairTvScreen { stack.removeAt(stack.lastIndex) }
                    Screen.Hot -> HotScreen(::open) { stack.removeAt(stack.lastIndex) }
                    Screen.YouTube -> YouTubeScreen(if (stack.size > 1) { { stack.removeAt(stack.lastIndex) } } else null, { go(it) }, ctx.ytPlay)
                    Screen.YtChannels -> YtChannelsScreen { go(it) }
                    Screen.YtLibrary -> YtLibraryScreen({ go(it) }, ctx.ytPlay)
                    is Screen.YtChannel -> YtChannelScreen(top.name, { stack.removeAt(stack.lastIndex) }, { go(it) }, ctx.ytPlay)
                    is Screen.YtPlaylist -> YtPlaylistScreen(top.id, top.title, top.channel, { stack.removeAt(stack.lastIndex) }, ctx.ytPlay)
                }
            }
            if (top !is Screen.Remote) Box(Modifier.align(Alignment.BottomCenter)) { NowOnTvBar { go(Screen.Remote(it)) } }
        }
        CastHost({ TvRemote.current.value?.let { go(Screen.Remote(it)) } }, { go(Screen.PairTv) })
    }
}

@Composable
fun TitleBar(title: String, back: (() -> Unit)? = null, actions: @Composable () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().height(52.dp).padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        if (back != null) IconButton(onClick = back) { Icon(Icons.Filled.ArrowBack, "Quay lại", tint = Color.White) }
        else Spacer(Modifier.width(10.dp))
        Text(title, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.weight(1f),
            maxLines = 1, overflow = TextOverflow.Ellipsis)
        actions()
    }
}

// ---------------- Trang chủ ----------------
object HomeCache { var rows: List<Row>? = null; var hero: List<Card> = emptyList() }

@Composable
fun HomeScreen(open: (Card) -> Unit, go: (Screen) -> Unit, bell: () -> Unit, play: (Card, String?, Double?) -> Unit) {
    var rows by remember { mutableStateOf(HomeCache.rows) }
    var hero by remember { mutableStateOf(HomeCache.hero) }
    var err by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    val gen by App.I.routeGen.collectAsState()
    val me by Me.user.collectAsState()
    val unread by Me.unread.collectAsState()
    LaunchedEffect(reload, gen) {
        try {
            val j = App.api.get("/api/home")
            val r = rows(j).phimOnlyRows(); val h = cards(j.optJSONArray("hero")).phimOnly()   // trang chủ = mục Phim: chỉ phim
            HomeCache.rows = r; HomeCache.hero = h; rows = r; hero = h; err = null
        } catch (e: Exception) { if (rows == null) err = e.message ?: "Không kết nối được máy chủ" }
    }
    val r = rows
    if (r == null) { if (err != null) Column(Modifier.statusBarsPadding()) { ErrorBox(err!!) { err = null; reload++ } } else Loading(); return }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
        item {
            Box {
                if (hero.isNotEmpty()) HeroPager(hero, open, play)
                Row(Modifier.fillMaxWidth().statusBarsPadding().padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("HGVM", color = Red, fontSize = 24.sp, fontWeight = FontWeight.Black, maxLines = 1, softWrap = false)
                    Spacer(Modifier.weight(1f))
                    Text("Phim lẻ", color = Color.White, fontSize = 14.sp, maxLines = 1, modifier = Modifier.clickable { go(Screen.Browse("Phim lẻ", "/api/titles?kind=movie&sort=updated")) }.padding(horizontal = 6.dp, vertical = 8.dp))
                    Text("Phim bộ", color = Color.White, fontSize = 14.sp, maxLines = 1, modifier = Modifier.clickable { go(Screen.Browse("Phim bộ", "/api/titles?kind=tv&sort=updated")) }.padding(horizontal = 6.dp, vertical = 8.dp))
                    SectionSwitch(Section.Phim)   // đổi mục (0.9.21): thay lối vào YouTube cũ
                    IconButton(onClick = bell) {
                        Box { Icon(Icons.Filled.Notifications, "Thông báo", tint = Color.White); if (unread > 0) Dot(Modifier.align(Alignment.TopEnd)) }
                    }
                    me?.let { u -> Box(Modifier.clickable { go(Screen.Profiles) }) { Avatar(u.optString("display_name"), u.optString("avatar"), 30) } }
                }
            }
        }
        items(r, key = { it.key }) { row ->
            if (row.key == "youtube" || row.link == "/youtube") {
                YtCardRow(row.title, row.items, { SectionState.switchTo(Section.YouTube) }) { c, i -> YtQueue.cards(row.items, i, row.title); play(c, null, null) }
                return@items
            }
            val more: (() -> Unit)? = when {
                // link của hàng trên web: /browse?kind=movie&sort=added ... -> cùng bộ lọc ở /api/titles
                row.link == "/hot" -> ({ go(Screen.Hot) })
                row.link?.startsWith("/browse?") == true -> ({ go(Screen.Browse(row.title, "/api/titles?" + row.link.substringAfter('?'))) })
                row.key.startsWith("cat-") ->({ go(Screen.Browse(row.title, "/api/titles?category=${row.key.removePrefix("cat-")}&sort=updated")) })
                row.key == "explore" -> ({ go(Screen.Browse(row.title, "/api/explore?source=1")) })
                else -> null
            }
            CardRow(row.title, row.items, more) { c ->
                if (row.key == "continue" && c.resume != null) play(c, c.resume.episodeId, c.resume.position)
                else if (c.yt != null) play(c, null, null) else open(c)
            }
        }
    }
}

/** "Đang hot trên các nền tảng" (Xem tất cả): mỗi nền tảng / bảng xếp hạng một hàng, như app TV và web. */
@Composable
fun HotScreen(open: (Card) -> Unit, back: () -> Unit) {
    var secs by remember { mutableStateOf<List<Pair<String, List<Card>>>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    val gen by App.I.routeGen.collectAsState()
    LaunchedEffect(reload, gen) {
        try {
            secs = App.api.get("/api/hot").optJSONArray("sections").objs()
                .map { it.optString("title") to cards(it.optJSONArray("items")) }.filter { it.second.isNotEmpty() }
            err = null
        } catch (e: Exception) { err = e.message ?: "Không kết nối được máy chủ" }
    }
    Column(Modifier.fillMaxSize().statusBarsPadding()) {
        TitleBar("Đang hot trên các nền tảng", back = back)
        val s = secs
        when {
            s == null && err != null -> ErrorBox(err!!) { err = null; reload++ }
            s == null -> Loading()
            s.isEmpty() -> Text("Chưa có bảng xếp hạng", color = Muted, modifier = Modifier.padding(24.dp))
            else -> LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
                items(s) { (t, l) -> CardRow(t, l, null, open) }
            }
        }
    }
}

@Composable
fun HeroPager(items: List<Card>, open: (Card) -> Unit, play: (Card, String?, Double?) -> Unit) {
    val st = rememberPagerState { items.size }
    LaunchedEffect(st) { while (true) { delay(7000); if (!st.isScrollInProgress) st.animateScrollToPage((st.currentPage + 1) % items.size) } }
    HorizontalPager(st, Modifier.fillMaxWidth().aspectRatio(0.78f)) { i ->
        val c = items[i]
        Box(Modifier.fillMaxSize().clickable { open(c) }) {
            AsyncImage(model = App.api.url(c.poster ?: c.backdrop), contentDescription = c.name, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0f to Color(0x99000000), 0.25f to Color.Transparent, 0.6f to Color.Transparent, 1f to Bg)))
            Column(Modifier.align(Alignment.BottomCenter).padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Text(c.name, color = Color.White, fontSize = 24.sp, fontWeight = FontWeight.Black, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(listOfNotNull(c.year?.toString(), c.genres.take(2).joinToString(" · ").ifEmpty { null }, c.quality).joinToString("  •  "),
                    color = Color(0xFFCCCCCC), fontSize = 13.sp, modifier = Modifier.padding(vertical = 8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    RedButton("▶  Xem") { if (c.kind == "tv") open(c) else play(c, null, null) }
                    GreyButton("Chi tiết") { open(c) }
                }
            }
        }
    }
}

// ---------------- Tìm kiếm ----------------
@Composable
fun SearchScreen(open: (Card) -> Unit) {
    var q by rememberSaveable { mutableStateOf("") }
    var items by remember { mutableStateOf<List<Card>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(q) {
        if (q.trim().length < 2) { items = null; return@LaunchedEffect }
        delay(350)
        try {
            val j = App.api.get("/api/search?q=" + java.net.URLEncoder.encode(q.trim(), "UTF-8"))
            items = (cards(j.optJSONArray("items")) + cards(j.optJSONArray("external"))).phimOnly(); err = null   // mục Phim: chỉ phim
        } catch (e: Exception) { err = e.message }
    }
    Column(Modifier.statusBarsPadding()) {
        OutlinedTextField(q, { q = it }, placeholder = { Text("Tên phim, diễn viên… (gõ không dấu cũng được)") }, singleLine = true,
            leadingIcon = { Icon(Icons.Filled.Search, null) }, modifier = Modifier.fillMaxWidth().padding(12.dp))
        err?.let { ErrorBox(it) }
        val l = items
        when {
            l == null -> PagedGrid("/api/titles?sort=added", open, keep = { !it.isYt }) { Text("Mới thêm", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 16.sp) }
            l.isEmpty() -> Text("Không thấy phim nào. Phim chưa có thì vào tab Yêu cầu để đặt.", color = Muted, modifier = Modifier.padding(20.dp))
            else -> androidx.compose.foundation.lazy.grid.LazyVerticalGrid(androidx.compose.foundation.lazy.grid.GridCells.Adaptive(if (l.all { it.yt != null || it.wide }) 168.dp else 104.dp),
                contentPadding = PaddingValues(12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(l.size, key = { l[it].id }) { i -> PosterCard(l[i], Modifier.fillMaxWidth()) { open(l[i]) } }
            }
        }
    }
}

// ---------------- Chi tiết ----------------
data class Ep(val id: String, val season: Int, val episode: Int, val name: String, val overview: String?, val still: String?,
              val duration: Double?, val pos: Double?, val finished: Boolean, val new: Boolean)
data class Season(val number: Int, val name: String, val episodes: List<Ep>)

private fun parseSeasons(j: JSONObject): List<Season> = j.optJSONArray("seasons").objs().map { s ->
    Season(s.optInt("number"), s.optString("name"), s.optJSONArray("episodes").objs().map { e ->
        val p = e.optJSONObject("progress")
        Ep(e.optString("id"), e.optInt("season"), e.optInt("episode"), e.optString("name"), e.str("overview"), e.str("still"),
            e.dbl("duration"), p?.dbl("position"), p?.optBoolean("finished") == true, e.optBoolean("new"))
    })
}

@Composable
fun DetailScreen(id: String, open: (Card) -> Unit, back: () -> Unit, play: (String?, Double?, String) -> Unit) {
    var d by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var inList by remember { mutableStateOf(false) }
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    // quay lại từ trình phát: tải lại tiến độ
    val life = androidx.lifecycle.compose.LocalLifecycleOwner.current
    androidx.compose.runtime.DisposableEffect(life) {
        val obs = androidx.lifecycle.LifecycleEventObserver { _, ev -> if (ev == androidx.lifecycle.Lifecycle.Event.ON_RESUME) reload++ }
        life.lifecycle.addObserver(obs); onDispose { life.lifecycle.removeObserver(obs) }
    }
    LaunchedEffect(id, reload) {
        try { val j = App.api.get("/api/titles/$id"); d = j; inList = j.optBoolean("in_watchlist"); err = null }
        catch (e: Exception) { if (d == null) err = e.message }
    }
    val j = d
    if (j == null) { Column(Modifier.statusBarsPadding()) { TitleBar("", back); if (err != null) ErrorBox(err!!) { reload++ } else Loading() }; return }
    val name = j.optString("name")
    val isTv = j.optString("kind") == "tv"
    val seasons = remember(j) { if (isTv) parseSeasons(j) else emptyList() }
    val upNext = j.optJSONObject("up_next")
    var seasonIdx by rememberSaveable(id) { mutableIntStateOf(-1) }
    if (seasonIdx < 0 && seasons.isNotEmpty()) {
        val upId = upNext?.str("episode_id")
        seasonIdx = seasons.indexOfFirst { s -> s.episodes.any { it.id == upId } }.coerceAtLeast(0)
    }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
        item {
            Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f)) {
                AsyncImage(model = App.api.url(j.str("backdrop") ?: j.str("poster")), contentDescription = null, contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize())
                Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0f to Color(0x88000000), 0.3f to Color.Transparent, 1f to Bg)))
                IconButton(onClick = back, modifier = Modifier.statusBarsPadding()) { Icon(Icons.Filled.ArrowBack, "Quay lại", tint = Color.White) }
            }
        }
        item {
            Column(Modifier.padding(horizontal = 14.dp)) {
                Text(name, color = Color.White, fontSize = 24.sp, fontWeight = FontWeight.Black)
                j.str("name_en")?.takeIf { it != name }?.let { Text(it, color = Muted, fontSize = 14.sp) }
                Text(listOfNotNull(j.int("year")?.toString(), j.dbl("rating")?.let { "★ %.1f".format(it) }, j.str("quality"),
                    if (isTv) "${seasons.sumOf { it.episodes.size }} tập" else j.dbl("duration")?.takeIf { it >= 60 }?.let { "${(it / 60).toInt()} phút" }).joinToString("  •  "),
                    color = Color(0xFFCCCCCC), fontSize = 13.sp, modifier = Modifier.padding(vertical = 6.dp))
                VSpace(4)
                if (isTv) {
                    if (upNext != null) {
                        val pos = upNext.optDouble("position", 0.0)
                        RedButton(if (pos > 0) "▶  Xem tiếp ${upNext.optString("label")}" else "▶  Xem ${upNext.optString("label")}", Modifier.fillMaxWidth()) {
                            play(upNext.str("episode_id"), pos, name)
                        }
                        GreyButton("📺  Phát trên TV", Modifier.fillMaxWidth()) {
                            TvRemote.cast.value = TvRemote.CastReq(id, upNext.str("episode_id"), pos, name)
                        }
                    }
                } else {
                    val p = j.optJSONObject("progress")
                    val pos = if (p != null && !p.optBoolean("finished")) p.optDouble("position", 0.0) else 0.0
                    RedButton(if (pos > 0) "▶  Xem tiếp từ ${fmtTime(pos)}" else "▶  Xem phim", Modifier.fillMaxWidth()) { play(null, pos, name) }
                    if (pos > 0) GreyButton("Xem từ đầu", Modifier.fillMaxWidth()) { play(null, 0.0, name) }
                    GreyButton("📺  Phát trên TV", Modifier.fillMaxWidth()) { TvRemote.cast.value = TvRemote.CastReq(id, null, pos, name) }
                }
                Row(Modifier.padding(vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(24.dp)) {
                    Column(Modifier.clickable {
                        scope.launch {
                            try { inList = if (inList) { App.api.delete("/api/watchlist/$id"); false } else { App.api.post("/api/watchlist/$id"); true } }
                            catch (_: Exception) {}
                        }
                    }.padding(6.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Icon(if (inList) Icons.Filled.Check else Icons.Filled.Add, null, tint = Color.White)
                        Text("Danh sách", color = Muted, fontSize = 12.sp)
                    }
                }
                j.str("overview")?.let { Text(it, color = Color(0xFFDDDDDD), fontSize = 14.sp, lineHeight = 20.sp) }
                val g = j.optJSONArray("genres").strs()
                if (g.isNotEmpty()) Text("Thể loại: " + g.joinToString(", "), color = Muted, fontSize = 13.sp, modifier = Modifier.padding(top = 8.dp))
                val cast = j.optJSONArray("cast").objs().take(6).map { it.optString("name") }.filter { it.isNotBlank() }
                if (cast.isNotEmpty()) Text("Diễn viên: " + cast.joinToString(", "), color = Muted, fontSize = 13.sp, modifier = Modifier.padding(top = 4.dp))
            }
        }
        if (seasons.isNotEmpty()) {
            if (seasons.size > 1) item {
                LazyRow(contentPadding = PaddingValues(14.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    items(seasons.size) { i -> Chip(seasons[i].name.ifEmpty { "Mùa ${seasons[i].number}" }, i == seasonIdx) { seasonIdx = i } }
                }
            } else item { VSpace(12) }
            val eps = seasons.getOrNull(seasonIdx)?.episodes ?: emptyList()
            items(eps, key = { it.id }) { e ->
                EpisodeRow(e, { TvRemote.cast.value = TvRemote.CastReq(id, e.id, if (e.finished) 0.0 else e.pos ?: 0.0, name) }) {
                    play(e.id, if (e.finished) 0.0 else e.pos ?: 0.0, name)
                }
            }
        }
        val sim = cards(j.optJSONArray("similar"))
        if (sim.isNotEmpty()) item { CardRow("Có thể bạn thích", sim, null, open) }
    }
}

@Composable
@OptIn(ExperimentalFoundationApi::class)
fun EpisodeRow(e: Ep, onCast: () -> Unit, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().combinedClickable(onClick = onClick, onLongClick = onCast).padding(horizontal = 14.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.width(132.dp).aspectRatio(16f / 9f).clip(RoundedCornerShape(6.dp)).background(Bg2)) {
            AsyncImage(model = App.api.url(e.still), contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            Icon(Icons.Filled.PlayArrow, null, tint = Color.White, modifier = Modifier.align(Alignment.Center).size(30.dp)
                .background(Color(0x66000000), RoundedCornerShape(15.dp)))
            val d = e.duration
            if (e.pos != null && d != null && d > 0) Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(3.dp).background(Color(0x66FFFFFF))) {
                Box(Modifier.fillMaxWidth(if (e.finished) 1f else (e.pos / d).toFloat().coerceIn(0f, 1f)).height(3.dp).background(Red))
            }
        }
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("${e.episode}. ${e.name.ifEmpty { "Tập ${e.episode}" }}", color = Color.White, fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                    maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, false))
                if (e.new) Text(" MỚI", color = Red, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            }
            e.duration?.let { Text("${(it / 60).toInt()} phút" + if (e.finished) " · đã xem" else "", color = Muted, fontSize = 12.sp) }
            e.overview?.let { Text(it, color = Muted, fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis) }
        }
        Text("📺", fontSize = 18.sp, modifier = Modifier.clickable(onClick = onCast).padding(8.dp))
    }
}

// ---------------- Phim chưa có (Khám phá) + Yêu cầu ----------------
private fun requestBody(kind: String, tmdbId: Int?, title: String, year: Int?, poster: String?) = JSONObject().apply {
    put("kind", kind); put("title", title)
    if (tmdbId != null) put("tmdb_id", tmdbId)
    if (year != null) put("year", year)
    if (poster != null) put("poster_url", poster)
}

@Composable
fun ExternalDetail(xid: String, open: (Card) -> Unit, back: () -> Unit) {
    val (kind, tmdb) = xid.removePrefix("x-").split("-").let { it[0] to it[1].toInt() }
    var d by remember { mutableStateOf<JSONObject?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(xid, reload) { try { d = App.api.get("/api/explore/$kind/$tmdb"); err = null } catch (e: Exception) { err = e.message } }
    val j = d
    if (j == null) { Column(Modifier.statusBarsPadding()) { TitleBar("", back); if (err != null) ErrorBox(err!!) { reload++ } else Loading() }; return }
    val name = j.optString("name")
    val req = j.optJSONObject("request")
    val mine = req?.optJSONObject("mine")
    val dl = j.optJSONObject("download")
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
        item {
            Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f)) {
                AsyncImage(model = App.api.url(j.str("backdrop") ?: j.str("poster")), contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
                Box(Modifier.fillMaxSize().background(Brush.verticalGradient(0f to Color(0x88000000), 0.3f to Color.Transparent, 1f to Bg)))
                IconButton(onClick = back, modifier = Modifier.statusBarsPadding()) { Icon(Icons.Filled.ArrowBack, "Quay lại", tint = Color.White) }
            }
        }
        item {
            Column(Modifier.padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(name, color = Color.White, fontSize = 24.sp, fontWeight = FontWeight.Black)
                Text(listOfNotNull(j.int("year")?.toString(), j.dbl("rating")?.let { "★ %.1f".format(it) }, if (kind == "tv") "Phim bộ" else "Phim lẻ").joinToString("  •  "),
                    color = Color(0xFFCCCCCC), fontSize = 13.sp)
                Text("Phim này chưa có trong thư viện.", color = Color(0xFFFFD54F), fontSize = 14.sp)
                val status = when {
                    dl != null -> "Đang tải về máy chủ… ${dl.optInt("pct")}%"
                    mine != null -> "Bạn đã yêu cầu phim này · " + if (mine.optString("status") == "approved") "đã duyệt, đang tìm" else "chờ duyệt"
                    req?.optBoolean("rejected") == true -> "Yêu cầu trước của bạn đã bị từ chối"
                    else -> null
                }
                status?.let { Text(it, color = Muted, fontSize = 14.sp) }
                if (mine == null && dl == null) RedButton("Yêu cầu phim này", Modifier.fillMaxWidth()) {
                    scope.launch {
                        try { App.api.post("/api/requests", requestBody(kind, tmdb, name, j.int("year"), j.str("poster"))); msg = "Đã gửi yêu cầu – có phim sẽ báo cho bạn"; reload++ }
                        catch (e: Exception) { msg = e.message }
                    }
                }
                msg?.let { Text(it, color = Color(0xFF7EE787), fontSize = 14.sp) }
                j.str("overview")?.let { Text(it, color = Color(0xFFDDDDDD), fontSize = 14.sp, lineHeight = 20.sp) }
            }
        }
        val sim = cards(j.optJSONArray("similar"))
        if (sim.isNotEmpty()) item { CardRow("Phim tương tự", sim, null, open) }
    }
}

@Composable
fun RequestsScreen(open: (Card) -> Unit, go: (Screen) -> Unit) {
    var mine by remember { mutableStateOf<List<JSONObject>?>(null) }
    var q by rememberSaveable { mutableStateOf("") }
    var kind by rememberSaveable { mutableStateOf("movie") }
    var found by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var msg by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(reload) { try { mine = App.api.get("/api/requests").optJSONArray("items").objs() } catch (e: Exception) { msg = e.message } }
    LaunchedEffect(q, kind) {
        if (q.trim().length < 2) { found = emptyList(); return@LaunchedEffect }
        delay(400)
        try { found = App.api.get("/api/requests/search?kind=$kind&q=" + java.net.URLEncoder.encode(q.trim(), "UTF-8")).optJSONArray("items").objs() }
        catch (e: Exception) { msg = e.message }
    }
    LazyColumn(Modifier.fillMaxSize().statusBarsPadding(), contentPadding = PaddingValues(bottom = 24.dp)) {
        item { TitleBar("Yêu cầu phim") }
        item {
            Column(Modifier.padding(horizontal = 14.dp)) {
                Text("Phim chưa có trong thư viện? Tìm rồi bấm Yêu cầu – có phim app sẽ báo.", color = Muted, fontSize = 13.sp)
                Row(Modifier.padding(vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Chip("Phim lẻ", kind == "movie") { kind = "movie" }; Chip("Phim bộ", kind == "tv") { kind = "tv" }
                    Chip("Khám phá phim có nguồn ›", false) { go(Screen.Browse("Khám phá thêm", "/api/explore?source=1")) }
                }
                OutlinedTextField(q, { q = it }, placeholder = { Text("Tên phim muốn xem…") }, singleLine = true,
                    leadingIcon = { Icon(Icons.Filled.Search, null) }, modifier = Modifier.fillMaxWidth())
                msg?.let { Text(it, color = Color(0xFF7EE787), fontSize = 13.sp, modifier = Modifier.padding(top = 6.dp)) }
            }
        }
        items(found, key = { "s" + it.optInt("tmdb_id") + it.optString("title") }) { it ->
            val asked = mine?.any { r -> r.optInt("tmdb_id") == it.optInt("tmdb_id") && r.optString("status") in setOf("pending", "approved") } == true
            ReqRow(it.str("poster_url"), it.optString("title"), it.int("year"), it.str("overview"),
                when { it.str("title_id") != null -> "Đã có – xem"; asked -> "Đã yêu cầu"; else -> "Yêu cầu" }) {
                val tid = it.str("title_id")
                if (tid != null) open(Card(tid, kind, it.optString("title"), null, null, emptyList(), null, null, null, null, null, null, null, null, null))
                else if (!asked) scope.launch {
                    try { App.api.post("/api/requests", requestBody(kind, it.int("tmdb_id"), it.optString("title"), it.int("year"), it.str("poster_url"))); msg = "Đã gửi yêu cầu \"${it.optString("title")}\""; reload++ }
                    catch (e: Exception) { msg = e.message }
                }
            }
        }
        item { Text("Yêu cầu của tôi", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 17.sp, modifier = Modifier.padding(14.dp)) }
        val m = mine
        if (m == null) item { Loading(Modifier.fillMaxWidth().height(80.dp)) }
        else if (m.isEmpty()) item { Text("Chưa có yêu cầu nào.", color = Muted, modifier = Modifier.padding(horizontal = 14.dp)) }
        else items(m, key = { "r" + it.optInt("id") }) { r ->
            val st = r.optString("status")
            val label = when (st) { "available" -> "Đã có – xem"; "approved" -> "Đang tìm"; "rejected" -> "Từ chối"; "pending" -> "Chờ duyệt"; else -> st }
            ReqRow(r.str("poster_url"), r.optString("title"), r.int("year"), r.str("note"), label) {
                val tid = r.str("title_id")
                if (tid != null) open(Card(tid, r.optString("kind"), r.optString("title"), null, null, emptyList(), null, null, null, null, null, null, null, null, null))
                else r.int("tmdb_id")?.let { t -> go(Screen.Detail("x-${r.optString("kind")}-$t")) }
            }
        }
    }
}

@Composable
fun ReqRow(poster: String?, title: String, year: Int?, sub: String?, action: String, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        AsyncImage(model = App.api.url(poster), contentDescription = null, contentScale = ContentScale.Crop,
            modifier = Modifier.width(46.dp).aspectRatio(2f / 3f).clip(RoundedCornerShape(4.dp)).background(Bg2))
        Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
            Text(title + (year?.let { " ($it)" } ?: ""), color = Color.White, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
            sub?.let { Text(it, color = Muted, fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis) }
        }
        Text(action, color = if (action == "Yêu cầu") Red else Muted, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
    }
}

// ---------------- Thông báo ----------------
@Composable
fun NotificationsScreen(back: () -> Unit, open: (String) -> Unit) {
    var items by remember { mutableStateOf<List<JSONObject>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        try {
            items = App.api.get("/api/notifications").optJSONArray("items").objs()
            App.api.post("/api/notifications/seen"); Me.unread.value = 0
        } catch (e: Exception) { err = e.message }
    }
    Column(Modifier.statusBarsPadding()) {
        TitleBar("Thông báo", back)
        err?.let { ErrorBox(it) }
        val l = items
        when {
            l == null && err == null -> Loading()
            l != null && l.isEmpty() -> Text("Chưa có thông báo. Thêm phim bộ vào Danh sách để được báo khi có tập mới.", color = Muted, modifier = Modifier.padding(20.dp))
            l != null -> LazyColumn {
                items(l) { n ->
                    Row(Modifier.fillMaxWidth().clickable { open(n.optString("title_id")) }.padding(horizontal = 14.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        AsyncImage(model = App.api.url(n.str("poster")), contentDescription = null, contentScale = ContentScale.Crop,
                            modifier = Modifier.width(46.dp).aspectRatio(2f / 3f).clip(RoundedCornerShape(4.dp)).background(Bg2))
                        Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
                            Text(n.optString("name"), color = Color.White, fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                            Text(n.optString("text"), color = Color(0xFFCCCCCC), fontSize = 13.sp)
                            Text(ago(n.optLong("ts")), color = Muted, fontSize = 11.sp)
                        }
                        if (n.optBoolean("unread")) Dot()
                    }
                }
            }
        }
    }
}

fun ago(ts: Long): String {
    val s = System.currentTimeMillis() / 1000 - ts
    return when { s < 3600 -> "${maxOf(1, s / 60)} phút trước"; s < 86400 -> "${s / 3600} giờ trước"; else -> "${s / 86400} ngày trước" }
}

// ---------------- Hồ sơ ----------------
@Composable
fun ProfilePicker(canCancel: Boolean, done: () -> Unit) {
    val scope = rememberCoroutineScope()
    var items by remember { mutableStateOf<List<JSONObject>?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    var pinFor by remember { mutableStateOf<JSONObject?>(null) }
    var pin by remember { mutableStateOf("") }
    var pinErr by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) { try { items = App.api.get("/api/profiles").optJSONArray("profiles").objs() } catch (e: Exception) { err = e.message } }
    fun switchTo(p: JSONObject, pinV: String?) = scope.launch {
        try {
            App.api.post("/api/profiles/switch", JSONObject().put("id", p.getInt("id")).apply { if (pinV != null) put("pin", pinV) })
            HomeCache.rows = null; pinFor = null
            Me.refresh(); Me.refreshUnread(); App.I.routeGen.value++
            done()
        } catch (e: Exception) { if (pinFor != null) { pinErr = e.message; pin = "" } else err = e.message }
    }
    Column(Modifier.fillMaxSize().statusBarsPadding().padding(20.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        VSpace(40)
        Text("Ai đang xem?", color = Color.White, fontSize = 28.sp, fontWeight = FontWeight.Bold)
        VSpace(28)
        err?.let { ErrorBox(it) }
        val l = items
        if (l == null && err == null) Loading(Modifier.height(120.dp))
        l?.chunked(3)?.forEach { rowItems ->
            Row(horizontalArrangement = Arrangement.spacedBy(22.dp), modifier = Modifier.padding(bottom = 22.dp)) {
                rowItems.forEach { p ->
                    Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.clickable {
                        if (p.optBoolean("has_pin") && !p.optBoolean("current")) { pin = ""; pinErr = null; pinFor = p } else switchTo(p, null)
                    }) {
                        Avatar(p.optString("name"), p.optString("avatar"), 86, p.optBoolean("is_kid"))
                        Text(p.optString("name") + if (p.optBoolean("has_pin")) " 🔒" else "", color = if (p.optBoolean("current")) Color.White else Color(0xFFBBBBBB),
                            fontSize = 14.sp, modifier = Modifier.padding(top = 6.dp))
                    }
                }
            }
        }
        Text("Thêm hoặc sửa hồ sơ (tên, trẻ em, mã PIN) trên web: Tài khoản → Quản lý hồ sơ.", color = Color.Gray, fontSize = 12.sp)
        if (canCancel) TextButton(onClick = done) { Text("Quay lại", color = Muted) }
    }
    pinFor?.let { p ->
        AlertDialog(onDismissRequest = { pinFor = null }, confirmButton = {}, dismissButton = { TextButton(onClick = { pinFor = null }) { Text("Huỷ") } },
            title = { Text("Mã PIN của ${p.optString("name")}") },
            text = {
                Column {
                    OutlinedTextField(pin, { v -> pin = v.filter { it.isDigit() }.take(4); if (pin.length == 4) switchTo(p, pin) }, singleLine = true,
                        visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword))
                    pinErr?.let { Text(it, color = Color(0xFFFF8A80), fontSize = 13.sp) }
                }
            })
    }
}

// ---------------- Tôi ----------------
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun MeScreen(go: (Screen) -> Unit) {
    val me by Me.user.collectAsState()
    val conn by Conn.state.collectAsState()
    val unread by Me.unread.collectAsState()
    var saver by remember { mutableStateOf(App.api.dataSaver) }
    var upd by remember { mutableStateOf<String?>(null) }
    var confirmOut by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Column(Modifier.fillMaxSize().statusBarsPadding().verticalScroll(rememberScrollState())) {
        TitleBar("Tôi")
        me?.let { u ->
            Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                Avatar(u.optString("display_name"), u.optString("avatar"), 56, u.optBoolean("is_kid"))
                Column(Modifier.padding(start = 12.dp)) {
                    Text(u.optString("display_name"), color = Color.White, fontSize = 18.sp, fontWeight = FontWeight.Bold)
                    Text("Tài khoản ${u.optString("username")}", color = Muted, fontSize = 13.sp)
                }
            }
        }
        @Composable fun Item(t: String, sub: String? = null, dot: Boolean = false, onClick: () -> Unit) {
            Row(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 16.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(t, color = Color.White, fontSize = 15.sp)
                    sub?.let { Text(it, color = Muted, fontSize = 12.sp) }
                }
                if (dot) Dot()
            }
            HorizontalDivider(color = Color(0xFF262626))
        }
        if ((me?.optInt("profiles_count", 1) ?: 1) > 1) Item("Đổi hồ sơ", "Ai đang xem?") { go(Screen.Profiles) }
        val tvs by TvRemote.devices.collectAsState()
        LaunchedEffect(Unit) { TvRemote.refresh() }
        Item("Điều khiển TV", if (tvs.isEmpty()) "Không thấy TV nào đang mở HGVM Phim" else tvs.joinToString(" · ") { it.name }) {
            tvs.firstOrNull()?.let { go(Screen.Remote(it.id)) } ?: scope.launch { TvRemote.refresh() }
        }
        Item("Ghép TV mới", "Nhập mã đang hiện trên TV – không cần mật khẩu") { go(Screen.PairTv) }
        Item("Thông báo", if (unread > 0) "$unread thông báo mới" else "Tập mới, phim yêu cầu đã có", unread > 0) { go(Screen.Notifications) }
        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Tiết kiệm dữ liệu 4G", color = Color.White, fontSize = 15.sp)
                Text("Khi dùng 4G/5G: xem tối đa 720p (~2–3 GB/giờ → ~1 GB/giờ). Wi-Fi vẫn xem chất lượng gốc.", color = Muted, fontSize = 12.sp)
            }
            Switch(saver, { saver = it; App.api.dataSaver = it })
        }
        HorizontalDivider(color = Color(0xFF262626))
        val c = conn
        var force by remember { mutableStateOf(Conn.forceTunnel) }
        Row(Modifier.fillMaxWidth().combinedClickable(onClick = { App.I.reroute() }, onLongClick = {
            force = !force; Conn.forceTunnel = force; App.I.reroute()
        }).padding(horizontal = 16.dp, vertical = 14.dp)) {
            Column {
                Text("Kết nối", color = Color.White, fontSize = 15.sp)
                Text(when {
                    c is Conn.State.Ready && c.home -> "Trong mạng nhà – xem trực tiếp (${c.base.removePrefix("http://")})"
                    c is Conn.State.Ready -> "Ngoài nhà – qua đường hầm riêng" + (if (Conn.metered()) " · đang dùng 4G" else "") + (if (force) " (bắt buộc)" else "")
                    c is Conn.State.Failed -> "Lỗi: ${c.msg}"
                    else -> "Đang kết nối…"
                }, color = Muted, fontSize = 12.sp)
            }
        }
        HorizontalDivider(color = Color(0xFF262626))
        Item("Cập nhật app", upd ?: "Phiên bản ${BuildConfig.VERSION_NAME}") {
            scope.launch { upd = "Đang kiểm tra…"; upd = if (Updater.check(true) == null) "Đang dùng bản mới nhất (${BuildConfig.VERSION_NAME})" else "Có bản mới" }
        }
        Item("Đăng xuất", "Gỡ máy này khỏi tài khoản") { confirmOut = true }
    }
    if (confirmOut) AlertDialog(onDismissRequest = { confirmOut = false },
        confirmButton = { TextButton(onClick = { confirmOut = false; signOut() }) { Text("Đăng xuất", color = Red) } },
        dismissButton = { TextButton(onClick = { confirmOut = false }) { Text("Huỷ") } },
        title = { Text("Đăng xuất?") }, text = { Text("Lần sau đăng nhập lại từ ngoài mạng nhà sẽ cần quản trị duyệt.") })
}

@Composable
fun UpdateDialog() {
    val info by Updater.available.collectAsState()
    val dismissed by Updater.dismissed.collectAsState()
    val err by Updater.error.collectAsState()
    var status by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    LaunchedEffect(err) { err?.let { status = "Cài không thành công: $it"; Updater.error.value = null } }
    val i = info ?: return
    if (dismissed) return
    AlertDialog(onDismissRequest = { Updater.dismissed.value = true },
        title = { Text("Có bản mới ${i.optString("version_name")}") },
        text = { Column { Text(i.optString("notes").ifEmpty { "Sửa lỗi và cải tiến." }); status?.let { Text(it, color = Muted, modifier = Modifier.padding(top = 8.dp)) } } },
        confirmButton = {
            TextButton(enabled = !busy, onClick = {
                busy = true
                scope.launch {
                    try {
                        if (!ctx.packageManager.canRequestPackageInstalls()) {
                            status = "Cho phép \"Cài ứng dụng không rõ nguồn\" cho HGVM Phim rồi bấm Cập nhật lại"
                            ctx.startActivity(Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                android.net.Uri.parse("package:${ctx.packageName}")))
                        } else {
                            val f = Updater.download(i) { p -> status = "Đang tải… $p%" }
                            status = "Đang cài…"
                            withContext(Dispatchers.IO) { Updater.install(ctx, f) }
                        }
                    } catch (e: Exception) { status = "Lỗi: ${e.message}" }
                    busy = false
                }
            }) { Text("Cập nhật", color = Red) }
        },
        dismissButton = { TextButton(onClick = { Updater.dismissed.value = true }) { Text("Để sau") } })
}

/** Thanh "Đang phát" khi nhạc phát nền (giống YouTube): bấm để mở lại trình phát, ⏯ tạm dừng/tiếp, ✕ dừng hẳn. */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
fun NowPlayingBar() {
    val n by PlaybackService.now.collectAsState()
    val now = n ?: return
    val ctx = LocalContext.current
    Row(Modifier.fillMaxWidth().background(Color(0xFF1C1C1C))
        .clickable { ctx.startActivity(Intent(ctx, PlayerActivity::class.java).putExtra("resume", true)) }
        .padding(horizontal = 10.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.width(80.dp).height(45.dp).clip(RoundedCornerShape(4.dp)).background(Color(0xFF333333))) {
            if (now.art != null) AsyncImage(model = now.art, contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
        }
        Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
            Text(now.title, color = Color.White, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(now.artist, color = Muted, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Text(if (now.playing) "\u23F8\uFE0E" else "\u25B6\uFE0E", color = Color.White, fontSize = 22.sp,
            modifier = Modifier.clickable { PlaybackService.toggle() }.padding(horizontal = 12.dp, vertical = 6.dp))
        Text("✕", color = Color.White, fontSize = 20.sp,
            modifier = Modifier.clickable { PlaybackService.close() }.padding(horizontal = 12.dp, vertical = 6.dp))
    }
}
