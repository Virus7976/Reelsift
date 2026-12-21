package app.reelsift

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.CloudUpload
import androidx.compose.material.icons.rounded.Computer
import androidx.compose.material.icons.rounded.Contrast
import androidx.compose.material.icons.rounded.Info
import androidx.compose.material.icons.rounded.PhotoLibrary
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.SwapHoriz
import androidx.compose.material.icons.rounded.SystemUpdate
import androidx.compose.material3.LinearWavyProgressIndicator
import androidx.compose.material3.LoadingIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import app.reelsift.ui.Caption
import app.reelsift.ui.CommandBox
import app.reelsift.ui.Gap
import app.reelsift.ui.Lead
import app.reelsift.ui.ListRow
import app.reelsift.ui.Modes
import app.reelsift.ui.NoticeCard
import app.reelsift.ui.PillButton
import app.reelsift.ui.PillTone
import app.reelsift.ui.Radius
import app.reelsift.ui.ReelsiftTheme
import app.reelsift.ui.RoundIconButton
import app.reelsift.ui.ScreenTitle
import app.reelsift.ui.Section
import app.reelsift.ui.Space
import app.reelsift.ui.backgroundFor
import app.reelsift.update.UpdateInfo
import app.reelsift.update.UpdateState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private enum class Screen { Setup, Review, Upload, Settings, Problem }

/**
 * Reelsift for phones. The review page your computer serves, in a fast window, plus Upload (send photos
 * and videos to the computer) and Settings. Built like the author's Obsi apps: Compose, one calm look,
 * updates from GitHub inside the app. Your footage never leaves your own Wi-Fi.
 */
class MainActivity : ComponentActivity() {
    private var screen by mutableStateOf(Screen.Setup)
    private var appearance by mutableStateOf("auto")
    /** Files shared to the app before a computer was set up: they go up right after connecting. */
    private var pendingShare: List<Uri>? = null
    private var web: WebView? = null
    private val updates get() = (application as ReelsiftApp).updates

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        appearance = Prefs.appearance(this)
        if (!handle(intent)) screen = if (Prefs.server(this) != null) Screen.Review else Screen.Setup
        setContent { ReelsiftTheme(appearance) { Root() } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    /** A link from the computer, a Share from another app, or the Change computer shortcut. */
    private fun handle(i: Intent?): Boolean {
        when (i?.action) {
            "app.reelsift.CHANGE_COMPUTER" -> { screen = Screen.Setup; return true }
            Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE -> {
                val uris = shared(i)
                if (uris.isEmpty()) return false
                if (Prefs.server(this) == null) { pendingShare = uris; screen = Screen.Setup }
                else { UploadService.send(this, uris); screen = Screen.Upload }
                return true
            }
        }
        val data = i?.data?.toString() ?: return false
        val s = Link.parse(data) ?: return false
        connected(s); return true
    }

    @Suppress("DEPRECATION")
    private fun shared(i: Intent): List<Uri> = when (i.action) {
        Intent.ACTION_SEND -> listOfNotNull(i.getParcelableExtra(Intent.EXTRA_STREAM) as? Uri)
        else -> (i.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM) ?: arrayListOf()).toList()
    }

    private fun connected(s: Server, name: String = "") {
        val changed = Prefs.server(this) != s
        Prefs.save(this, s)
        if (name.isNotBlank()) Prefs.saveName(this, name)
        if (changed) { web?.destroy(); web = null }
        val p = pendingShare; pendingShare = null
        if (p != null) { UploadService.send(this, p); screen = Screen.Upload } else screen = Screen.Review
    }

    /** The review page calls window.ReelsiftApp: the app's own screens open from it. */
    inner class Bridge {
        @JavascriptInterface fun upload() = runOnUiThread { screen = Screen.Upload }
        @JavascriptInterface fun settings() = runOnUiThread { screen = Screen.Settings }
        @JavascriptInterface fun version(): String = BuildConfig.VERSION_NAME
    }

