package app.reelsift

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import android.webkit.JavascriptInterface
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView

/**
 * Reelsift for phones: a thin, fast window onto the review page your computer serves.
 * Your footage never leaves your computer; the phone only streams short previews over your own Wi-Fi.
 */
class MainActivity : Activity() {
    private val violet = Color.parseColor("#7C4DFF")
    private val dim = Color.parseColor("#9A9AA3")
    private val card = Color.parseColor("#141418")
    private var web: WebView? = null
    private val prefs by lazy { getSharedPreferences("reelsift", Context.MODE_PRIVATE) }
    @Volatile private var sending = false
    @Volatile private var stop = false
    private var pendingShare: List<Uri>? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (!handle(intent)) {
            val saved = saved()
            if (saved != null) showReview(saved) else showSetup()
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    /** A link from the computer, or the "Change computer" shortcut. */
    private fun handle(i: Intent?): Boolean {
        if (i?.action == "app.reelsift.CHANGE_COMPUTER") { showSetup(); return true }
        if (i?.action == Intent.ACTION_SEND || i?.action == Intent.ACTION_SEND_MULTIPLE) {   // "Share" to Reelsift from any app
            val uris = shared(i)
            if (uris.isEmpty()) return false
            val s = saved()
            if (s == null) { pendingShare = uris; showSetup() } else showUpload(s, uris)
            return true
        }
        val data = i?.data?.toString() ?: return false
        val s = Link.parse(data) ?: return false
        connected(s); return true
    }

    private fun saved(): Server? {
        val host = prefs.getString("host", null) ?: return null
        return Server(host, prefs.getInt("port", Link.DEFAULT_PORT), prefs.getString("key", "") ?: "")
    }

    private fun save(s: Server) = prefs.edit().putString("host", s.host).putInt("port", s.port).putString("key", s.key).apply()

    /** After connecting: files shared before there was a computer go up now; otherwise the review page. */
    private fun connected(s: Server) {
        save(s)
        val p = pendingShare; pendingShare = null
        if (p != null) showUpload(s, p) else showReview(s)
    }

    @Suppress("DEPRECATION")
    private fun shared(i: Intent): List<Uri> = when (i.action) {
        Intent.ACTION_SEND -> listOfNotNull(i.getParcelableExtra(Intent.EXTRA_STREAM) as? Uri)
        else -> (i.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM) ?: arrayListOf()).toList()
    }

    /** The review page calls this: window.ReelsiftApp.upload() opens the Upload screen. */
    inner class Bridge(private val s: Server) {
        @JavascriptInterface fun upload() = runOnUiThread { showUpload(s, null) }
        @JavascriptInterface fun version(): String = BuildConfig.VERSION_NAME
    }

    // ------------------------------------------------------------------ upload
    private val pickRequest = 41
    private val mediaRequest = 42
    private var uploadServer: Server? = null

    private fun deviceName(): String =
        (Settings.Global.getString(contentResolver, "device_name")?.takeIf { it.isNotBlank() } ?: Build.MODEL ?: "Phone").trim()

