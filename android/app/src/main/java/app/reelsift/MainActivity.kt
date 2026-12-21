package app.reelsift

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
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
        val data = i?.data?.toString() ?: return false
        val s = Link.parse(data) ?: return false
        save(s); showReview(s); return true
    }

    private fun saved(): Server? {
        val host = prefs.getString("host", null) ?: return null
        return Server(host, prefs.getInt("port", Link.DEFAULT_PORT), prefs.getString("key", "") ?: "")
    }

    private fun save(s: Server) = prefs.edit().putString("host", s.host).putInt("port", s.port).putString("key", s.key).apply()

    // ------------------------------------------------------------------ review
    @SuppressLint("SetJavaScriptEnabled")
    private fun showReview(s: Server) {
        web?.destroy()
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
        web?.destroy(); web = null
        val col = column()
        col.addView(title("Can't reach your computer"))
        col.addView(body("Is it awake, on the same Wi-Fi, and running\n\nreelsift review --phone"))
        col.addView(primary("Try again") { showReview(s) })
        col.addView(secondary("Change computer") { showSetup() })
        setContentView(insetted(scroll(col)))
    }

    // ------------------------------------------------------------------ setup
    private fun showSetup() {
        web?.destroy(); web = null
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
            save(s); showReview(s)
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
        if (w != null && w.canGoBack()) w.goBack() else @Suppress("DEPRECATION") super.onBackPressed()
    }

    override fun onDestroy() {
        web?.destroy()
        super.onDestroy()
    }
}