    /** One WebView for the whole time the app is open, so going to Settings and back keeps your place. */
    @SuppressLint("SetJavaScriptEnabled")
    private fun webFor(s: Server, bg: Int): WebView {
        web?.let { (it.parent as? ViewGroup)?.removeView(it); it.setBackgroundColor(bg); return it }
        val w = WebView(this)
        w.setBackgroundColor(bg)
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            userAgentString = "$userAgentString ReelsiftApp/${BuildConfig.VERSION_NAME}"
        }
        CookieManager.getInstance().setAcceptCookie(true)
        w.webChromeClient = WebChromeClient()
        w.addJavascriptInterface(Bridge(), "ReelsiftApp")   // only our own computer's page is ever loaded here
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                val u = req.url
                if (u.host == s.host && u.port == s.port) return false
                runCatching { startActivity(Intent(Intent.ACTION_VIEW, u)) }   // other links: the phone's browser
                return true
            }

            override fun onReceivedError(view: WebView, req: WebResourceRequest, err: WebResourceError) {
                if (req.isForMainFrame) { web?.destroy(); web = null; screen = Screen.Problem }
            }
        }
        w.loadUrl(s.url)
        web = w
        return w
    }

    @Composable
    private fun Root() {
        // A Surface, not a plain background: it also sets the text colour for everything on it.
        androidx.compose.material3.Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.surface, contentColor = MaterialTheme.colorScheme.onSurface) {
            AnimatedContent(screen, transitionSpec = { fadeIn() togetherWith fadeOut() }, label = "screen") { sc ->
                when (sc) {
                    Screen.Setup -> SetupScreen()
                    Screen.Review -> ReviewScreen()
                    Screen.Upload -> UploadScreen()
                    Screen.Settings -> SettingsScreen()
                    Screen.Problem -> ProblemScreen()
                }
            }
        }
        UpdateSheet()
    }

    private fun home() { screen = if (Prefs.server(this) != null) Screen.Review else Screen.Setup }

    // ------------------------------------------------------------------ review
    @Composable
    private fun ReviewScreen() {
        val s = Prefs.server(this) ?: return
        val update by updates.state.collectAsState()
        val bg = MaterialTheme.colorScheme.surface.toArgb()
        Column(Modifier.fillMaxSize()) {
            Row(
                Modifier.fillMaxWidth().statusBarsPadding().padding(start = Space.gutter + Space.xs, end = Space.s, top = Space.xs, bottom = Space.xs),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("Reelsift", Modifier.weight(1f), style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.Bold))
                RoundIconButton(Icons.Rounded.CloudUpload, "Upload", { screen = Screen.Upload })
                Spacer(Modifier.width(Space.s))
                RoundIconButton(Icons.Rounded.Settings, "Settings", { screen = Screen.Settings }, dot = update is UpdateState.Available)
            }
            AndroidView(factory = { webFor(s, bg) }, modifier = Modifier.fillMaxWidth().weight(1f).navigationBarsPadding())
        }
        BackHandler {
            val w = web
            if (w != null && w.canGoBack()) w.goBack() else finish()
        }
    }

    @Composable
    private fun ProblemScreen() {
        Page {
            ScreenTitle("Can't reach your computer")
            Lead("Is it awake, on the same Wi-Fi, and running this?")
            Gap(Space.m)
            CommandBox("reelsift review --phone")
            Gap(Space.xl)
            PillButton("Try again", { screen = Screen.Review })
            Gap(Space.s)
            PillButton("Change computer", { screen = Screen.Setup }, tone = PillTone.Quiet)
        }
    }

    // ------------------------------------------------------------------ setup
    @Composable
    private fun SetupScreen() {
        val scope = rememberCoroutineScope()
        var key by remember { mutableStateOf("") }
        var link by remember { mutableStateOf("") }
        var looking by remember { mutableStateOf(false) }
        var found by remember { mutableStateOf<List<Found>?>(null) }
        var picked by remember { mutableStateOf<Found?>(null) }
        var problem by remember { mutableStateOf<String?>(null) }
        fun connect() {
            val p = picked
            val s = when {
                link.isNotBlank() -> Link.parse(link, key)
                p != null -> Link.parse("${p.host}:${p.port}", key)
                else -> null
            }
            if (s == null) { problem = "Pick your computer and type its key, or paste the whole link."; return }
            connected(s, p?.name.orEmpty())
        }
        if (Prefs.server(this) != null) BackHandler { home() }
        Page {
            ScreenTitle("Reelsift")
            Lead("Sort years of footage from the couch. Your computer does the work; nothing leaves your Wi-Fi.")
            Section("On your computer") {
                ListRow("Run this, then leave it open", subtitle = "reelsift review --phone", mono = true, icon = Icons.Rounded.Computer)
            }
            Section("On this phone") {
                ListRow(
                    if (looking) "Looking on your Wi-Fi…" else "Find my computer",
                    icon = Icons.Rounded.SwapHoriz,
                    onClick = if (looking) null else ({
                        looking = true; problem = null; found = null
                        scope.launch {
                            val list = withContext(Dispatchers.IO) { Discovery.scan() }
                            looking = false; found = list
                            if (list.size == 1) picked = list[0]
                        }
                    }),
                    trailing = if (looking) ({ LoadingIndicator(Modifier.padding(end = Space.s)) }) else null,
                )
                found?.let { list ->
                    if (list.isEmpty()) ListRow("Nothing found", subtitle = "Check the computer is on this Wi-Fi, or paste the link below.")
                    list.forEach { f ->
                        ListRow(
                            f.name.ifBlank { "Computer" }, subtitle = f.host, icon = Icons.Rounded.Computer,
                            value = if (picked == f) "Picked" else null, onClick = { picked = f },
                        )
                    }
                }
            }
            AnimatedVisibility(picked != null, enter = expandVertically(expandFrom = Alignment.Top) + fadeIn(), exit = shrinkVertically() + fadeOut()) {
                Field(key, { key = it }, "Key shown on your computer", KeyboardType.Ascii) { connect() }
            }
            Gap(Space.s)
            Field(link, { link = it }, "Or paste the whole link", KeyboardType.Uri) { connect() }
            problem?.let { Gap(Space.m); NoticeCard(it) }
            Gap(Space.xl)
            PillButton("Connect", { connect() }, enabled = link.isNotBlank() || (picked != null && key.isNotBlank()))
            Caption("Every choice can be undone. Nothing is deleted until you approve the final list on your computer.")
        }
    }

    @Composable
    private fun Field(value: String, onChange: (String) -> Unit, label: String, type: KeyboardType, onDone: () -> Unit) {
        OutlinedTextField(
            value, onChange, Modifier.fillMaxWidth(), label = { Text(label) }, singleLine = true,
            shape = RoundedCornerShape(Radius.tile),
            keyboardOptions = KeyboardOptions(keyboardType = type, imeAction = ImeAction.Done, autoCorrectEnabled = false),
            keyboardActions = KeyboardActions(onDone = { onDone() }),
            colors = OutlinedTextFieldDefaults.colors(
                unfocusedContainerColor = MaterialTheme.colorScheme.surfaceContainer, focusedContainerColor = MaterialTheme.colorScheme.surfaceContainer,
                unfocusedBorderColor = MaterialTheme.colorScheme.surfaceContainer,
            ),
        )
    }

    // ------------------------------------------------------------------ upload
    @Composable
    private fun UploadScreen() {
        val state by UploadService.state.collectAsState()
        val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
            if (uris.isNotEmpty()) UploadService.send(this, uris)
        }
        val access = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            if (hasMediaAccess()) UploadService.sendAll(this)
            else Toast.makeText(this, "Reelsift needs to see all photos and videos to send everything new. Or pick them.", Toast.LENGTH_LONG).show()
        }
        val notify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
        LaunchedEffect(Unit) {
            // The progress notice needs this on Android 13 and up. Asked when you first open Upload.
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                notify.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        BackHandler { home() }
        val busy = state is UploadState.Looking || state is UploadState.Sending
        Page(back = { home() }) {
            ScreenTitle("Upload")
            Lead("Photos and videos go to your computer over your Wi-Fi, into its import folder. The next scan picks them up. Nothing on this phone is changed or deleted.")
            Gap(Space.s)
            when (val s = state) {
                is UploadState.Looking -> Section(null) {
                    ListRow("Looking at what your computer already has…", trailing = { LoadingIndicator(Modifier.padding(end = Space.s)) })
                }
                is UploadState.Sending -> Section(null, footer = "It keeps going with the screen off. Progress is in the notification.") {
                    ListRow("Sending ${s.file} of ${s.files}", subtitle = s.name, value = "${human(s.bytes)} of ${human(s.total)}")
                    Box(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceContainer).padding(horizontal = Space.l, vertical = Space.m)) {
                        LinearWavyProgressIndicator(progress = { (s.bytes.toFloat() / s.total).coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth())
                    }
                }
                is UploadState.Finished -> {
                    val (title, line) = summary(s)
                    if (s.problem != null) NoticeCard(s.problem) else Section(null) { ListRow(title, subtitle = line.ifBlank { null }) }
                }
                UploadState.Idle -> Unit
            }
            Section("Send") {
                ListRow(
                    "Everything new", subtitle = "Skips what your computer already has", icon = Icons.Rounded.CloudUpload,
                    onClick = if (busy) null else ({ if (hasMediaAccess()) UploadService.sendAll(this@MainActivity) else access.launch(mediaPermissions()) }),
                )
                ListRow("Pick photos and videos", icon = Icons.Rounded.PhotoLibrary, onClick = if (busy) null else ({ pick.launch(arrayOf("image/*", "video/*")) }))
            }
            Caption("Or share photos and videos to Reelsift from your gallery.")
            if (busy) { Gap(Space.xl); PillButton("Stop", { UploadService.stop() }, tone = PillTone.Quiet) }
        }
    }

    private fun mediaPermissions(): Array<String> = when {
        Build.VERSION.SDK_INT >= 33 -> arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO, Manifest.permission.ACCESS_MEDIA_LOCATION)
        Build.VERSION.SDK_INT >= 29 -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.ACCESS_MEDIA_LOCATION)
        else -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
    }

    /** Full access to photos and videos. Android 14's "selected photos only" is not enough to send everything new. */
    private fun hasMediaAccess() = mediaPermissions().filter { !it.endsWith("MEDIA_LOCATION") }
        .all { checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }

    // ------------------------------------------------------------------ settings
    @Composable
    private fun SettingsScreen() {
        val update by updates.state.collectAsState()
        var auto by remember { mutableStateOf(updates.autoCheck) }
        val s = Prefs.server(this)
        BackHandler { home() }
        Page(back = { home() }) {
            ScreenTitle("Settings")
            Section("Computer") {
                ListRow(Prefs.computerName(this@MainActivity).ifBlank { "Your computer" }, subtitle = s?.let { "${it.host}:${it.port}" } ?: "Not set up", icon = Icons.Rounded.Computer)
                ListRow("Change computer", icon = Icons.Rounded.SwapHoriz, onClick = { screen = Screen.Setup })
            }
            Section("Look") {
                ListRow(
                    "Appearance", icon = Icons.Rounded.Contrast, value = Modes.first { it.first == appearance }.second,
                    onClick = {
                        val i = Modes.indexOfFirst { it.first == appearance }
                        appearance = Modes[(i + 1) % Modes.size].first
                        Prefs.saveAppearance(this@MainActivity, appearance)
                        web?.setBackgroundColor(backgroundFor(appearance).toArgb())
                    },
                )
            }
            Section("Updates", footer = "Looks on GitHub at most every 12 hours, when the app opens.") {
                ListRow("Check on its own", icon = Icons.Rounded.SystemUpdate, onClick = { auto = !auto; updates.autoCheck = auto },
                    trailing = { Switch(auto, { auto = it; updates.autoCheck = it }) })
                when (val u = update) {
                    is UpdateState.Available -> ListRow("Install Reelsift ${u.info.version}", subtitle = firstLine(u.info.notes), titleColor = MaterialTheme.colorScheme.primary, onClick = { updates.installFlow(u.info) })
                    is UpdateState.Downloading -> ListRow("Downloading ${u.info.version}", value = "${u.done / 1_000_000} of ${u.total / 1_000_000} MB")
                    is UpdateState.Installing, is UpdateState.Ready -> ListRow("Installing…")
                    is UpdateState.Checking -> ListRow("Checking…", trailing = { LoadingIndicator(Modifier.padding(end = Space.s)) })
                    is UpdateState.UpToDate -> ListRow("Check now", subtitle = "Up to date", onClick = { updates.check() })
                    is UpdateState.Failed -> ListRow("Check now", subtitle = u.message, onClick = { updates.check() })
                    UpdateState.Idle -> ListRow("Check now", onClick = { updates.check() })
                }
            }
            Section("About") {
                ListRow("Reelsift", subtitle = "Open on GitHub", icon = Icons.Rounded.Info, value = BuildConfig.VERSION_NAME, onClick = {
                    runCatching { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://github.com/${BuildConfig.UPDATE_REPO}"))) }
                })
            }
        }
    }

    private fun firstLine(notes: String) = notes.lines().map { it.trim().trimStart('#', '-', '*', ' ') }.firstOrNull { it.isNotBlank() }

    // ------------------------------------------------------------------ update pop-up
    @Composable
    private fun UpdateSheet() {
        val update by updates.state.collectAsState()
        var closed by remember { mutableStateOf(false) }
        val u = update as? UpdateState.Available
        if (u == null || u.skipped || closed || screen != Screen.Review) return
        val sheet = rememberModalBottomSheetState(skipPartiallyExpanded = true)
        val scope = rememberCoroutineScope()
        fun close(then: () -> Unit) { scope.launch { sheet.hide(); closed = true; then() } }
        ModalBottomSheet({ closed = true }, sheetState = sheet, containerColor = MaterialTheme.colorScheme.surfaceContainerLow) {
            UpdateBody(u.info, install = { close { updates.installFlow(u.info) } }, later = { close { updates.ignore(u.info) } })
        }
    }

    @Composable
    private fun UpdateBody(info: UpdateInfo, install: () -> Unit, later: () -> Unit) {
        Column(Modifier.fillMaxWidth().navigationBarsPadding().padding(start = 20.dp, end = 20.dp, bottom = 20.dp), verticalArrangement = Arrangement.spacedBy(Space.m)) {
            Text("Reelsift ${info.version} is out", style = MaterialTheme.typography.headlineSmall.copy(fontWeight = FontWeight.Bold))
            val notes = info.notes.lines().map { it.trim() }.filter { it.isNotBlank() && !it.startsWith("#") }.take(6).joinToString("\n")
            if (notes.isNotBlank()) Text(notes, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            PillButton("Install", install)
            PillButton("Not now", later, tone = PillTone.Quiet)
        }
    }

    // ------------------------------------------------------------------ page frame
    /** A scrolling page with the gutter, under the status bar, clear of the keyboard. [back] adds a back button. */
    @Composable
    private fun Page(back: (() -> Unit)? = null, content: @Composable () -> Unit) {
        Column(
            Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding().imePadding().verticalScroll(rememberScrollState())
                .padding(horizontal = Space.gutter, vertical = Space.l),
            verticalArrangement = Arrangement.spacedBy(Space.xs),
        ) {
            if (back != null) {
                RoundIconButton(Icons.AutoMirrored.Rounded.ArrowBack, "Back", back)
                Gap(Space.m)
            } else Gap(Space.xl)
            content()
        }
    }

    override fun onDestroy() {
        web?.destroy(); web = null
        super.onDestroy()
    }
}