    /** Upload: everything new on this phone, or files you pick. shared = files sent here with Share. */
    private fun showUpload(s: Server, shared: List<Uri>?) {
        web?.destroy(); web = null
        uploadServer = s
        val col = column()
        col.addView(title("Upload to your computer"))
        col.addView(body("Photos and videos go to your computer over your Wi-Fi, into its import folder. The next scan picks them up. Files already there are skipped. Nothing on this phone is changed or deleted."))
        col.addView(gap(8))
        val status = body("")
        val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply { max = 1000; visibility = View.GONE }
        val buttons = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val cancel = secondary("Stop") { stop = true; status.text = "Stopping after this file…" }.apply { visibility = View.GONE }
        fun go(pick: (Uploader) -> List<Item>) {
            if (sending) return
            sending = true; stop = false
            buttons.visibility = View.GONE; cancel.visibility = View.VISIBLE; bar.visibility = View.VISIBLE; bar.progress = 0
            status.text = "Looking at what your computer already has…"
            Thread {
                val up = Uploader(s, contentResolver, deviceName())
                var done = 0; var failed = 0; var bytesDone = 0L
                val result = runCatching {
                    val all = pick(up)
                    val todo = up.needed(all)
                    val total = todo.sumOf { it.size }.coerceAtLeast(1)
                    runOnUiThread { status.text = "${todo.size} of ${all.size} files to send (${human(total)})." }
                    for (item in todo) {
                        if (stop) break
                        var last = 0L
                        val r = runCatching {
                            up.send(item, { stop }) { n ->
                                if (n - last > 1 shl 20 || n == item.size) {
                                    last = n
                                    val p = ((bytesDone + n) * 1000 / total).toInt()
                                    runOnUiThread { bar.progress = p; status.text = "Sending ${done + 1} of ${todo.size}: ${item.rel.substringAfterLast('/')}\n${human(bytesDone + n)} of ${human(total)}" }
                                }
                            }
                        }
                        if (r.isSuccess) done++ else if (r.exceptionOrNull() !is InterruptedException) failed++
                        bytesDone += item.size
                    }
                    "${if (stop) "Stopped. " else "Done. "}$done sent" + (if (failed > 0) ", $failed could not be sent (try again to send them)" else "") +
                        ". ${all.size - todo.size} were already on your computer."
                }
                runOnUiThread {
                    sending = false
                    cancel.visibility = View.GONE; buttons.visibility = View.VISIBLE
                    status.text = result.getOrElse { "Could not reach your computer: ${it.message ?: it.javaClass.simpleName}. Is reelsift review --phone running?" }
                }
            }.start()
        }
        buttons.addView(primary("Send everything new") {
            if (hasMediaAccess()) go { it.everything() } else askMediaAccess()
        })
        buttons.addView(secondary("Pick photos and videos") {
            runCatching {
                startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE); type = "*/*"
                    putExtra(Intent.EXTRA_MIME_TYPES, arrayOf("image/*", "video/*")); putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                }, pickRequest)
            }
        })
        buttons.addView(secondary("Back to review") { showReview(s) })
        col.addView(buttons); col.addView(bar); col.addView(status); col.addView(cancel)
        upload = { uris -> go { it.picked(uris) } }
        sendAll = { go { it.everything() } }
        setContentView(insetted(scroll(col)))
        if (!shared.isNullOrEmpty()) go { it.picked(shared) }
    }

    private var upload: ((List<Uri>) -> Unit)? = null
    private var sendAll: (() -> Unit)? = null

    private fun human(b: Long): String = when {
        b >= 1L shl 30 -> "%.1f GB".format(b / (1L shl 30).toDouble())
        b >= 1L shl 20 -> "%.0f MB".format(b / (1L shl 20).toDouble())
        else -> "${b / 1024} KB"
    }

    private fun mediaPermissions(): Array<String> = when {
        Build.VERSION.SDK_INT >= 33 -> arrayOf("android.permission.READ_MEDIA_IMAGES", "android.permission.READ_MEDIA_VIDEO", "android.permission.ACCESS_MEDIA_LOCATION")
        Build.VERSION.SDK_INT >= 29 -> arrayOf("android.permission.READ_EXTERNAL_STORAGE", "android.permission.ACCESS_MEDIA_LOCATION")
        else -> arrayOf("android.permission.READ_EXTERNAL_STORAGE")
    }

    /** Full access to photos and videos. (Android 14's "selected photos only" is not enough to send everything new.) */
    private fun hasMediaAccess() = mediaPermissions().filter { !it.endsWith("MEDIA_LOCATION") }
        .all { checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }

    private fun askMediaAccess() = requestPermissions(mediaPermissions(), mediaRequest)

    override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, perms, results)
        if (code != mediaRequest) return
        val s = uploadServer ?: return
        if (hasMediaAccess()) sendAll?.invoke()
        else android.widget.Toast.makeText(this, "Reelsift needs to see all photos and videos to send everything new. Or use Pick photos and videos.", android.widget.Toast.LENGTH_LONG).show()
    }

    @Deprecated("Uses the plain file picker: no extra library.")
    override fun onActivityResult(code: Int, result: Int, data: Intent?) {
        @Suppress("DEPRECATION") super.onActivityResult(code, result, data)
        if (code != pickRequest || result != RESULT_OK || data == null) return
        val uris = ArrayList<Uri>()
        data.clipData?.let { c -> for (i in 0 until c.itemCount) uris += c.getItemAt(i).uri }
        if (uris.isEmpty()) data.data?.let { uris += it }
        if (uris.isNotEmpty()) upload?.invoke(uris)
    }

    // ------------------------------------------------------------------ review
    @SuppressLint("SetJavaScriptEnabled")
    private fun showReview(s: Server) {
        web?.destroy(); uploadServer = null
        val w = WebView(this)
        web = w
        w.setBackgroundColor(Color.BLACK)
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            userAgentString = "$userAgentString ReelsiftApp/${BuildConfig.VERSION_NAME}"
        }
        CookieManager.getInstance().setAcceptCookie(true)
        w.webChromeClient = WebChromeClient()
        w.addJavascriptInterface(Bridge(s), "ReelsiftApp")   // only our own computer's page is ever loaded here
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                val u = req.url
                if (u.host == s.host && u.port == s.port) return false
                runCatching { startActivity(Intent(Intent.ACTION_VIEW, u)) }   // other links: the phone's browser
                return true
            }

            override fun onReceivedError(view: WebView, req: WebResourceRequest, err: WebResourceError) {
                if (req.isForMainFrame) showProblem(s)
            }
        }
        setContentView(insetted(w))
        w.loadUrl(s.url)
    }

    private fun showProblem(s: Server) {
        web?.destroy(); web = null; uploadServer = null
        val col = column()
        col.addView(title("Can't reach your computer"))
        col.addView(body("Is it awake, on the same Wi-Fi, and running\n\nreelsift review --phone"))
        col.addView(primary("Try again") { showReview(s) })
        col.addView(secondary("Change computer") { showSetup() })
        setContentView(insetted(scroll(col)))
    }

    // ------------------------------------------------------------------ setup
    private fun showSetup() {
        web?.destroy(); web = null; uploadServer = null
        val col = column()
        col.addView(TextView(this).apply {
            text = "Reelsift"; textSize = 40f; setTextColor(Color.WHITE); typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            letterSpacing = -0.02f
        })
        col.addView(body("Sort years of footage from the couch. Your computer does the work; nothing leaves your Wi-Fi."))
        col.addView(gap(28))
        col.addView(label("1  ON YOUR COMPUTER"))
        col.addView(code("reelsift review --phone"))
        col.addView(gap(24))
        col.addView(label("2  ON THIS PHONE"))
        val found = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val status = body("")
        val keyBox = field("Key shown on your computer", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD)
        val addrBox = field("…or paste the whole link", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        var picked: Found? = null
        val spinner = ProgressBar(this).apply { visibility = View.GONE; isIndeterminate = true }
        fun connect() {
            val s = when {
                addrBox.text.isNotBlank() -> Link.parse(addrBox.text.toString(), keyBox.text.toString())
                picked != null -> Link.parse("${picked!!.host}:${picked!!.port}", keyBox.text.toString())
                else -> null
            }
            if (s == null) { status.text = "Pick your computer and enter its key, or paste the whole link."; return }
            connected(s)
        }
        col.addView(primary("Find my computer") {
            status.text = "Looking on your Wi-Fi…"; spinner.visibility = View.VISIBLE; found.removeAllViews()
            Thread {
                val list = Discovery.scan()
                runOnUiThread {
                    spinner.visibility = View.GONE
                    status.text = when (list.size) {
                        0 -> "Nothing found. Check the computer is running reelsift review --phone and is on this Wi-Fi, or paste the link below."
                        1 -> "Found it. Enter the key it shows."
                        else -> "Pick your computer, then enter the key it shows."
                    }
                    list.forEach { f ->
                        found.addView(secondary("${f.name.ifBlank { "Computer" }}  ·  ${f.host}") {
                            picked = f; status.text = "${f.name.ifBlank { f.host }} selected. Enter the key it shows."; keyBox.requestFocus()
                        })
                    }
                    if (list.size == 1) picked = list[0]
                }
            }.start()
        })
        col.addView(spinner); col.addView(status); col.addView(found)
        col.addView(gap(12)); col.addView(keyBox); col.addView(gap(10)); col.addView(addrBox)
        keyBox.setOnEditorActionListener { _, a, _ -> if (a == EditorInfo.IME_ACTION_DONE) { connect(); true } else false }
        col.addView(gap(16))
        col.addView(primary("Connect") { connect() })
        col.addView(gap(28))
        col.addView(body("Every choice can be undone. Nothing is deleted until you approve the final list on your computer."))
        setContentView(insetted(scroll(col)))
    }

    // ------------------------------------------------------------------ small view helpers
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(24), dp(40), dp(24), dp(32)) }
    private fun scroll(v: View) = ScrollView(this).apply { isFillViewport = true; addView(v) }
    private fun gap(h: Int) = View(this).apply { layoutParams = LinearLayout.LayoutParams(1, dp(h)) }
    private fun title(t: String) = TextView(this).apply { text = t; textSize = 26f; setTextColor(Color.WHITE); setPadding(0, 0, 0, dp(12)) }
    private fun body(t: String) = TextView(this).apply { text = t; textSize = 15f; setTextColor(dim); setLineSpacing(0f, 1.25f); setPadding(0, dp(6), 0, dp(6)) }
    private fun label(t: String) = TextView(this).apply { text = t; textSize = 12f; setTextColor(violet); letterSpacing = 0.12f; setPadding(0, 0, 0, dp(8)) }
    private fun round(color: Int, radius: Int = 16, stroke: Int? = null) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(radius).toFloat(); stroke?.let { setStroke(dp(1), it) }
    }
    private fun code(t: String) = TextView(this).apply {
        text = t; textSize = 15f; typeface = Typeface.MONOSPACE; setTextColor(Color.WHITE); background = round(card, 12)
        setPadding(dp(16), dp(14), dp(16), dp(14)); setTextIsSelectable(true)
    }
    private fun field(hint: String, type: Int) = EditText(this).apply {
        this.hint = hint; inputType = type; setTextColor(Color.WHITE); setHintTextColor(Color.parseColor("#5C5C66")); textSize = 16f
        background = round(card, 14, Color.parseColor("#26262E")); setPadding(dp(16), dp(14), dp(16), dp(14)); isSingleLine = true
        imeOptions = EditorInfo.IME_ACTION_DONE
    }
    private fun primary(t: String, on: () -> Unit) = Button(this).apply {
        text = t; isAllCaps = false; textSize = 16f; setTextColor(Color.WHITE); background = round(violet, 28); stateListAnimator = null
        layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(54)).apply { topMargin = dp(10) }
        setOnClickListener { on() }
    }
    private fun secondary(t: String, on: () -> Unit) = Button(this).apply {
        text = t; isAllCaps = false; textSize = 15f; setTextColor(Color.WHITE); background = round(card, 28, Color.parseColor("#2E2E38"))
        stateListAnimator = null; gravity = Gravity.CENTER
        layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(50)).apply { topMargin = dp(8) }
        setOnClickListener { on() }
    }

    /** Keeps content clear of the status and navigation bars (Android draws edge to edge). */
    private fun insetted(v: View): View {
        val frame = FrameLayout(this).apply { setBackgroundColor(Color.BLACK); addView(v) }
        frame.setOnApplyWindowInsetsListener { view, insets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val b = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.ime())
                view.setPadding(b.left, b.top, b.right, b.bottom)
            } else {
                @Suppress("DEPRECATION")
                view.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop, insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
            }
            insets
        }
        return frame
    }

    @Deprecated("Back is handled here so the review page can go back first.")
    override fun onBackPressed() {
        val w = web
        val s = uploadServer
        when {
            w != null && w.canGoBack() -> w.goBack()
            w == null && s != null && !sending && saved() != null -> showReview(s)   // Upload screen: back to review
            w == null && sending -> android.widget.Toast.makeText(this, "Sending. Tap Stop first.", android.widget.Toast.LENGTH_SHORT).show()
            else -> @Suppress("DEPRECATION") super.onBackPressed()
        }
    }

    override fun onDestroy() {
        web?.destroy()
        super.onDestroy()
    }
}
